"""
Generación de informes PDF de inclinómetros sin depender de la pantalla de Graficar.

Este módulo reúne los pasos que antes vivían dentro del callback del botón
"Generar PDF": sustituir ``$CURRENT`` en la plantilla, construir el contexto del
contrato §2.2 y llamar al motor. Lo usan la página Graficar y el lanzador por
consola, y es la base de la impresión por lotes.

No modifica el motor ni la fachada (``utils/report_engine.py``): solo los llama.

Uso desde consola::

    python -m utils.generar_informe SENSOR.json NOMBRE_PLANTILLA salida.pdf
        [--fecha ISO] [--desde ISO] [--hasta ISO] [--ultimas N]
        [--imagen ELEMENTO=archivo.png ...]
"""
from __future__ import annotations

import argparse
import copy
import json
import logging
import sys
import tempfile
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

JSON_INCLIS_DIR = Path("json_inclis")

# Valores de la pantalla de Graficar cuando el usuario no toca nada. Se usan al
# imprimir sin navegador, para que el resultado coincida con el de la pantalla.
VALORES_POR_DEFECTO: dict = {
    "eje": "depth",
    "orden": "descendente",
    "color_scheme": "monocromo",
    "escala_desplazamiento": "manual",
    "escala_incremento": "manual",
    "valor_positivo_desplazamiento": 20,
    "valor_negativo_desplazamiento": -20,
    "valor_positivo_incremento": 1,
    "valor_negativo_incremento": -1,
    "escala_temporal": "manual",
    "valor_positivo_temporal": 10,
    "valor_negativo_temporal": -10,
    "total_camp": 30,
    "ultimas_camp": 30,
    "cadencia_dias": 30,
}


class InformeError(Exception):
    """Error previsible al preparar un informe (sensor, plantilla o fechas)."""


# ── Piezas compartidas con la pantalla de Graficar ────────────────────────────

def valores_current(eje, orden, color_scheme,
                    escala_desplazamiento, escala_incremento,
                    valor_positivo_desplazamiento, valor_negativo_desplazamiento,
                    valor_positivo_incremento, valor_negativo_incremento,
                    escala_temporal, valor_positivo_temporal, valor_negativo_temporal,
                    total_camp, cadencia_dias) -> dict:
    """Valores de estilo que sustituyen a ``$CURRENT`` en los parámetros de la plantilla.

    Las claves reservadas del motor (fechas, ultimas_camp) no van aquí: viajan
    solo en el contexto.
    """
    ascendente = orden == "ascendente"
    return {
        "eje": eje,
        "orden": ascendente,
        "orden_ascendente": ascendente,
        "color_scheme": color_scheme,
        "escala_desplazamiento": escala_desplazamiento,
        "escala_incremento": escala_incremento,
        "valor_positivo_desplazamiento": valor_positivo_desplazamiento,
        "valor_negativo_desplazamiento": valor_negativo_desplazamiento,
        "valor_positivo_incremento": valor_positivo_incremento,
        "valor_negativo_incremento": valor_negativo_incremento,
        "escala_temporal": escala_temporal,
        "valor_positivo_temporal": valor_positivo_temporal,
        "valor_negativo_temporal": valor_negativo_temporal,
        "total_camp": total_camp,
        "cadencia_dias": cadencia_dias,
    }


def sustituir_current(plantilla: dict, current_values: dict) -> dict:
    """Sustituye ``$CURRENT`` en los parámetros de gráficos y tablas. Modifica y devuelve ``plantilla``."""
    for pagina_data in plantilla.get("paginas", {}).values():
        for elemento in pagina_data.get("elementos", {}).values():
            if elemento.get("tipo") in ("grafico", "tabla") and "configuracion" in elemento:
                parametros = elemento["configuracion"].get("parametros", {})
                for clave, valor in list(parametros.items()):
                    if valor == "$CURRENT" and clave in current_values:
                        parametros[clave] = current_values[clave]
    return plantilla


def sensor_disponible(sensor_id: str | None) -> bool:
    """Indica si el motor encontrará el JSON del sensor en ``json_inclis/``."""
    return bool(sensor_id) and (JSON_INCLIS_DIR / f"{sensor_id}.json").is_file()


def construir_contexto(sensor_id: str, fecha_inicial, fecha_final, fecha_seleccionada,
                       ultimas_camp, imagenes: dict | None = None) -> dict:
    """Contexto de render del contrato §2.2. ``fecha_seleccionada`` se pasa tal cual, sin transformar."""
    context = {
        "sensor": sensor_id,
        "sensores": [sensor_id],
        "fecha_inicial": fecha_inicial,
        "fecha_final": fecha_final,
        "fecha_seleccionada": fecha_seleccionada,
        "ultimas_camp": ultimas_camp,
        "data": {},
    }
    if imagenes:
        context["imagenes_dinamicas"] = dict(imagenes)
    return context


