"""Helper compartido para funciones de celda con delta horario mínimo.

Dado un histórico y un sensor, devuelve la pareja (fecha_iso, valor) de la
última lectura cuya fecha sea al menos `delta_horas` antes que la lectura
más reciente válida (≤ fecha_limite). Útil para tablas donde la "penúltima"
debe estar suficientemente separada de la "última" para representar una
campaña distinta y no una toma adyacente del mismo día.
"""
from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)


def _to_float(v: Any) -> float | None:
    """Convierte a float; devuelve None si NaN, None o no numérico."""
    if v is None:
        return None
    try:
        f = float(v)
        return None if math.isnan(f) else f
    except (TypeError, ValueError):
        return None


def _parse_fecha_iso(s: str) -> datetime | None:
    """Parsea fechas en formato ISO o YYYY-MM-DD [HH:MM[:SS]]; None si falla."""
    if not s:
        return None
    txt = str(s).strip()
    formatos = (
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
    )
    for fmt in formatos:
        try:
            return datetime.strptime(txt[: len(fmt) + 6].rstrip("Z"), fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(txt.replace("T", " ").rstrip("Z"))
    except ValueError:
        return None


def _recolectar_lecturas(
    historico: list[dict],
    sensor: str,
    fecha_limite: str,
) -> list[tuple[str, float, datetime]]:
    """Devuelve las lecturas válidas del sensor (fecha_iso, valor, dt) ordenadas cronológicamente.

    Aplica los mismos filtros que las funciones de celda: sensor exacto,
    valor numérico no NaN (VALOR o MEDIDA), fecha parseable y <= fecha_limite.
    """
    lecturas: list[tuple[str, float, datetime]] = []
    for reg in historico:
        if reg.get("NOM_SENSOR") != sensor:
            continue
        v_raw = reg.get("VALOR")
        if v_raw is None:
            v_raw = reg.get("MEDIDA")
        v = _to_float(v_raw)
        if v is None:
            continue
        fecha_str = (
            reg.get("FECHA")
            or reg.get("fecha")
            or reg.get("FECHA_LECTURA")
            or reg.get("FECHA_MEDIDA")
            or ""
        )
        if not fecha_str:
            continue
        if fecha_limite and str(fecha_str) > str(fecha_limite):
            continue
        dt = _parse_fecha_iso(str(fecha_str))
        if dt is None:
            continue
        lecturas.append((str(fecha_str), v, dt))
    lecturas.sort(key=lambda t: t[2])
    return lecturas


def buscar_lectura_anterior_con_delta(
    historico: list[dict],
    sensor: str,
    fecha_limite: str,
    delta_horas: float,
) -> tuple[str, float] | None:
    """Devuelve (fecha_iso, valor) de la lectura útil anterior, o None.

    "Lectura útil anterior" = la lectura más reciente del sensor cuya fecha
    sea al menos ``delta_horas`` antes que la última lectura válida del mismo
    sensor (≤ fecha_limite). Si no hay ninguna que cumpla, devuelve None.
    """
    lecturas = _recolectar_lecturas(historico, sensor, fecha_limite)
    if len(lecturas) < 2:
        return None
    _, _, dt_ult = lecturas[-1]
    umbral_dt = dt_ult - timedelta(hours=float(delta_horas))
    for fecha_str, valor, dt in reversed(lecturas[:-1]):
        if dt <= umbral_dt:
            return (fecha_str, valor)
    return None


def buscar_par_lecturas_con_delta(
    historico: list[dict],
    sensor: str,
    fecha_limite: str,
    delta_horas: float,
) -> tuple[tuple[str, float, datetime], tuple[str, float, datetime]] | None:
    """Devuelve ((fecha, valor, dt) última, (fecha, valor, dt) anterior útil), o None.

    Misma semántica de "lectura útil anterior" que
    ``buscar_lectura_anterior_con_delta``, pero devolviendo también la última
    lectura y los ``datetime`` parseados, para poder calcular el intervalo
    real transcurrido entre ambas.
    """
    lecturas = _recolectar_lecturas(historico, sensor, fecha_limite)
    if len(lecturas) < 2:
        return None
    ultima = lecturas[-1]
    umbral_dt = ultima[2] - timedelta(hours=float(delta_horas))
    for candidata in reversed(lecturas[:-1]):
        if candidata[2] <= umbral_dt:
            return (ultima, candidata)
    return None
