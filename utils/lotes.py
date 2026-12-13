"""
Impresión por lotes: lista de informes definidos y su generación en segundo plano.

Un "informe" es una fila de la página Lotes: un sensor de ``data/``, una plantilla
de la biblioteca, las imágenes (logos) de sus huecos dinámicos, el número de
últimas campañas y la carpeta de salida. La campaña seleccionada es siempre la
última activa en el momento de generar.

La lista se guarda en ``lotes/informes.json`` (no versionado). No hay base de
datos. La generación usa ``utils.generar_informe`` y no toca el motor.

Sin imports de Dash: este módulo lo usan la página Lotes y, más adelante, el
programador.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import uuid
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

_RAIZ = Path(__file__).resolve().parent.parent
DATA_DIR = _RAIZ / "data"
LOTES_DIR = _RAIZ / "lotes"
ARCHIVO_INFORMES = LOTES_DIR / "informes.json"
SALIDA_POR_DEFECTO = _RAIZ / "informes"

ULTIMAS_CAMP_POR_DEFECTO = 30

_lock_archivo = threading.Lock()
_lock_trabajo = threading.Lock()
_trabajo: dict | None = None


class LoteError(ValueError):
    """Dato no válido al definir un informe del lote."""


# ── Sensores disponibles ──────────────────────────────────────────────────────

def listar_sensores(carpeta: Path | None = None) -> list[str]:
    """Archivos ``.json`` bajo ``data/``, como rutas relativas con ``/``, ordenadas."""
    carpeta = carpeta or DATA_DIR
    if not carpeta.is_dir():
        return []
    return sorted(
        (p.relative_to(carpeta).as_posix() for p in carpeta.rglob("*.json") if p.is_file()),
        key=str.lower,
    )


def ruta_sensor(relativa: str, carpeta: Path | None = None) -> Path:
    """Ruta absoluta de un sensor de ``data/``. Rechaza rutas que salgan de la carpeta."""
    carpeta = (carpeta or DATA_DIR).resolve()
    if not isinstance(relativa, str) or not relativa.strip():
        raise LoteError("Falta el sensor.")
    ruta = (carpeta / relativa).resolve()
    if carpeta != ruta and carpeta not in ruta.parents:
        raise LoteError(f"El sensor debe estar dentro de la carpeta de datos: {relativa}")
    return ruta


# ── Lista de informes guardada ────────────────────────────────────────────────

def cargar_informes(archivo: Path | None = None) -> list[dict]:
    """Lee la lista de informes. Devuelve ``[]`` si no existe o no se puede leer."""
    archivo = archivo or ARCHIVO_INFORMES
    if not archivo.is_file():
        return []
    try:
        datos = json.loads(archivo.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.error("No se pudo leer %s: %s", archivo, exc)
        return []
    informes = datos.get("informes") if isinstance(datos, dict) else None
    return [i for i in informes if isinstance(i, dict) and i.get("id")] if isinstance(informes, list) else []


def guardar_informes(informes: list[dict], archivo: Path | None = None) -> None:
    """Escribe la lista completa (escritura a temporal y sustitución)."""
    archivo = archivo or ARCHIVO_INFORMES
    archivo.parent.mkdir(parents=True, exist_ok=True)
    temporal = archivo.with_suffix(".tmp")
    temporal.write_text(json.dumps({"version": 1, "informes": informes}, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    os.replace(temporal, archivo)


def nuevo_informe(sensor: str, plantilla: str, *, ultimas_camp=None,
                  imagenes: dict | None = None, carpeta_salida: str | None = None) -> dict:
    """Valida los datos y devuelve un informe nuevo, sin guardarlo."""
    ruta_sensor(sensor)
    if not isinstance(plantilla, str) or not plantilla.strip():
        raise LoteError("Falta la plantilla.")
    if ultimas_camp in (None, ""):
        ultimas_camp = ULTIMAS_CAMP_POR_DEFECTO
    try:
        ultimas_camp = int(ultimas_camp)
    except (TypeError, ValueError) as exc:
        raise LoteError("El número de últimas campañas debe ser un entero.") from exc
    if ultimas_camp < 1:
        raise LoteError("El número de últimas campañas debe ser 1 o más.")
    return {
        "id": uuid.uuid4().hex[:10],
        "sensor": sensor.strip(),
        "plantilla": plantilla.strip(),
        "ultimas_camp": ultimas_camp,
        "imagenes": {str(k): str(v) for k, v in (imagenes or {}).items() if v},
        "carpeta_salida": (carpeta_salida or "").strip(),
        "creado_en": datetime.now().isoformat(timespec="seconds"),
        "ultimo": None,
    }


def anadir_informe(informe: dict, archivo: Path | None = None) -> list[dict]:
    """Añade un informe a la lista guardada y devuelve la lista resultante."""
    with _lock_archivo:
        informes = cargar_informes(archivo)
        informes.append(informe)
        guardar_informes(informes, archivo)
        return informes


def eliminar_informes(ids: list[str], archivo: Path | None = None) -> list[dict]:
    """Quita de la lista los informes indicados y devuelve la lista resultante."""
    quitar = set(ids or [])
    with _lock_archivo:
        informes = [i for i in cargar_informes(archivo) if i["id"] not in quitar]
        guardar_informes(informes, archivo)
        return informes


def _anotar_resultado(informe_id: str, resultado: dict, archivo: Path | None = None) -> None:
    with _lock_archivo:
        informes = cargar_informes(archivo)
        for informe in informes:
            if informe["id"] == informe_id:
                informe["ultimo"] = resultado
        guardar_informes(informes, archivo)


# ── Generación ────────────────────────────────────────────────────────────────

def carpeta_de_salida(informe: dict) -> Path:
    """Carpeta donde se escribe el PDF: la del informe o ``informes/`` por defecto."""
    indicada = (informe.get("carpeta_salida") or "").strip()
    if not indicada:
        return SALIDA_POR_DEFECTO
    carpeta = Path(indicada)
    return carpeta if carpeta.is_absolute() else _RAIZ / carpeta


def nombre_pdf(informe: dict, momento: datetime | None = None) -> str:
    """``{sensor}_{plantilla}_{AAAAMMDD_HHMMSS}.pdf``, sin caracteres problemáticos."""
    sensor = Path(informe["sensor"]).stem
    base = re.sub(r'[\\/:*?"<>|\s]+', "_", f"{sensor}_{informe['plantilla']}").strip("_")
    return f"{base}_{(momento or datetime.now()).strftime('%Y%m%d_%H%M%S')}.pdf"


def generar_uno(informe: dict) -> Path:
    """Genera el PDF de un informe y devuelve la ruta escrita."""
    from utils.generar_informe import generar_informe

    pdf, _ = generar_informe(
        ruta_sensor(informe["sensor"]), informe["plantilla"],
        ultimas_camp=informe.get("ultimas_camp"),
        imagenes=informe.get("imagenes") or None,
    )
    carpeta = carpeta_de_salida(informe)
    carpeta.mkdir(parents=True, exist_ok=True)
    destino = carpeta / nombre_pdf(informe)
    destino.write_bytes(pdf)
    return destino


def lanzar(ids: list[str], archivo: Path | None = None) -> bool:
    """Genera en segundo plano los informes indicados, uno tras otro.

    Devuelve False si ya hay un lote en curso o si ningún id existe.
    """
    global _trabajo
    pedidos = set(ids or [])
    informes = [i for i in cargar_informes(archivo) if i["id"] in pedidos]
    if not informes:
        return False
    with _lock_trabajo:
        if _trabajo is not None and _trabajo["fase"] == "en curso":
            return False
        _trabajo = {
            "fase": "en curso",
            "total": len(informes),
            "hechos": 0,
            "actual": None,
            "resultados": [],
            "inicio": datetime.now().isoformat(timespec="seconds"),
            "fin": None,
        }
    threading.Thread(target=_ejecutar, args=(informes, archivo), daemon=True).start()
    return True


def estado() -> dict | None:
    """Copia del estado del último lote lanzado, o None si no ha habido ninguno."""
    with _lock_trabajo:
        if _trabajo is None:
            return None
        copia = dict(_trabajo)
        copia["resultados"] = list(_trabajo["resultados"])
        return copia


def en_curso() -> bool:
    """True si hay un lote generándose."""
    with _lock_trabajo:
        return _trabajo is not None and _trabajo["fase"] == "en curso"


def _ejecutar(informes: list[dict], archivo: Path | None) -> None:
    for informe in informes:
        etiqueta = f"{informe['sensor']} · {informe['plantilla']}"
        with _lock_trabajo:
            _trabajo["actual"] = etiqueta
        cuando = datetime.now().isoformat(timespec="seconds")
        try:
            destino = generar_uno(informe)
            resultado = {"cuando": cuando, "ok": True, "detalle": str(destino)}
            logger.info("Lote: generado %s", destino)
        except Exception as exc:  # un informe que falla no detiene el lote
            resultado = {"cuando": cuando, "ok": False, "detalle": str(exc) or type(exc).__name__}
            logger.exception("Lote: fallo al generar %s", etiqueta)
        try:
            _anotar_resultado(informe["id"], resultado, archivo)
        except Exception:
            logger.exception("Lote: no se pudo anotar el resultado de %s", etiqueta)
        with _lock_trabajo:
            _trabajo["hechos"] += 1
            _trabajo["resultados"].append({"id": informe["id"], "informe": etiqueta, **resultado})
    with _lock_trabajo:
        _trabajo["fase"] = "terminado"
        _trabajo["actual"] = None
        _trabajo["fin"] = datetime.now().isoformat(timespec="seconds")