def nombre_archivo_informe(plantilla: dict, momento: datetime | None = None) -> str:
    """Nombre del PDF: ``{nombre_plantilla}_{AAAAMMDD_HHMMSS}.pdf``."""
    nombre = plantilla.get("configuracion", {}).get("nombre_plantilla", "informe") or "informe"
    return f"{nombre}_{(momento or datetime.now()).strftime('%Y%m%d_%H%M%S')}.pdf"


def renderizar_pdf(plantilla: dict, context: dict) -> bytes:
    """Llama al motor y devuelve los bytes del PDF."""
    from utils.report_engine import generate_report_pdf_from_state

    # Archivo temporal cerrado antes de que el motor escriba (compatibilidad Windows)
    tmp = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
    tmp.close()
    ruta_temporal = Path(tmp.name)
    try:
        hitos = generate_report_pdf_from_state(plantilla, context, str(ruta_temporal))
        logger.debug("[PDF-TRACE] motor terminó; tamaño=%d bytes; hitos=%s",
                     ruta_temporal.stat().st_size, hitos)
        return ruta_temporal.read_bytes()
    finally:
        try:
            ruta_temporal.unlink(missing_ok=True)
        except Exception:
            pass


# ── Impresión sin navegador ───────────────────────────────────────────────────

def listar_plantillas() -> list[str]:
    """Plantillas imprimibles: las mismas carpetas de ``biblioteca_plantillas/html`` que ofrece Graficar."""
    carpeta = Path("biblioteca_plantillas") / "html"
    if not carpeta.is_dir():
        return []
    return sorted((p.name for p in carpeta.iterdir() if p.is_dir() and (p / f"{p.name}.json").is_file()),
                  key=str.lower)


def cargar_plantilla(nombre_plantilla: str) -> dict:
    """Carga una plantilla de la biblioteca lista para imprimir, igual que la pantalla de Graficar."""
    from utils.paquete_plantillas import absolutizar_imagenes
    from utils.template_service import _encontrar_json_plantilla

    ruta_json = _encontrar_json_plantilla(nombre_plantilla)
    if not ruta_json or not Path(ruta_json).is_file():
        raise InformeError(f"No se encontró la plantilla '{nombre_plantilla}'.")
    ruta_json = Path(ruta_json)
    plantilla = json.loads(ruta_json.read_text(encoding="utf-8"))
    absolutizar_imagenes(plantilla, ruta_json.parent)
    if "paginas" not in plantilla and "elementos" in plantilla:
        plantilla["paginas"] = {"1": {"elementos": plantilla.get("elementos", {}),
                                      "configuracion": plantilla.get("configuracion", {})}}
    return plantilla


def campanas_activas(datos_sensor: dict) -> list[str]:
    """Fechas (clave ISO original) de las campañas activas con cálculo, de la más antigua a la más reciente."""
    fechas = [
        clave for clave, valor in datos_sensor.items()
        if clave not in ("info", "umbrales") and isinstance(valor, dict) and "calc" in valor
        and valor.get("campaign_info", {}).get("active") is True
    ]
    return sorted(fechas, key=datetime.fromisoformat)


def registrar_sensor(ruta_sensor: str | Path) -> tuple[str, dict]:
    """Deja el JSON del sensor en ``json_inclis/`` para el motor. Devuelve ``(sensor_id, datos)``.

    El identificador sigue la misma regla que la subida en Graficar:
    ``info.nom_sensor`` o, si falta, el nombre del archivo sin extensión.
    """
    ruta_sensor = Path(ruta_sensor)
    if not ruta_sensor.is_file():
        raise InformeError(f"No existe el archivo de sensor: {ruta_sensor}")
    texto = ruta_sensor.read_text(encoding="utf-8")
    try:
        datos = json.loads(texto)
    except json.JSONDecodeError as exc:
        raise InformeError(f"El archivo de sensor no es un JSON válido: {ruta_sensor} ({exc})") from exc
    if not isinstance(datos, dict) or "info" not in datos:
        raise InformeError(f"El archivo no tiene el formato de sensor esperado (falta 'info'): {ruta_sensor}")

    sensor_id = datos.get("info", {}).get("nom_sensor") or ruta_sensor.stem
    JSON_INCLIS_DIR.mkdir(exist_ok=True)
    (JSON_INCLIS_DIR / f"{sensor_id}.json").write_text(texto, encoding="utf-8")
    try:
        from biblioteca_tablas.funciones import columna_incli_json
        columna_incli_json._json_cache.clear()
    except Exception:
        logger.warning("No se pudo limpiar _json_cache de columna_incli_json")
    return sensor_id, datos


