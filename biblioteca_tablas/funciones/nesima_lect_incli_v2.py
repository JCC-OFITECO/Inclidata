"""Función de celda v2: fecha de la n-ésima lectura activa de un inclinómetro JSON.

Versión iter_4 de :mod:`nesima_lect_incli`. Comparte contrato de entrada
(``sensor``, ``posicion``, ``max_lecturas``, ``fecha_fin``) pero delega la
selección de campañas en el helper canónico
:func:`utils.campanas_inclis.seleccionar_campanas`, garantizando así que
la tabla y los gráficos de perfiles (``grafico_inclinometro_v3``) y
leyenda (``grafico_escala_inclis_v2``) muestren exactamente el mismo
conjunto de campañas cuando se les pasan los mismos parámetros.

Novedades respecto a v1
-----------------------
* Parámetros nuevos ``total_camp`` (default 20) y ``cadencia_dias``
  (default 10) que se propagan al helper canónico.
* Parámetro nuevo ``fecha_inicio`` (opcional) para acotar por rango.
* La selección ya no se limita a las últimas ``max_lecturas`` cronológicas
  puras: primero se aplica el algoritmo IncliData (últimas ``max_lecturas``
  consecutivas + retroceso por cadencia hasta ``total_camp``), y luego el
  subconjunto visible en la tabla son las últimas
  ``min(max_lecturas, len(seleccionadas))`` de ese conjunto. Se conserva
  el comportamiento de huecos a la DERECHA de la tabla cuando la posición
  excede el nº de campañas disponibles (devuelve ``None``).

Comportamiento de llenado (idéntico a v1 para el usuario final)
--------------------------------------------------------------
``posicion=1`` devuelve la más antigua del subconjunto visible;
``posicion=max_lecturas`` la más reciente. Posiciones fuera de rango
devuelven ``None`` → huecos a la derecha.
"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_JSON_INCLIS_DIR = Path(__file__).resolve().parent.parent.parent / "json_inclis"

# Permitir el import del helper cuando el módulo se importa por ruta
# de sistema desde el registry de funciones de celda.
_PROJECT_ROOT = _JSON_INCLIS_DIR.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from utils.campanas_inclis import seleccionar_campanas  # noqa: E402

# ─────────────────────────────────────────────────────────────────────────────
CELL_FUNCTION_METADATA: dict[str, Any] = {
    "nombre": "nesima_lect_incli_v2",
    "devuelve": "texto",
    "descripcion": {
        "es": (
            "Fecha (ISO) de la n-ésima lectura activa del inclinómetro usando el "
            "helper canónico seleccionar_campanas. Comparte algoritmo con "
            "grafico_inclinometro_v3 y grafico_escala_inclis_v2 (total_camp, "
            "cadencia_dias). Devuelve None si la posición excede las campañas "
            "seleccionadas — hueco a la derecha."
        ),
        "en": (
            "Date (ISO) of the n-th active inclinometer reading using the "
            "canonical seleccionar_campanas helper. Shares the algorithm with "
            "grafico_inclinometro_v3 and grafico_escala_inclis_v2 (total_camp, "
            "cadencia_dias). Returns None if the position exceeds the selected "
            "campaigns — gap on the right."
        ),
    },
    "parametros": [
        {
            "nombre": "sensor",
            "tipo": "texto",
            "descripcion": {
                "es": (
                    "Nombre del sensor (stem del JSON en json_inclis/). "
                    "Puede ser ref:ancla, ref:literal o ref:contexto."
                ),
                "en": (
                    "Sensor name (JSON stem in json_inclis/). "
                    "Can be ref:ancla, ref:literal or ref:contexto."
                ),
            },
        },
        {
            "nombre": "posicion",
            "tipo": "numero",
            "descripcion": {
                "es": (
                    "Posición de la lectura (1 = más antigua del subconjunto "
                    "visible, max_lecturas = más reciente). Valores fuera de "
                    "rango devuelven None."
                ),
                "en": (
                    "Reading position (1 = oldest of the visible "
                    "subset, max_lecturas = most recent). Out-of-range "
                    "values return None."
                ),
            },
        },
        {
            "nombre": "max_lecturas",
            "tipo": "numero",
            "descripcion": {
                "es": (
                    "Número máximo de lecturas visibles en la tabla (default 6). "
                    "Recorta el subconjunto que devuelve seleccionar_campanas."
                ),
                "en": (
                    "Maximum number of visible readings in the table (default 6). "
                    "Trims the subset returned by seleccionar_campanas."
                ),
            },
        },
        {
            "nombre": "total_camp",
            "tipo": "numero",
            "descripcion": {
                "es": (
                    "Nº máximo total de campañas a considerar por el algoritmo "
                    "IncliData antes de aplicar el recorte max_lecturas "
                    "(default 20)."
                ),
                "en": (
                    "Maximum total number of campaigns considered by the "
                    "IncliData algorithm before applying the max_lecturas trim "
                    "(default 20)."
                ),
            },
        },
        {
            "nombre": "cadencia_dias",
            "tipo": "numero",
            "descripcion": {
                "es": (
                    "Salto mínimo en días entre campañas históricas al retroceder "
                    "más allá de las ultimas_camp más recientes (default 10)."
                ),
                "en": (
                    "Minimum gap in days between historical campaigns when going "
                    "back beyond the most recent ultimas_camp (default 10)."
                ),
            },
        },
        {
            "nombre": "fecha_inicio",
            "tipo": "texto",
            "descripcion": {
                "es": (
                    "Fecha desde la que considerar campañas (YYYY-MM-DD o ISO "
                    "completo). Vacío = sin límite inferior."
                ),
                "en": (
                    "Date from which to consider campaigns (YYYY-MM-DD or full "
                    "ISO). Empty = no lower bound."
                ),
            },
        },
        {
            "nombre": "fecha_fin",
            "tipo": "texto",
            "descripcion": {
                "es": (
                    "Fecha tope del informe (YYYY-MM-DD o ISO completo). "
                    "Solo se incluyen campañas con clave <= fecha_fin."
                ),
                "en": (
                    "Report end date (YYYY-MM-DD or full ISO). "
                    "Only campaigns with key <= fecha_fin are included."
                ),
            },
        },
    ],
}

# ─────────────────────────────────────────────────────────────────────────────


def _cargar_datos_sensor(sensor: str) -> dict:
    """Carga el JSON crudo del sensor (dict completo con info/umbrales/campañas).

    Devuelve un dict vacío si el archivo no existe o no parsea.
    """
    ruta = _JSON_INCLIS_DIR / f"{sensor}.json"
    if not ruta.is_file():
        logger.warning("[nesima_lect_incli_v2] Archivo no encontrado: %s", ruta)
        return {}
    try:
        with ruta.open(encoding="utf-8") as f:
            return json.load(f)
    except Exception as exc:      # noqa: BLE001 — errores heterogéneos de JSON/IO
        logger.warning("[nesima_lect_incli_v2] Error leyendo %s: %s", ruta, exc)
        return {}


def evaluate(
    params: dict[str, Any],
    data: dict[str, Any],
    context: dict[str, Any],
) -> str | None:
    """Devuelve la fecha ISO de la n-ésima lectura activa (v2).

    Algoritmo:
      1. Se cargan las campañas del sensor y se seleccionan usando el
         helper canónico ``seleccionar_campanas`` con parámetros
         ``total_camp``, ``ultimas_camp=max_lecturas``, ``cadencia_dias``,
         ``fecha_inicio`` y ``fecha_fin``.
      2. Se recorta a las últimas ``min(max_lecturas, len(seleccionadas))``
         campañas del conjunto seleccionado.
      3. Se devuelve la clave en la posición solicitada (1-indexado sobre
         el subconjunto).

    Args:
        params:
            - ``sensor`` (str): stem del JSON en ``json_inclis/``.
            - ``posicion`` (int): posición 1-indexada dentro del subconjunto
              visible.
            - ``max_lecturas`` (int): tamaño del subconjunto visible
              (default 6).
            - ``total_camp`` (int): total del algoritmo IncliData (default 20).
            - ``cadencia_dias`` (int): salto mínimo (default 10).
            - ``fecha_inicio`` (str): opcional, límite inferior.
            - ``fecha_fin`` (str): límite superior; fallback al contexto.
        data:    No se utiliza (compatibilidad con el contrato de funciones
            de celda del motor).
        context: Fallback de ``fecha_inicio`` / ``fecha_fin`` si no están
            en ``params``.

    Returns:
        Fecha ISO (str) o ``None`` si la posición excede las campañas
        disponibles del subconjunto visible.
    """
    sensor: str = params.get("sensor") or ""
    posicion: int = int(params.get("posicion") or 1)
    max_lecturas: int = int(params.get("max_lecturas") or 6)
    total_camp: int = int(params.get("total_camp") or 20)
    cadencia_dias: int = int(params.get("cadencia_dias") or 10)

    fecha_fin: str = (
        params.get("fecha_fin")
        or context.get("fecha_fin")
        or context.get("fecha_final")
        or ""
    )
    fecha_inicio: str = (
        params.get("fecha_inicio")
        or context.get("fecha_inicio")
        or context.get("fecha_inicial")
        or ""
    )

    if not sensor:
        return None

    datos = _cargar_datos_sensor(sensor)
    if not datos:
        return None

    seleccionadas = seleccionar_campanas(
        datos,
        total_camp=total_camp,
        ultimas_camp=max_lecturas,
        cadencia_dias=cadencia_dias,
        fecha_inicio=fecha_inicio,
        fecha_fin=fecha_fin,
    )
    if not seleccionadas:
        return None

    # El subconjunto visible son las últimas max_lecturas campañas del
    # conjunto seleccionado (ordenado más antigua → más reciente por el
    # propio helper).
    n_visible = min(max_lecturas, len(seleccionadas))
    subconjunto = seleccionadas[-n_visible:]

    idx = posicion - 1
    return subconjunto[idx] if 0 <= idx < len(subconjunto) else None
