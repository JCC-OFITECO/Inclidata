"""
Impresión por lotes: lista de informes definidos y su generación en segundo plano.

Un "informe" es una fila de la página Lotes: un sensor de ``data/``, una plantilla
de la biblioteca, las imágenes (logos) de sus huecos dinámicos, el número de
últimas campañas y la carpeta de salida. La campaña seleccionada es siempre la
última activa en el momento de generar.

La lista se guarda en ``lotes/informes.json`` y cada ejecución queda anotada en
``lotes/historial.json`` (no versionados). No hay base de datos. La generación
usa ``utils.generar_informe`` y no toca el motor.

Entrega de un lote: los PDF quedan siempre en su carpeta de salida. Además se
puede pedir un paquete para descargar desde el navegador (``"descarga"``) o el
envío por correo (``"correo"``, con ``utils/mailer.py``). Con ``unir`` los
informes del lote se entregan juntos en un único PDF.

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
import zipfile
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

_RAIZ = Path(__file__).resolve().parent.parent
DATA_DIR = _RAIZ / "data"
LOTES_DIR = _RAIZ / "lotes"
ARCHIVO_INFORMES = LOTES_DIR / "informes.json"
ARCHIVO_HISTORIAL = LOTES_DIR / "historial.json"
SALIDA_POR_DEFECTO = _RAIZ / "informes"
PAQUETES_DIR = SALIDA_POR_DEFECTO / "_paquetes"
UNIDOS_DIR = SALIDA_POR_DEFECTO / "_unidos"

ENTREGAS = ("carpeta", "descarga", "correo")
MAX_HISTORIAL = 500
# Un correo admite 25 MB ya codificado; el adjunto crece un 37 % al codificarse.
LIMITE_ADJUNTO_BYTES = 17 * 1024 * 1024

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


def lanzar(ids: list[str], archivo: Path | None = None, *, origen: str = "manual",
           tarea: str | None = None, entrega: str = "carpeta",
           destinatarios: list[str] | None = None, unir: bool = False,
           nombre_archivo: str | None = None) -> bool:
    """Genera en segundo plano los informes indicados, uno tras otro.

    ``entrega``: ``"carpeta"`` (solo se guardan), ``"descarga"`` (además se prepara
    un paquete para bajarlo desde el navegador) o ``"correo"`` (además se envían a
    ``destinatarios``). Con ``unir`` la descarga o el correo llevan un único PDF
    con todos los informes, llamado ``nombre_archivo`` si se indica (ver
    ``nombre_unido``). ``origen`` y ``tarea`` se anotan en el historial.

    Devuelve False si ya hay un lote en curso o si ningún id existe.
    """
    global _trabajo
    if entrega not in ENTREGAS:
        raise LoteError(f"Entrega no válida: {entrega}")
    pedidos = set(ids or [])
    informes = [i for i in cargar_informes(archivo) if i["id"] in pedidos]
    if not informes:
        return False
    with _lock_trabajo:
        if _trabajo is not None and _trabajo["fase"] == "en curso":
            return False
        _trabajo = {
            "id": uuid.uuid4().hex[:10],
            "fase": "en curso",
            "total": len(informes),
            "hechos": 0,
            "actual": None,
            "resultados": [],
            "inicio": datetime.now().isoformat(timespec="seconds"),
            "fin": None,
            "origen": origen,
            "tarea": tarea,
            "entrega": entrega,
            "destinatarios": list(destinatarios or []),
            "unir": bool(unir),
            "nombre_archivo": (nombre_archivo or "").strip() or None,
            "unido": None,
            "descarga": None,
            "correo": None,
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
        _trabajo["actual"] = "Preparando la entrega"
        copia = dict(_trabajo)
        copia["resultados"] = list(_trabajo["resultados"])
    pdfs = [Path(r["detalle"]) for r in copia["resultados"] if r["ok"]]
    descarga, correo, unido, aviso = None, None, None, None
    marca = datetime.now().strftime("%Y%m%d_%H%M%S")
    if copia["unir"] and len(pdfs) > 1:
        try:
            if copia.get("nombre_archivo"):
                # nombre elegido por el usuario: carpeta propia por ejecución para no pisar otras
                destino_unido = UNIDOS_DIR / marca / nombre_unido(None, marca, copia["nombre_archivo"])
            else:
                destino_unido = SALIDA_POR_DEFECTO / nombre_unido(copia.get("tarea"), marca)
            unido = unir_pdfs(pdfs, destino_unido)
        except Exception as exc:
            logger.exception("Lote: no se pudieron unir los PDF")
            aviso = f"No se pudieron unir los informes en un único PDF ({exc}); se entregan separados."
    copia["unido"] = str(unido) if unido else None
    try:
        if copia["entrega"] == "descarga" and pdfs:
            descarga = str(unido or empaquetar(pdfs, f"lote_{marca}")[0])
        elif copia["entrega"] == "correo":
            correo = enviar_por_correo(copia)
    except Exception as exc:
        logger.exception("Lote: fallo en la entrega")
        correo = f"Fallo en la entrega: {exc}"
    if aviso:
        correo = f"{aviso} {correo}" if correo else aviso

    fin = datetime.now().isoformat(timespec="seconds")
    try:
        anotar_ejecucion({
            "id": copia["id"], "inicio": copia["inicio"], "fin": fin,
            "origen": copia["origen"], "tarea": copia["tarea"],
            "total": copia["total"], "correctos": len(pdfs),
            "fallos": [{"informe": r["informe"], "detalle": r["detalle"]}
                       for r in copia["resultados"] if not r["ok"]],
            "archivos": [str(p) for p in pdfs],
            "unido": copia["unido"],
            "entrega": copia["entrega"], "destinatarios": copia["destinatarios"],
            "correo": correo, "nota": None,
        })
    except Exception:
        logger.exception("Lote: no se pudo anotar la ejecución en el historial")
    with _lock_trabajo:
        _trabajo["unido"] = copia["unido"]
        _trabajo["descarga"] = descarga
        _trabajo["correo"] = correo
        _trabajo["fase"] = "terminado"
        _trabajo["actual"] = None
        _trabajo["fin"] = fin


# ── Entrega: paquetes y correo ────────────────────────────────────────────────

def validar_destinatarios(texto: str | list | None) -> list[str]:
    """Convierte un texto con direcciones (separadas por coma, punto y coma o espacios) en lista."""
    if isinstance(texto, (list, tuple)):
        candidatos = [str(t).strip() for t in texto]
    else:
        candidatos = re.split(r"[,;\s]+", texto or "")
    direcciones = [c for c in candidatos if c]
    malas = [d for d in direcciones if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", d)]
    if malas:
        raise LoteError(f"Dirección de correo no válida: {', '.join(malas)}")
    return direcciones


def empaquetar(pdfs: list[Path], nombre_base: str, limite_bytes: int | None = None,
               carpeta: Path | None = None) -> list[Path]:
    """Agrupa los PDF en archivos ``.zip`` dentro de ``informes/_paquetes``.

    Sin límite devuelve un único zip (o el propio PDF si solo hay uno). Con límite
    reparte los PDF en varios zip que no lo superen; un PDF que por sí solo lo
    supera va sin comprimir.
    """
    pdfs = [Path(p) for p in pdfs if Path(p).is_file()]
    if not pdfs:
        return []
    if len(pdfs) == 1:
        return [pdfs[0]]
    grupos: list[list[Path]] = [[]]
    ocupado = 0
    for pdf in pdfs:
        peso = pdf.stat().st_size
        if limite_bytes is not None and grupos[-1] and ocupado + peso > limite_bytes:
            grupos.append([])
            ocupado = 0
        grupos[-1].append(pdf)
        ocupado += peso
    carpeta = carpeta or PAQUETES_DIR
    carpeta.mkdir(parents=True, exist_ok=True)
    salida: list[Path] = []
    for numero, grupo in enumerate(grupos, start=1):
        if len(grupo) == 1 and len(grupos) > 1:
            salida.append(grupo[0])
            continue
        sufijo = f"_parte{numero}" if len(grupos) > 1 else ""
        destino = carpeta / f"{nombre_base}{sufijo}.zip"
        with zipfile.ZipFile(destino, "w", zipfile.ZIP_STORED) as paquete:
            usados: set[str] = set()
            for pdf in grupo:
                nombre = pdf.name
                contador = 2
                while nombre in usados:
                    nombre = f"{pdf.stem}_{contador}{pdf.suffix}"
                    contador += 1
                usados.add(nombre)
                paquete.write(pdf, nombre)
        salida.append(destino)
    return salida


def enviar_por_correo(trabajo: dict) -> str:
    """Envía por correo el resultado de un lote. Devuelve una frase con lo ocurrido."""
    from utils import mailer

    destinatarios = trabajo.get("destinatarios") or []
    if not destinatarios:
        return "Correo no enviado: no hay destinatarios."
    if not mailer.smtp_configurado():
        return "Correo no enviado: falta configurar el correo en el archivo .env."
    resultados = trabajo.get("resultados") or []
    pdfs = [Path(r["detalle"]) for r in resultados if r["ok"]]
    fallos = [r for r in resultados if not r["ok"]]
    titulo = trabajo.get("tarea") or "lote manual"
    fecha = datetime.now().strftime("%d/%m/%Y %H:%M")
    cuerpo = (f"Informes de inclinómetros generados por IncliData.\n\n"
              f"Lote: {titulo}\nFecha: {fecha}\n"
              f"Informes generados: {len(pdfs)} de {trabajo.get('total', len(resultados))}\n")
    if fallos:
        cuerpo += "\nNo se pudieron generar:\n" + "".join(
            f"- {r['informe']}: {r['detalle']}\n" for r in fallos)
    unido = trabajo.get("unido")
    adjuntos = [Path(unido)] if unido and Path(unido).is_file() else pdfs
    grupos, grandes = agrupar_por_tamano(adjuntos, LIMITE_ADJUNTO_BYTES)
    if grandes:
        cuerpo += ("\nNo se adjuntan por superar el tamaño que admite el correo "
                   "(se pueden descargar desde el historial de Lotes):\n"
                   + "".join(f"- {p.name}\n" for p in grandes))
    asunto = f"IncliData: {titulo} ({fecha})"
    grupos = grupos or [[]]  # sin adjuntos se envía igualmente el aviso
    enviados = 0
    for numero, grupo in enumerate(grupos, start=1):
        if mailer.enviar(destinatarios, mailer.resolver_parte(asunto, numero, len(grupos), anexar=True),
                         cuerpo, [str(p) for p in grupo]):
            enviados += 1
    if enviados == len(grupos):
        return f"Correo enviado a {', '.join(destinatarios)} ({enviados} mensaje(s))."
    return (f"Correo incompleto: {enviados} de {len(grupos)} mensaje(s) enviados. "
            "Revisa el registro de la aplicación.")


def agrupar_por_tamano(archivos: list[Path], limite_bytes: int) -> tuple[list[list[Path]], list[Path]]:
    """Reparte los archivos en grupos que no superen el límite, conservando el orden.

    Devuelve ``(grupos, grandes)``; ``grandes`` son los que no caben ni solos.
    """
    grupos: list[list[Path]] = []
    grandes: list[Path] = []
    ocupado = 0
    for archivo in archivos:
        archivo = Path(archivo)
        if not archivo.is_file():
            continue
        peso = archivo.stat().st_size
        if peso > limite_bytes:
            grandes.append(archivo)
            continue
        if not grupos or ocupado + peso > limite_bytes:
            grupos.append([])
            ocupado = 0
        grupos[-1].append(archivo)
        ocupado += peso
    return grupos, grandes


def nombre_unido(tarea: str | None, marca: str, elegido: str | None = None) -> str:
    """Nombre del PDF único de un lote.

    Con ``elegido`` se usa ese nombre tal cual (admite ``{fecha}``, que se sustituye
    por AAAAMMDD), sin caracteres no válidos y con extensión ``.pdf``. Sin él,
    ``{tarea o 'lote'}_{marca}.pdf``.
    """
    if elegido and elegido.strip():
        nombre = elegido.strip().replace("{fecha}", marca[:8])
        if nombre.lower().endswith(".pdf"):
            nombre = nombre[:-4]
        nombre = re.sub(r'[\\/:*?"<>|]+', "_", nombre).strip(" ._")
        return f"{nombre or 'lote'}.pdf"
    base = re.sub(r'[\\/:*?"<>|\s]+', "_", tarea or "lote").strip("_") or "lote"
    return f"{base}_{marca}.pdf"


def unir_pdfs(pdfs: list[Path], destino: Path) -> Path:
    """Une varios PDF en uno, en el orden dado, y comprueba el número de páginas."""
    from pypdf import PdfReader, PdfWriter

    lectores = [PdfReader(str(p)) for p in pdfs]  # se mantienen vivos hasta escribir
    esperadas = sum(len(lector.pages) for lector in lectores)
    escritor = PdfWriter()
    for lector in lectores:
        escritor.append(lector)
    destino = Path(destino)
    destino.parent.mkdir(parents=True, exist_ok=True)
    with open(destino, "wb") as salida:
        escritor.write(salida)
    escritor.close()
    paginas = len(PdfReader(str(destino)).pages)
    if paginas != esperadas:
        destino.unlink(missing_ok=True)
        raise RuntimeError(f"el PDF unido tiene {paginas} páginas y se esperaban {esperadas}")
    return destino


# ── Historial de ejecuciones ──────────────────────────────────────────────────

def cargar_historial(archivo: Path | None = None) -> list[dict]:
    """Ejecuciones anotadas, de la más reciente a la más antigua."""
    archivo = archivo or ARCHIVO_HISTORIAL
    if not archivo.is_file():
        return []
    try:
        datos = json.loads(archivo.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.error("No se pudo leer %s: %s", archivo, exc)
        return []
    ejecuciones = datos.get("ejecuciones") if isinstance(datos, dict) else None
    return [e for e in ejecuciones if isinstance(e, dict)] if isinstance(ejecuciones, list) else []


def anotar_ejecucion(registro: dict, archivo: Path | None = None) -> None:
    """Añade una ejecución al historial, que conserva las ``MAX_HISTORIAL`` más recientes."""
    archivo = archivo or ARCHIVO_HISTORIAL
    with _lock_archivo:
        ejecuciones = [registro] + cargar_historial(archivo)
        archivo.parent.mkdir(parents=True, exist_ok=True)
        temporal = archivo.with_suffix(".tmp")
        temporal.write_text(
            json.dumps({"version": 1, "ejecuciones": ejecuciones[:MAX_HISTORIAL]}, ensure_ascii=False, indent=2),
            encoding="utf-8")
        os.replace(temporal, archivo)


def anotar_no_realizada(tarea: str, total: int, motivo: str, cuando: datetime | None = None) -> None:
    """Deja constancia en el historial de una ejecución programada que no se hizo."""
    momento = (cuando or datetime.now()).isoformat(timespec="seconds")
    anotar_ejecucion({
        "id": uuid.uuid4().hex[:10], "inicio": momento, "fin": momento,
        "origen": "programada", "tarea": tarea, "total": total, "correctos": 0,
        "fallos": [], "archivos": [], "entrega": None, "destinatarios": [],
        "correo": None, "nota": f"No realizada: {motivo}",
    })


def paquete_de_ejecucion(ejecucion_id: str) -> Path | None:
    """Paquete descargable con los PDF de una ejecución del historial que sigan en disco."""
    for ejecucion in cargar_historial():
        if ejecucion.get("id") == ejecucion_id:
            unido = ejecucion.get("unido")
            if unido and Path(unido).is_file():
                return Path(unido)
            partes = empaquetar([Path(a) for a in ejecucion.get("archivos") or []], f"lote_{ejecucion_id}")
            return partes[0] if partes else None
    return None