def generar_informe(ruta_sensor: str | Path, nombre_plantilla: str, *,
                    fecha_seleccionada: str | None = None,
                    fecha_inicial: str | None = None,
                    fecha_final: str | None = None,
                    ultimas_camp: int | None = None,
                    valores: dict | None = None,
                    imagenes: dict | None = None) -> tuple[bytes, str]:
    """Genera el PDF de un sensor con una plantilla, sin navegador. Devuelve ``(bytes, nombre_sugerido)``.

    Lo no indicado toma el valor que tendría la pantalla recién cargado el sensor:
    rango de la primera a la última campaña activa, y última campaña como seleccionada.
    ``valores`` sobrescribe entradas de ``VALORES_POR_DEFECTO``; ``imagenes`` es
    ``{id_elemento: archivo}`` con archivos de la carpeta ``images/``.
    """
    sensor_id, datos = registrar_sensor(ruta_sensor)
    fechas = campanas_activas(datos)
    if not fechas:
        raise InformeError(f"El sensor '{sensor_id}' no tiene campañas activas con cálculo.")
    if fecha_seleccionada is not None and fecha_seleccionada not in fechas:
        raise InformeError(
            f"La fecha '{fecha_seleccionada}' no es una campaña activa de '{sensor_id}'. "
            f"Última disponible: {fechas[-1]}")

    plantilla = cargar_plantilla(nombre_plantilla)
    opciones = {**VALORES_POR_DEFECTO, **(valores or {})}
    if ultimas_camp is None:
        ultimas_camp = opciones.pop("ultimas_camp")
    else:
        opciones.pop("ultimas_camp")
    sustituir_current(plantilla, valores_current(**opciones))

    if imagenes:
        from utils.imagenes_informe import IMAGES_DIR
        faltan = [archivo for archivo in imagenes.values() if not (Path(IMAGES_DIR) / archivo).is_file()]
        if faltan:
            raise InformeError(f"No están en la carpeta de imágenes: {', '.join(faltan)}")

    context = construir_contexto(
        sensor_id,
        fecha_inicial or fechas[0],
        fecha_final or fechas[-1],
        fecha_seleccionada or fecha_final or fechas[-1],
        ultimas_camp,
        imagenes,
    )
    return renderizar_pdf(plantilla, context), nombre_archivo_informe(plantilla)


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m utils.generar_informe",
        description="Genera el PDF de un inclinómetro sin abrir la aplicación.")
    parser.add_argument("sensor", help="Archivo JSON del sensor")
    parser.add_argument("plantilla", help="Nombre de la plantilla en biblioteca_plantillas")
    parser.add_argument("salida", help="Ruta del PDF a escribir")
    parser.add_argument("--fecha", help="Campaña seleccionada (ISO exacto). Por defecto, la última")
    parser.add_argument("--desde", help="Fecha inicial del rango. Por defecto, la primera campaña")
    parser.add_argument("--hasta", help="Fecha final del rango. Por defecto, la última campaña")
    parser.add_argument("--ultimas", type=int, help="Número de últimas campañas. Por defecto, 30")
    parser.add_argument("--imagen", action="append", default=[], metavar="ELEMENTO=ARCHIVO",
                        help="Imagen de la carpeta images/ para un hueco de la plantilla. Repetible")
    args = parser.parse_args(argv)

    imagenes = {}
    for par in args.imagen:
        elemento, separador, archivo = par.partition("=")
        if not separador or not elemento or not archivo:
            parser.error(f"--imagen debe tener la forma ELEMENTO=ARCHIVO: {par}")
        imagenes[elemento] = archivo

    try:
        pdf, _ = generar_informe(
            args.sensor, args.plantilla,
            fecha_seleccionada=args.fecha, fecha_inicial=args.desde, fecha_final=args.hasta,
            ultimas_camp=args.ultimas, imagenes=imagenes or None)
    except InformeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    salida = Path(args.salida)
    salida.parent.mkdir(parents=True, exist_ok=True)
    salida.write_bytes(pdf)
    print(f"PDF generado: {salida} ({len(pdf)} bytes)")
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    sys.exit(_main())
