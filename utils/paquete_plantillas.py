"""Paquetes de plantillas: transporte de plantillas HTML de Maketator a IncliData.

Un paquete es un ``.zip`` con este contenido::

    manifest.json
    plantilla/{nombre}.json
    plantilla/assets/...            (imágenes estáticas de la plantilla, opcional)

``manifest.json`` (formato versión 1)::

    {
      "formato": "maketator-plantilla",
      "version_formato": 1,
      "nombre": "Incli_vertical_00_iter_5",
      "engine": "html",
      "creado_en": "2026-12-13T14:00:00+00:00",
      "origen": {"aplicacion": "maketator_web", "commit": "48e245f"},
      "scripts": {"graficos": ["html/grafico_inclinometro_v3.py"],
                  "tablas": ["nesima_lect_incli_v2"]},
      "archivos": [{"ruta": "plantilla/Incli_vertical_00_iter_5.json",
                    "sha256": "...", "bytes": 12345}]
    }

Reglas:

- El paquete NUNCA transporta código. Los scripts de gráficos y tablas llegan con el
  re-trasplante del motor; el paquete solo declara cuáles necesita y el importador
  comprueba que existen.
- Solo motor ``html`` (DEC-010).
- La plantilla se instala tal cual en ``biblioteca_plantillas/html/{nombre}/``; el
  importador no modifica su JSON.
- Las imágenes dinámicas (carpeta ``images/`` de Maketator) no forman parte del paquete.

Uso desde consola::

    python -m utils.paquete_plantillas inspeccionar paquete.zip
    python -m utils.paquete_plantillas importar paquete.zip [--sobrescribir]
    python -m utils.paquete_plantillas crear CARPETA_PLANTILLA salida.zip [--imagenes CARPETA]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import shutil
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
PLANTILLAS_HTML_DIR = BASE_DIR / "biblioteca_plantillas" / "html"
GRAFICOS_DIR = BASE_DIR / "biblioteca_graficos"
TABLAS_FUNCIONES_DIR = BASE_DIR / "biblioteca_tablas" / "funciones"

FORMATO = "maketator-plantilla"
VERSION_FORMATO = 1
MOTORES_ADMITIDOS = ("html",)

EXTENSIONES_ASSET = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")
MAX_ARCHIVOS = 500
MAX_BYTES_TOTAL = 100 * 1024 * 1024
MAX_BYTES_ARCHIVO = 25 * 1024 * 1024

_RE_NOMBRE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-\[\] ]{0,99}$")


class PaqueteInvalido(ValueError):
    """El paquete no cumple el formato o no puede instalarse."""


@dataclass
class InformePaquete:
    """Resultado de inspeccionar un paquete sin instalarlo."""

    nombre: str = ""
    engine: str = ""
    origen: dict = field(default_factory=dict)
    archivos: list[str] = field(default_factory=list)
    errores: list[str] = field(default_factory=list)
    avisos: list[str] = field(default_factory=list)
    scripts_faltantes: list[str] = field(default_factory=list)
    imagenes_faltantes: list[str] = field(default_factory=list)
    ya_existe: bool = False

    @property
    def instalable(self) -> bool:
        """True si no hay errores ni scripts faltantes."""
        return not self.errores and not self.scripts_faltantes


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------

def _sha256(datos: bytes) -> str:
    return hashlib.sha256(datos).hexdigest()


def nombre_valido(nombre: str) -> bool:
    """Indica si ``nombre`` sirve como nombre de carpeta de plantilla."""
    return bool(_RE_NOMBRE.match(nombre or "")) and ".." not in nombre and not nombre.endswith((" ", "."))


def _ruta_segura(ruta: str) -> bool:
    """Rechaza rutas absolutas, con ``..``, con barra invertida o con unidad."""
    if not ruta or "\\" in ruta or ":" in ruta or ruta.startswith("/"):
        return False
    partes = PurePosixPath(ruta).parts
    return bool(partes) and all(p not in ("..", ".", "") for p in partes)


def referencias_de_plantilla(plantilla: dict) -> dict:
    """Extrae del JSON de plantilla los scripts y las imágenes estáticas que referencia.

    Returns:
        ``{"graficos": [...], "tablas": [...], "imagenes": [...]}`` con listas ordenadas
        y sin duplicados. Las imágenes son rutas relativas a la carpeta de la plantilla;
        se ignoran las incrustadas (``data:``) y las URL.
    """
    graficos: set[str] = set()
    tablas: set[str] = set()
    imagenes: set[str] = set()

    def _ruta_imagen(valor) -> None:
        if isinstance(valor, str) and valor and not valor.startswith(("data:", "http://", "https://", "file:")):
            imagenes.add(valor.replace("\\", "/"))

    def _recorrer(nodo, clave_padre: str = "") -> None:
        if isinstance(nodo, dict):
            tipo = nodo.get("tipo")
            if tipo in ("imagen", "sinoptico"):
                img = nodo.get("imagen") or (nodo.get("sinoptico_config") or {}).get("imagen") or {}
                ruta = (img.get("ruta_nueva") or img.get("ruta")) if isinstance(img, dict) else None
                _ruta_imagen(ruta or (nodo.get("contenido") or {}).get("src"))
            for clave, valor in nodo.items():
                if clave == "script" and clave_padre == "configuracion" and isinstance(valor, str) and valor:
                    graficos.add(valor.replace("\\", "/"))
                elif clave == "funcion" and clave_padre == "origen" and isinstance(valor, str) and valor:
                    tablas.add(valor)
                _recorrer(valor, clave)
        elif isinstance(nodo, list):
            for valor in nodo:
                _recorrer(valor, clave_padre)

    _recorrer(plantilla)
    return {"graficos": sorted(graficos), "tablas": sorted(tablas), "imagenes": sorted(imagenes)}


def _existe_script_grafico(script: str, graficos_dir: Path) -> bool:
    nombre = script if script.endswith(".py") else f"{script}.py"
    if not _ruta_segura(nombre):
        return False
    return (graficos_dir / nombre).is_file() or (graficos_dir / "html" / nombre).is_file()


def _existe_funcion_tabla(funcion: str, funciones_dir: Path) -> bool:
    nombre = funcion[:-3] if funcion.endswith(".py") else funcion
    if not re.fullmatch(r"[A-Za-z0-9_]+", nombre):
        return False
    return (funciones_dir / f"{nombre}.py").is_file()


def absolutizar_imagenes(plantilla: dict, carpeta_plantilla: str | Path) -> int:
    """Convierte en absolutas las rutas de imagen relativas a la carpeta de la plantilla.

    El motor, cuando renderiza desde un estado en memoria (como hace Graficar), no conoce
    la carpeta de la plantilla y no puede resolver rutas como ``assets/logo.png``; sí
    acepta rutas absolutas. Esta función modifica ``plantilla`` en memoria (nunca el
    archivo) sustituyendo cada ruta relativa cuyo archivo exista dentro de la carpeta.

    Returns:
        Número de rutas sustituidas.
    """
    carpeta = Path(carpeta_plantilla).resolve()
    cambios = 0

    def _absoluta(valor) -> str | None:
        if not isinstance(valor, str) or not valor:
            return None
        if valor.startswith(("data:", "http://", "https://", "file:")):
            return None
        relativa = valor.replace("\\", "/")
        if not _ruta_segura(relativa):
            return None
        candidata = carpeta.joinpath(*PurePosixPath(relativa).parts)
        return str(candidata) if candidata.is_file() else None

    def _recorrer(nodo) -> None:
        nonlocal cambios
        if isinstance(nodo, dict):
            if nodo.get("tipo") in ("imagen", "sinoptico"):
                img = nodo.get("imagen")
                if not isinstance(img, dict):
                    img = (nodo.get("sinoptico_config") or {}).get("imagen")
                contenido = nodo.get("contenido")
                # Mismo orden de prioridad que el motor: ruta_nueva, ruta, contenido.src
                candidatos = []
                if isinstance(img, dict):
                    candidatos += [(img, "ruta_nueva"), (img, "ruta")]
                if isinstance(contenido, dict):
                    candidatos.append((contenido, "src"))
                for contenedor, clave in candidatos:
                    if contenedor.get(clave):
                        nueva = _absoluta(contenedor[clave])
                        if nueva:
                            contenedor[clave] = nueva
                            cambios += 1
                        break
            for valor in nodo.values():
                _recorrer(valor)
        elif isinstance(nodo, list):
            for valor in nodo:
                _recorrer(valor)

    _recorrer(plantilla)
    return cambios


# ---------------------------------------------------------------------------
# Inspección
# ---------------------------------------------------------------------------

def _leer_paquete(ruta_zip: Path) -> tuple[dict, dict[str, bytes], list[str]]:
    """Abre el zip y devuelve ``(manifest, {ruta: bytes}, errores)`` tras validar su forma."""
    errores: list[str] = []
    contenido: dict[str, bytes] = {}
    manifest: dict = {}
    try:
        zf = zipfile.ZipFile(ruta_zip)
    except (zipfile.BadZipFile, OSError) as exc:
        return {}, {}, [f"No es un archivo zip legible: {exc}"]
    with zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if len(infos) > MAX_ARCHIVOS:
            return {}, {}, [f"Demasiados archivos ({len(infos)}; máximo {MAX_ARCHIVOS})."]
        total = sum(i.file_size for i in infos)
        if total > MAX_BYTES_TOTAL:
            return {}, {}, [f"El paquete descomprimido ocupa {total} bytes (máximo {MAX_BYTES_TOTAL})."]
        for info in infos:
            ruta = info.filename
            if not _ruta_segura(ruta):
                errores.append(f"Ruta no permitida dentro del paquete: '{ruta}'.")
                continue
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                errores.append(f"El paquete contiene un enlace simbólico: '{ruta}'.")
                continue
            if info.file_size > MAX_BYTES_ARCHIVO:
                errores.append(f"Archivo demasiado grande: '{ruta}' ({info.file_size} bytes).")
                continue
            if ruta in contenido:
                errores.append(f"Ruta repetida dentro del paquete: '{ruta}'.")
                continue
            contenido[ruta] = zf.read(info)
    if "manifest.json" not in contenido:
        errores.append("Falta manifest.json en la raíz del paquete.")
        return {}, contenido, errores
    try:
        manifest = json.loads(contenido["manifest.json"].decode("utf-8"))
        if not isinstance(manifest, dict):
            raise ValueError("no es un objeto JSON")
    except (ValueError, UnicodeDecodeError) as exc:
        errores.append(f"manifest.json no es JSON válido: {exc}")
        manifest = {}
    return manifest, contenido, errores


def inspeccionar_paquete(
    ruta_zip: str | Path,
    *,
    plantillas_dir: Path | None = None,
    graficos_dir: Path | None = None,
    funciones_dir: Path | None = None,
) -> InformePaquete:
    """Valida un paquete sin instalar nada y devuelve un informe.

    Comprueba la forma del zip, el manifiesto, las sumas SHA-256, que la plantilla sea
    JSON válido de motor ``html``, que los scripts que necesita existan en esta
    instalación y que las imágenes estáticas referenciadas viajen en el paquete.
    """
    plantillas_dir = plantillas_dir or PLANTILLAS_HTML_DIR
    graficos_dir = graficos_dir or GRAFICOS_DIR
    funciones_dir = funciones_dir or TABLAS_FUNCIONES_DIR

    informe = InformePaquete()
    manifest, contenido, errores = _leer_paquete(Path(ruta_zip))
    informe.errores.extend(errores)
    informe.archivos = sorted(contenido)
    if not manifest:
        return informe

    if manifest.get("formato") != FORMATO:
        informe.errores.append(f"Formato de paquete desconocido: {manifest.get('formato')!r}.")
    if manifest.get("version_formato") != VERSION_FORMATO:
        informe.errores.append(
            f"Versión de formato no admitida: {manifest.get('version_formato')!r} (se admite {VERSION_FORMATO})."
        )
    nombre = manifest.get("nombre")
    informe.nombre = nombre if isinstance(nombre, str) else ""
    informe.engine = str(manifest.get("engine") or "")
    informe.origen = manifest.get("origen") if isinstance(manifest.get("origen"), dict) else {}
    if not nombre_valido(informe.nombre):
        informe.errores.append(f"Nombre de plantilla no válido: {nombre!r}.")
        return informe
    if informe.engine not in MOTORES_ADMITIDOS:
        informe.errores.append(
            f"Motor '{informe.engine}' no admitido: IncliData solo usa el motor html."
        )

    # Archivos: solo plantilla/{nombre}.json y plantilla/assets/**
    ruta_json = f"plantilla/{informe.nombre}.json"
    for ruta in contenido:
        if ruta in ("manifest.json", ruta_json):
            continue
        if ruta.startswith("plantilla/assets/") and ruta.lower().endswith(EXTENSIONES_ASSET):
            continue
        informe.errores.append(f"Archivo no admitido en el paquete: '{ruta}'.")

    # Sumas de comprobación
    declarados = manifest.get("archivos")
    if not isinstance(declarados, list):
        informe.errores.append("El manifiesto no trae la lista 'archivos'.")
        declarados = []
    rutas_declaradas: set[str] = set()
    for item in declarados:
        ruta = item.get("ruta") if isinstance(item, dict) else None
        if not isinstance(ruta, str):
            informe.errores.append("Entrada de 'archivos' sin 'ruta'.")
            continue
        rutas_declaradas.add(ruta)
        if ruta not in contenido:
            informe.errores.append(f"El manifiesto declara '{ruta}' pero no está en el paquete.")
        elif _sha256(contenido[ruta]) != item.get("sha256"):
            informe.errores.append(f"La suma SHA-256 de '{ruta}' no coincide: paquete alterado o dañado.")
    for ruta in contenido:
        if ruta != "manifest.json" and ruta not in rutas_declaradas:
            informe.errores.append(f"'{ruta}' está en el paquete pero no en el manifiesto.")

    # Plantilla
    if ruta_json not in contenido:
        informe.errores.append(f"Falta {ruta_json}.")
        return informe
    try:
        plantilla = json.loads(contenido[ruta_json].decode("utf-8"))
        if not isinstance(plantilla, dict):
            raise ValueError("no es un objeto JSON")
    except (ValueError, UnicodeDecodeError) as exc:
        informe.errores.append(f"La plantilla no es JSON válido: {exc}")
        return informe
    if not isinstance(plantilla.get("paginas"), (dict, list)):
        informe.errores.append("La plantilla no tiene el bloque 'paginas'.")
    engine_plantilla = plantilla.get("engine") or (plantilla.get("configuracion") or {}).get("engine") or "html"
    if engine_plantilla not in MOTORES_ADMITIDOS:
        informe.errores.append(f"La plantilla declara el motor '{engine_plantilla}', no admitido.")
    nombre_interno = (plantilla.get("configuracion") or {}).get("nombre_plantilla")
    if nombre_interno and nombre_interno != informe.nombre:
        informe.avisos.append(
            f"El nombre interno de la plantilla ('{nombre_interno}') no coincide con el del paquete."
        )

    refs = referencias_de_plantilla(plantilla)
    for script in refs["graficos"]:
        if not _existe_script_grafico(script, graficos_dir):
            informe.scripts_faltantes.append(f"gráfico: {script}")
    for funcion in refs["tablas"]:
        if not _existe_funcion_tabla(funcion, funciones_dir):
            informe.scripts_faltantes.append(f"tabla: {funcion}")
    for imagen in refs["imagenes"]:
        if f"plantilla/{imagen}" not in contenido:
            informe.imagenes_faltantes.append(imagen)
    if informe.imagenes_faltantes:
        informe.avisos.append(
            "Hay imágenes referenciadas que no viajan en el paquete; el informe las omitirá: "
            + ", ".join(informe.imagenes_faltantes)
        )

    informe.ya_existe = (plantillas_dir / informe.nombre).exists()
    return informe


# ---------------------------------------------------------------------------
# Importación
# ---------------------------------------------------------------------------

def importar_paquete(
    ruta_zip: str | Path,
    *,
    sobrescribir: bool = False,
    plantillas_dir: Path | None = None,
    graficos_dir: Path | None = None,
    funciones_dir: Path | None = None,
) -> InformePaquete:
    """Instala la plantilla de un paquete en ``biblioteca_plantillas/html/{nombre}/``.

    La instalación es todo o nada: se prepara en una carpeta temporal junto al destino
    y se mueve al final. Si la plantilla ya existe solo se reemplaza con
    ``sobrescribir=True``.

    Raises:
        PaqueteInvalido: si el paquete no es instalable o la plantilla ya existe.
    """
    plantillas_dir = plantillas_dir or PLANTILLAS_HTML_DIR
    informe = inspeccionar_paquete(
        ruta_zip, plantillas_dir=plantillas_dir, graficos_dir=graficos_dir, funciones_dir=funciones_dir
    )
    if informe.errores:
        raise PaqueteInvalido("; ".join(informe.errores))
    if informe.scripts_faltantes:
        raise PaqueteInvalido(
            "Esta instalación no tiene los scripts que la plantilla necesita ("
            + ", ".join(informe.scripts_faltantes)
            + "). Hay que re-trasplantar el motor desde Maketator antes de importarla."
        )
    destino = plantillas_dir / informe.nombre
    if destino.exists() and not sobrescribir:
        raise PaqueteInvalido(
            f"La plantilla '{informe.nombre}' ya existe. Use la opción de sobrescribir para reemplazarla."
        )

    _, contenido, _ = _leer_paquete(Path(ruta_zip))
    plantillas_dir.mkdir(parents=True, exist_ok=True)
    temporal = Path(tempfile.mkdtemp(prefix=f".{informe.nombre}_", dir=plantillas_dir))
    try:
        for ruta, datos in contenido.items():
            if not ruta.startswith("plantilla/"):
                continue
            archivo = temporal.joinpath(*PurePosixPath(ruta).parts[1:])
            archivo.parent.mkdir(parents=True, exist_ok=True)
            archivo.write_bytes(datos)
        if destino.exists():
            shutil.rmtree(destino)
        temporal.rename(destino)
    except Exception:
        shutil.rmtree(temporal, ignore_errors=True)
        raise
    logger.info("Plantilla '%s' importada en %s", informe.nombre, destino)
    return informe


# ---------------------------------------------------------------------------
# Creación (empaquetador de referencia)
# ---------------------------------------------------------------------------

def crear_paquete(
    carpeta_plantilla: str | Path,
    destino_zip: str | Path,
    *,
    origen: dict | None = None,
    carpetas_imagenes: list[Path] | None = None,
) -> dict:
    """Crea un paquete a partir de una carpeta de plantilla ``{nombre}/{nombre}.json``.

    Sirve de referencia para el exportador de Maketator y para preparar paquetes a mano.
    Incluye ``assets/`` de la carpeta y, si una imagen referenciada no está allí, la busca
    por nombre de archivo en ``carpetas_imagenes`` y la coloca en la ruta que espera la
    plantilla. El JSON viaja sin modificar.

    Returns:
        El manifiesto escrito.
    """
    carpeta = Path(carpeta_plantilla)
    nombre = carpeta.name
    if not nombre_valido(nombre):
        raise PaqueteInvalido(f"Nombre de plantilla no válido: {nombre!r}.")
    ruta_json = carpeta / f"{nombre}.json"
    if not ruta_json.is_file():
        raise PaqueteInvalido(f"No existe {ruta_json}.")
    datos_json = ruta_json.read_bytes()
    try:
        plantilla = json.loads(datos_json.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise PaqueteInvalido(f"La plantilla no es JSON válido: {exc}") from exc
    engine = plantilla.get("engine") or (plantilla.get("configuracion") or {}).get("engine") or "html"
    if engine not in MOTORES_ADMITIDOS:
        raise PaqueteInvalido(f"Motor '{engine}' no admitido en paquetes para IncliData.")

    archivos: dict[str, bytes] = {f"plantilla/{nombre}.json": datos_json}
    assets = carpeta / "assets"
    if assets.is_dir():
        for archivo in sorted(assets.rglob("*")):
            if archivo.is_file() and archivo.suffix.lower() in EXTENSIONES_ASSET:
                archivos[f"plantilla/{archivo.relative_to(carpeta).as_posix()}"] = archivo.read_bytes()

    refs = referencias_de_plantilla(plantilla)
    for imagen in refs["imagenes"]:
        clave = f"plantilla/{imagen}"
        if clave in archivos or not _ruta_segura(imagen) or not imagen.startswith("assets/"):
            continue
        if not imagen.lower().endswith(EXTENSIONES_ASSET):
            continue
        for carpeta_img in carpetas_imagenes or []:
            candidata = Path(carpeta_img) / PurePosixPath(imagen).name
            if candidata.is_file():
                archivos[clave] = candidata.read_bytes()
                break

    manifest = {
        "formato": FORMATO,
        "version_formato": VERSION_FORMATO,
        "nombre": nombre,
        "engine": engine,
        "creado_en": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "origen": origen or {},
        "scripts": {"graficos": refs["graficos"], "tablas": refs["tablas"]},
        "archivos": [
            {"ruta": ruta, "sha256": _sha256(datos), "bytes": len(datos)}
            for ruta, datos in sorted(archivos.items())
        ],
    }
    destino = Path(destino_zip)
    destino.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destino, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        for ruta, datos in sorted(archivos.items()):
            zf.writestr(ruta, datos)
    return manifest


# ---------------------------------------------------------------------------
# Consola
# ---------------------------------------------------------------------------

def _imprimir_informe(informe: InformePaquete) -> None:
    lineas = [
        f"Plantilla: {informe.nombre or '(desconocida)'}   motor: {informe.engine or '?'}",
        f"Origen: {informe.origen or '(sin datos)'}",
        f"Archivos: {len(informe.archivos)}",
    ]
    lineas += [f"ERROR: {e}" for e in informe.errores]
    lineas += [f"FALTA SCRIPT: {s}" for s in informe.scripts_faltantes]
    lineas += [f"AVISO: {a}" for a in informe.avisos]
    if informe.ya_existe:
        lineas.append("AVISO: la plantilla ya existe en esta instalación.")
    lineas.append("Resultado: " + ("instalable" if informe.instalable else "NO instalable"))
    sys.stdout.write("\n".join(lineas) + "\n")


def main(argv: list[str] | None = None) -> int:
    """Punto de entrada de consola. Devuelve 0 si todo fue bien, 1 si no."""
    parser = argparse.ArgumentParser(prog="python -m utils.paquete_plantillas", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="orden", required=True)
    p_ins = sub.add_parser("inspeccionar", help="Valida un paquete sin instalarlo")
    p_ins.add_argument("paquete")
    p_imp = sub.add_parser("importar", help="Instala la plantilla de un paquete")
    p_imp.add_argument("paquete")
    p_imp.add_argument("--sobrescribir", action="store_true", help="Reemplaza la plantilla si ya existe")
    p_cre = sub.add_parser("crear", help="Crea un paquete desde una carpeta de plantilla")
    p_cre.add_argument("carpeta")
    p_cre.add_argument("salida")
    p_cre.add_argument("--imagenes", action="append", default=[], help="Carpeta donde buscar imágenes referenciadas")
    args = parser.parse_args(argv)

    try:
        if args.orden == "inspeccionar":
            informe = inspeccionar_paquete(args.paquete)
            _imprimir_informe(informe)
            return 0 if informe.instalable else 1
        if args.orden == "importar":
            informe = importar_paquete(args.paquete, sobrescribir=args.sobrescribir)
            _imprimir_informe(informe)
            sys.stdout.write(f"Importada en {PLANTILLAS_HTML_DIR / informe.nombre}\n")
            return 0
        manifest = crear_paquete(args.carpeta, args.salida, carpetas_imagenes=[Path(c) for c in args.imagenes])
        sys.stdout.write(f"Paquete creado: {args.salida} ({len(manifest['archivos'])} archivos)\n")
        return 0
    except PaqueteInvalido as exc:
        sys.stdout.write(f"ERROR: {exc}\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
