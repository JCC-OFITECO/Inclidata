"""Helper canónico de selección de campañas inclinométricas.

Utilizado por ``grafico_inclinometro_v3``, ``grafico_escala_inclis_v2`` y
``nesima_lect_incli_v2`` para garantizar que los tres elementos seleccionan
exactamente las mismas campañas dado el mismo conjunto de parámetros
(``total_camp``, ``ultimas_camp``, ``cadencia_dias``, ``fecha_inicio``,
``fecha_fin``).

Algoritmo IncliData:
  1. Se filtran las campañas ``active is True`` (se descartan las claves
     ``info`` y ``umbrales``).
  2. Se aplica el filtro de rango de fechas ``[fecha_inicio, fecha_fin]``.
  3. Se toman las ``ultimas_camp`` más recientes de forma consecutiva.
  4. Se retrocede con cadencia ``>= cadencia_dias`` días hasta completar
     ``total_camp`` campañas (o hasta agotar el histórico disponible).
  5. Se devuelve la lista **ordenada de más antigua a más reciente**.

Contrato de fechas
------------------
``fecha_inicio`` / ``fecha_fin`` aceptan varios formatos vía
``_parse_fecha_tolerante`` (que reemplaza al antiguo ``_parse_iso_date``):

  * ``datetime.fromisoformat`` — ISO estándar (``2026-05-31T00:00:00``,
    ``2026-05-31``, etc.).
  * ``"%Y-%m-%d %H:%M"`` — formato compacto con espacio.
  * ``"%Y-%m-%d %H:%M:%S"`` — con segundos.
  * ``"%d/%m/%Y"`` — formato humano ES.
  * Último recurso: ``s[:10]`` con ``"%Y-%m-%d"``.

Devuelve ``None`` cuando la cadena está vacía, es ``None``, empieza por
``"$"`` (token sin resolver) o no encaja en ninguno de los formatos.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

_EXCLUIDAS_JSON = frozenset({"info", "umbrales"})

_FORMATOS_FECHA: tuple[str, ...] = (
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d %H:%M:%S",
    "%d/%m/%Y",
)


def _parse_fecha_tolerante(s: Any) -> datetime | None:
    """Parsea una fecha aceptando varios formatos.

    Devuelve ``None`` para valores vacíos, tokens ``$...`` o formatos
    no reconocidos. Reemplaza al antiguo ``_parse_iso_date`` que fallaba
    con formatos compactos tipo ``"YYYY-MM-DD HH:MM"``.

    Args:
        s: Cadena o valor a parsear.

    Returns:
        ``datetime`` correspondiente o ``None`` si no se pudo parsear.
    """
    if s is None:
        return None
    texto = str(s).strip()
    if not texto or texto.startswith("$"):
        return None

    # 1) ISO estándar
    try:
        return datetime.fromisoformat(texto)
    except (ValueError, TypeError):
        pass

    # 2) Formatos explícitos
    for fmt in _FORMATOS_FECHA:
        try:
            return datetime.strptime(texto, fmt)
        except (ValueError, TypeError):
            continue

    # 3) Último recurso: primeros 10 chars como YYYY-MM-DD
    if len(texto) >= 10:
        try:
            return datetime.strptime(texto[:10], "%Y-%m-%d")
        except (ValueError, TypeError):
            pass

    return None


def _extraer_campanas_activas(data: dict) -> list[str]:
    """Devuelve la lista de claves ``active=True`` del dict del sensor."""
    return [
        k for k in data
        if k not in _EXCLUIDAS_JSON
        and isinstance(data.get(k), dict)
        and (data[k].get("campaign_info") or {}).get("active") is True
    ]


def seleccionar_campanas(
    data: dict,
    total_camp: int,
    ultimas_camp: int,
    cadencia_dias: int,
    fecha_inicio: Any,
    fecha_fin: Any,
) -> list[str]:
    """Selecciona campañas siguiendo el algoritmo IncliData.

    Args:
        data: Dict del sensor tal cual llega del JSON (con claves
            ``info``/``umbrales`` que se ignoran).
        total_camp: Nº máximo total de campañas a devolver.
        ultimas_camp: Nº de campañas más recientes consecutivas.
        cadencia_dias: Salto mínimo en días para campañas históricas.
        fecha_inicio: Fecha de inicio del filtro (cualquier formato
            aceptado por :func:`_parse_fecha_tolerante`).
        fecha_fin: Fecha de fin del filtro (idem).

    Returns:
        Lista ordenada de claves (más antigua primero). Puede estar vacía
        si ninguna campaña pasa los filtros.
    """
    active_keys = _extraer_campanas_activas(data)
    if not active_keys:
        return []

    fi_dt = _parse_fecha_tolerante(fecha_inicio)
    ff_dt = _parse_fecha_tolerante(fecha_fin)

    def _parse(k: str) -> datetime:
        try:
            return datetime.fromisoformat(k)
        except ValueError:
            return datetime.min

    filtered = [
        k for k in active_keys
        if (fi_dt is None or _parse(k) >= fi_dt)
        and (ff_dt is None or _parse(k) <= ff_dt)
    ]
    if not filtered:
        return []

    sorted_newest = sorted(filtered, key=_parse, reverse=True)
    n_recientes = min(int(ultimas_camp), int(total_camp), len(sorted_newest))
    selected: list[str] = list(sorted_newest[:n_recientes])

    if len(selected) < int(total_camp) and len(sorted_newest) > n_recientes:
        last_dt = _parse(selected[-1])
        for key in sorted_newest[n_recientes:]:
            if len(selected) >= int(total_camp):
                break
            key_dt = _parse(key)
            if (last_dt - key_dt).days >= int(cadencia_dias):
                selected.append(key)
                last_dt = key_dt

    return sorted(selected, key=_parse)
