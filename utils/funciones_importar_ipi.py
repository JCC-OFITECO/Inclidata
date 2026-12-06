"""Parsers de archivos de entrada de inclinometros automatizados."""

import csv
import io
import logging
from datetime import datetime

logger = logging.getLogger(__name__)

_FMT_TS_ENTRADA = "%Y-%m-%d %H:%M:%S"
_FMT_TS_SALIDA  = "%Y-%m-%dT%H:%M:%S"


# ---------------------------------------------------------------------------
# Helpers internos
# ---------------------------------------------------------------------------

def _parse_ts(ts_str: str) -> str | None:
    """Parsea un timestamp del .dat y devuelve ISO 8601 con T, o None si es invalido."""
    try:
        return datetime.strptime(ts_str.strip(), _FMT_TS_ENTRADA).strftime(_FMT_TS_SALIDA)
    except (ValueError, TypeError):
        return None


def _leer_cabecera(contenido: bytes) -> tuple[list[str], "csv.reader"]:
    """
    Decodifica los bytes, salta el preambulo (fila 1) y devuelve la lista de
    cabeceras (fila 2) junto con el lector posicionado en la primera fila de datos.
    Usa utf-8-sig para absorber un posible BOM.
    """
    texto = contenido.decode("utf-8-sig")
    reader = csv.reader(io.StringIO(texto))
    next(reader)  # preambulo — descartar
    cabeceras_raw = next(reader)
    cabeceras = [c.strip().strip('"') for c in cabeceras_raw]
    return cabeceras, reader


def _mapear_indices_sensores(
    cabeceras: list[str], columnas_orden: list[str]
) -> tuple[dict[str, int], list[str], list[str]]:
    """
    Mapea cada entrada de columnas_orden al indice de su columna en la cabecera.
    Matching insensible a mayusculas.
    Devuelve (mapa {col_esperada: indice}, encontradas, faltantes).
    """
    lower_map = {c.lower(): i for i, c in enumerate(cabeceras)}
    mapa_idx: dict[str, int] = {}
    encontradas: list[str] = []
    faltantes: list[str] = []
    for col in columnas_orden:
        idx = lower_map.get(col.lower())
        if idx is not None:
            mapa_idx[col] = idx
            encontradas.append(col)
        else:
            faltantes.append(col)
    return mapa_idx, encontradas, faltantes


def _mapear_indices_temp(
    cabeceras: list[str], columnas_orden: list[str]
) -> dict[int, int]:
    """
    Busca la columna de temperatura de cada sensor en la cabecera.
    Patron: {id}-til90-Thermometer-temperature-Cel (insensible a mayusculas).
    Devuelve {segment_idx: indice_en_cabecera}.
    """
    lower_map = {c.lower(): i for i, c in enumerate(cabeceras)}
    mapa: dict[int, int] = {}
    for segment_idx, col in enumerate(columnas_orden):
        sensor_id = col.split("-")[0]
        patron = f"{sensor_id}-til90-Thermometer-temperature-Cel".lower()
        if patron in lower_map:
            mapa[segment_idx] = lower_map[patron]
    return mapa


def _normalizar_limite(descartar_antes_de: str | None) -> str | None:
    """Normaliza descartar_antes_de a 'YYYY-MM-DDTHH:MM:SS' para comparacion lexicografica."""
    if not descartar_antes_de:
        return None
    s = descartar_antes_de.replace(" ", "T")
    return s if len(s) > 10 else s + "T00:00:00"


# ---------------------------------------------------------------------------
# API publica
# ---------------------------------------------------------------------------

def analizar_dat_worldsensing(contenido: bytes, config: dict) -> dict:
    """
    Lee el contenido de un archivo .dat (bytes) en streaming y devuelve un resumen
    de previsualizacion sin importar datos:
      {
        "num_campanas":        int,
        "rango_fechas":        [str, str],
        "sensores_encontrados":[str, ...],
        "sensores_esperados":  [str, ...],
        "sensores_faltantes":  [str, ...],
        "campanas_descartadas":int,
        "campanas_validas":    int,
        "advertencias":        [str, ...]
      }
    """
    columnas_orden = config["columnas_orden"]
    min_sensores   = config.get("min_sensores_campana", 60)
    descartar      = config.get("descartar_antes_de")

    cabeceras, reader = _leer_cabecera(contenido)
    mapa_idx, encontradas, faltantes = _mapear_indices_sensores(cabeceras, columnas_orden)
    idxs_sensores = [mapa_idx[c] for c in encontradas]
    limite = _normalizar_limite(descartar)

    advertencias: list[str] = []
    n_bad_ts     = 0
    n_desc_fecha = 0
    n_total      = 0
    n_validas    = 0
    n_dup        = 0
    ts_vistas: set[str] = set()
    ts_validos_vistas: set[str] = set()
    ts_min_valida: str | None = None
    ts_max_valida: str | None = None

    for row in reader:
        if not row or not any(c.strip() for c in row):
            continue
        ts_str = _parse_ts(row[0])
        if ts_str is None:
            n_bad_ts += 1
            continue
        if limite is not None and ts_str < limite:
            n_desc_fecha += 1
            continue

        n_total += 1
        if ts_str in ts_vistas:
            n_dup += 1
        else:
            ts_vistas.add(ts_str)

        n_validos = sum(
            1 for idx in idxs_sensores if idx < len(row) and row[idx].strip()
        )
        if n_validos >= min_sensores:
            n_validas += 1
            ts_validos_vistas.add(ts_str)
            if ts_min_valida is None or ts_str < ts_min_valida:
                ts_min_valida = ts_str
            if ts_max_valida is None or ts_str > ts_max_valida:
                ts_max_valida = ts_str

    if n_bad_ts:
        advertencias.append(f"{n_bad_ts} timestamp(s) no parseables descartados.")
    if n_desc_fecha:
        advertencias.append(
            f"{n_desc_fecha} campañas anteriores a {descartar} descartadas."
        )
    if n_dup:
        advertencias.append(
            f"{n_dup} timestamp(s) duplicado(s); se conservará la última aparición."
        )

    rango: list[str] = ["", ""]
    if ts_min_valida:
        rango = [ts_min_valida, ts_max_valida]

    logger.info(
        "analizar_dat_worldsensing: %d total, %d validas, %d descartadas",
        n_total, n_validas, n_total - n_validas,
    )

    return {
        "num_campanas":         n_total,
        "rango_fechas":         rango,
        "sensores_encontrados": encontradas,
        "sensores_esperados":   columnas_orden,
        "sensores_faltantes":   faltantes,
        "campanas_descartadas": n_total - n_validas,
        "campanas_validas":     n_validas,
        "advertencias":         advertencias,
        "ts_validos":           sorted(ts_validos_vistas),
    }


def parsear_dat_worldsensing(contenido: bytes, config: dict) -> list[dict]:
    """
    Parsea el archivo en streaming y devuelve lista de dicts con raw_a, raw_b (None), temp,
    ts (string ISO 8601) y segment (int), SIN normalizar.
    El llamador aplica funciones_ipi.normalizar_filas() antes de guardar_lecturas().

    Lanza ValueError si algun sensor de columnas_orden no existe en la cabecera.
    Politica de duplicados: conserva la ultima aparicion de cada timestamp.
    """
    columnas_orden = config["columnas_orden"]
    min_sensores   = config.get("min_sensores_campana", 60)
    descartar      = config.get("descartar_antes_de")

    cabeceras, reader = _leer_cabecera(contenido)
    mapa_idx, _encontradas, faltantes = _mapear_indices_sensores(cabeceras, columnas_orden)

    if faltantes:
        raise ValueError(
            f"Sensores faltantes en el archivo ({len(faltantes)}): {faltantes[:5]}"
            + ("..." if len(faltantes) > 5 else "")
        )

    mapa_temp     = _mapear_indices_temp(cabeceras, columnas_orden)
    idxs_sensores = [mapa_idx[c] for c in columnas_orden]
    limite        = _normalizar_limite(descartar)

    # Acumular filas validas indexadas por ts; sobrescribir en duplicado (conserva ultima)
    dedup: dict[str, list[str]] = {}

    for row in reader:
        if not row or not any(c.strip() for c in row):
            continue
        ts_str = _parse_ts(row[0])
        if ts_str is None:
            continue
        if limite is not None and ts_str < limite:
            continue

        n_validos = sum(
            1 for idx in idxs_sensores if idx < len(row) and row[idx].strip()
        )
        if n_validos < min_sensores:
            continue

        dedup[ts_str] = row

    # Construir lista de dicts ordenada por ts; dentro de cada ts, por segment
    resultado: list[dict] = []
    for ts_str in sorted(dedup):
        row = dedup[ts_str]
        for segment_idx, col_esperada in enumerate(columnas_orden):
            idx = mapa_idx[col_esperada]
            val = row[idx].strip() if idx < len(row) else ""
            try:
                raw_a = float(val) if val else None
            except (ValueError, TypeError):
                raw_a = None

            temp = None
            if segment_idx in mapa_temp:
                t_idx = mapa_temp[segment_idx]
                if t_idx < len(row):
                    t_val = row[t_idx].strip()
                    if t_val:
                        try:
                            temp = float(t_val)
                        except (ValueError, TypeError):
                            pass

            resultado.append({
                "ts":      ts_str,
                "segment": segment_idx,
                "raw_a":   raw_a,
                "raw_b":   None,
                "temp":    temp,
            })

    logger.info(
        "parsear_dat_worldsensing: %d campañas × %d segmentos = %d filas",
        len(dedup), len(columnas_orden), len(resultado),
    )
    return resultado
