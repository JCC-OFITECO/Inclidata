"""
Orquestador del nivel calc (DEC-017): coordina ipi_store y funciones_ipi para
calcular, persistir e invalidar el derivado regenerable.

Reparto de responsabilidades:
  ipi_store   — E/S de SQLite y Parquet (lecturas y calc). Sin imports de Dash.
  funciones_ipi — cálculo en memoria (F7, F9, acumulación).
  ipi_calc    — orquestación: fingerprint, regeneración, ampliar incremental, lectura segura.

API pública:
  huella_actual(sensor_id)                  → str SHA256
  tramos_sensor(sensor_id, refs)            → list[dict] con dev_a/b sin rellenar por tramo
  base_tramo(sensor_id, r_i, refs)          → dict {"a": {nodo: mm}, "b": {nodo: mm}}
  perfil_campana(sensor_id, ts, refs, sin_contorno) → tuple(filas_segs, filas_nodos, resumen) | None
  regenerar_calc(sensor_id)                 → dict resumen
  ampliar_calc(sensor_id, ts_nuevos)        → dict resumen
  leer_calc_seguro(sensor_id, nodos, desde, hasta) → dict DataFrames
"""

import hashlib
import json
import logging
import threading
import time

import numpy as np
import pandas as pd

from utils import funciones_ipi
from utils import ipi_store

logger = logging.getLogger(__name__)

# Caché de D_pre por referencia (DEC-037). Clave por sensor: (refs_json, datos_rev).
# Una entrada por sensor; se sustituye al cambiar la clave. Con refs simuladas no se usa.
_cache_bases: dict = {}
_cache_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Fingerprint
# ---------------------------------------------------------------------------

def huella_actual(sensor_id: str) -> str:
    """
    SHA256 de los parámetros que determinan el cálculo del nivel calc.
    Cambia cuando cambia la referencia, el sentido de cálculo, el arrastre,
    la fórmula de normalización o el signo.
    Con tramos-v1 la huella incluye la lista completa de referencias.
    """
    info = ipi_store.info_sensor(sensor_id)
    refs = ipi_store.referencias(sensor_id)
    if not refs:
        return ""
    def _s(val, default):
        return str(val) if val is not None else str(default)

    _sa, _sb = funciones_ipi.signos(info)
    partes = [
        json.dumps(refs),
        _s(info.get("sentido_calculo"), "inicio-fin"),
        str(float(info.get("arrastre_max_horas") or 24.0)),
        str(bool(info.get("biaxial") or False)),
        _s(info.get("formula"), ""),
        f"{_sa}|{_sb}",
        str(float(info.get("longitud_m") or 0.0)),
        str(float(info.get("factor_calibracion") or 1.0)),
        "node-v1",      # topologia DEC-021: calc indexado por node (0..N)
        "f7-activa-v1", # F7 solo usa campanas activas como origen (Fase 5.a)
        "signo-eje-v1", # DEC-023: huella con signos resueltos por eje
        "f7-recto-v1",  # F11-S1: incr NaN tras F7 → 0.0 (recto), proc int8
        "contorno-v1",  # F11-S3: contorno persistido; vigencia controlada por calc_desactualizado
        "tramos-v1",    # DEC-035: huella incluye lista completa de referencias
        "f11-interpolado-v1",  # DEC-039: interior NaN → interpola espacial; exterior → recto
        _s(info.get("politica_relleno"), "interpolar"),
    ]
    return hashlib.sha256("|".join(partes).encode()).hexdigest()


def _persist_deltas(sensor_id: str, deltas_df, eje: str) -> None:
    """Convierte el DataFrame de deltas (ts × nodo) a filas y llama guardar_deltas_contorno."""
    if deltas_df is None or deltas_df.empty:
        return
    filas = []
    for ts in deltas_df.index:
        for nodo in deltas_df.columns:
            val = deltas_df.loc[ts, nodo]
            try:
                delta = float(val)
            except (TypeError, ValueError):
                continue
            filas.append({"ts": str(ts), "eje": eje, "nodo": int(nodo), "delta": delta})
    if filas:
        ipi_store.guardar_deltas_contorno(sensor_id, filas)


def tramos_sensor(sensor_id: str, refs: list[str] | None = None) -> list[dict]:
    """
    Construye la lista de tramos para calcular_serie (DEC-035).
    dev_a/b de cada referencia sin rellenar (huecos → recto, proc=2).
    refs: lista de referencias para simular sin tocar la BD.
    """
    if refs is None:
        refs = ipi_store.referencias(sensor_id)
    if not refs:
        return []
    tramos = []
    for ts_ref in refs:
        filas_ref = ipi_store.perfil(sensor_id, ts_ref)
        if not filas_ref:
            continue
        tramos.append({
            "ts_ref": ts_ref,
            "dev_a": {f["segment"]: f.get("dev_a") for f in filas_ref},
            "dev_b": {f["segment"]: f.get("dev_b") for f in filas_ref},
        })
    return tramos


def _calcular_todas_bases(
    sensor_id: str,
    refs: list[str],
    segmentos: list[dict],
    config: dict,
    contorno_all: dict,
) -> dict:
    """D_pre para todas las referencias en una sola pasada (DEC-037)."""
    n_nodos = len(segmentos) + 1
    zeros = {"a": {n: 0.0 for n in range(n_nodos)}, "b": {n: 0.0 for n in range(n_nodos)}}
    biaxial = config.get("biaxial", False)
    max_horas = config.get("arrastre_max_horas", 24.0)
    bases: dict = {refs[0]: zeros}
    base = zeros
    for j in range(1, len(refs)):
        r_prev, r_curr = refs[j - 1], refs[j]
        ts_cands = ipi_store.timestamps_disponibles(
            sensor_id, desde=r_prev, hasta=r_curr, solo_activas=True
        )
        ts_antes = [ts for ts in ts_cands if ts < r_curr]
        if not ts_antes:
            bases[r_curr] = base
            continue
        u_j = ts_antes[-1]
        filas_u = ipi_store.perfil(sensor_id, u_j)
        filas_ref_prev = ipi_store.perfil(sensor_id, r_prev)
        if not filas_u or not filas_ref_prev:
            bases[r_curr] = base
            continue
        huecos_u = funciones_ipi.segmentos_con_hueco(filas_u, biaxial)
        ant_u = (
            ipi_store.ultimos_valores_antes(sensor_id, u_j, huecos_u, max_horas, ts_desde=r_prev)
            if huecos_u else {}
        )
        ct_u = contorno_all.get(u_j)
        tiene_ct = ct_u and (ct_u.get("a") or ct_u.get("b"))
        _, filas_nodos_u, _ = funciones_ipi.calcular_perfil(
            filas_u, filas_ref_prev, ant_u, config,
            anteriores_ref=None,
            contorno=ct_u if tiene_ct else None,
            segmentos=segmentos if tiene_ct else None,
            es_referencia=(u_j == refs[0]),
            base=base if j > 1 else None,
        )
        base = {
            "a": {f["node"]: (f.get("desp_a") or 0.0) for f in filas_nodos_u},
            "b": {f["node"]: (f.get("desp_b") or 0.0) for f in filas_nodos_u},
        }
        bases[r_curr] = base
    return bases


def base_tramo(
    sensor_id: str,
    r_i: str,
    refs: list[str] | None = None,
) -> dict:
    """
    D_pre(r_i): base del tramo que comienza en r_i (DEC-035).
    D_pre(r0)=0. Para r_i con i>=1, encadena calcular_perfil desde r0
    calculando el perfil de u_{j-1} (último activo antes de refs[j]) en cada tramo.
    Devuelve {"a": {nodo: mm}, "b": {nodo: mm}}.
    refs: lista de referencias para simular sin tocar la BD.
    Con refs simuladas (refs no None en la llamada) no se usa la caché (DEC-037).
    """
    _refs_simuladas = refs is not None
    if refs is None:
        refs = ipi_store.referencias(sensor_id)
    segmentos = ipi_store.segmentos_sensor(sensor_id)
    n_nodos = len(segmentos) + 1
    zeros = {"a": {n: 0.0 for n in range(n_nodos)}, "b": {n: 0.0 for n in range(n_nodos)}}
    if not refs or r_i not in refs:
        return zeros
    idx = refs.index(r_i)
    if idx == 0:
        return zeros

    if not _refs_simuladas:
        drev = ipi_store.datos_rev(sensor_id)
        cache_key = (json.dumps(refs), drev)
        with _cache_lock:
            entrada = _cache_bases.get(sensor_id)
            if entrada is not None and entrada["key"] == cache_key and r_i in entrada["bases"]:
                return entrada["bases"][r_i]
        config = ipi_store.config_calculo(sensor_id)
        contorno_all = ipi_store.leer_contorno(sensor_id)
        todas = _calcular_todas_bases(sensor_id, refs, segmentos, config, contorno_all)
        with _cache_lock:
            _cache_bases[sensor_id] = {"key": cache_key, "bases": todas}
        return todas.get(r_i, zeros)

    config = ipi_store.config_calculo(sensor_id)
    biaxial = config.get("biaxial", False)
    max_horas = config.get("arrastre_max_horas", 24.0)
    contorno_all = ipi_store.leer_contorno(sensor_id)
    base = zeros
    for j in range(1, idx + 1):
        r_prev = refs[j - 1]
        r_curr = refs[j]
        ts_cands = ipi_store.timestamps_disponibles(
            sensor_id, desde=r_prev, hasta=r_curr, solo_activas=True
        )
        ts_antes = [ts for ts in ts_cands if ts < r_curr]
        if not ts_antes:
            continue
        u_j = ts_antes[-1]
        filas_u = ipi_store.perfil(sensor_id, u_j)
        filas_ref_prev = ipi_store.perfil(sensor_id, r_prev)
        if not filas_u or not filas_ref_prev:
            continue
        huecos_u = funciones_ipi.segmentos_con_hueco(filas_u, biaxial)
        ant_u = (
            ipi_store.ultimos_valores_antes(sensor_id, u_j, huecos_u, max_horas, ts_desde=r_prev)
            if huecos_u else {}
        )
        ct_u = contorno_all.get(u_j)
        tiene_ct = ct_u and (ct_u.get("a") or ct_u.get("b"))
        _, filas_nodos_u, _ = funciones_ipi.calcular_perfil(
            filas_u, filas_ref_prev, ant_u, config,
            anteriores_ref=None,
            contorno=ct_u if tiene_ct else None,
            segmentos=segmentos if tiene_ct else None,
            es_referencia=(u_j == refs[0]),
            base=base if j > 1 else None,
        )
        base = {
            "a": {f["node"]: (f.get("desp_a") or 0.0) for f in filas_nodos_u},
            "b": {f["node"]: (f.get("desp_b") or 0.0) for f in filas_nodos_u},
        }
    return base


def perfil_campana(
    sensor_id: str,
    ts: str,
    refs: list[str] | None = None,
    sin_contorno: bool = False,
) -> tuple[list[dict], list[dict], dict] | None:
    """
    Calcula el perfil de una campaña por tramos (DEC-035).
    Retorna None si ts < r0 (primera referencia activa) o sin referencias.
    F7 limitado al tramo (ts_desde=r_i). Referencia sin anteriores_ref.
    sin_contorno: True para omitir la corrección de contorno (usado por pintar_perfil).
    refs: lista de referencias para simular sin tocar la BD.
    """
    if refs is None:
        refs = ipi_store.referencias(sensor_id)
    if not refs:
        return None
    r0 = refs[0]
    if ts < r0:
        return None
    r_i = refs[0]
    for r in refs:
        if r <= ts:
            r_i = r
        else:
            break
    config = ipi_store.config_calculo(sensor_id)
    biaxial = config.get("biaxial", False)
    max_horas = config.get("arrastre_max_horas", 24.0)
    segmentos = ipi_store.segmentos_sensor(sensor_id)
    filas = ipi_store.perfil(sensor_id, ts)
    filas_ref = ipi_store.perfil(sensor_id, r_i)
    huecos_camp = funciones_ipi.segmentos_con_hueco(filas, biaxial)
    anteriores = (
        ipi_store.ultimos_valores_antes(sensor_id, ts, huecos_camp, max_horas, ts_desde=r_i)
        if huecos_camp else {}
    )
    base = base_tramo(sensor_id, r_i, refs) if r_i != r0 else None
    es_ref = (ts == r0)
    contorno_ts = None
    if not sin_contorno and not es_ref:
        ct = ipi_store.contorno_campana(sensor_id, ts)
        if ct.get("a") or ct.get("b"):
            contorno_ts = ct
    return funciones_ipi.calcular_perfil(
        filas, filas_ref, anteriores, config,
        anteriores_ref=None,
        contorno=contorno_ts,
        segmentos=segmentos,
        es_referencia=es_ref,
        base=base,
    )


def calc_desactualizado(sensor_id: str) -> bool:
    """
    True si contorno_rev o datos_rev del sensor difieren de los valores registrados en
    el sello (contorno_rev_calc / datos_rev_calc). Los contadores son atómicos y no
    dependen de la resolución del reloj del sistema (DEC-033, DEC-036).
    """
    sello = ipi_store.leer_sello(sensor_id)
    if sello is None:
        return False
    rev = ipi_store.contorno_rev(sensor_id)
    if rev != sello.get("contorno_rev_calc", 0):
        return True
    drev = ipi_store.datos_rev(sensor_id)
    return drev != sello.get("datos_rev_calc", 0)


def calc_vigente(sensor_id: str) -> bool:
    """
    True si el calc almacenado está al día: sello presente, huella coincidente
    y contadores de revisión (contorno/datos) sin cambios desde el sello.

    Sin efectos secundarios: no regenera nada. Es el chequeo que deben usar los
    callbacks antes de leer el calc (leer_calc_seguro regenera síncronamente y
    no debe correr dentro de un callback).
    """
    sello = ipi_store.leer_sello(sensor_id)
    if sello is None:
        return False
    return huella_actual(sensor_id) == sello["huella"] and not calc_desactualizado(sensor_id)


# ---------------------------------------------------------------------------
# Helper: formato largo para guardar_calc
# ---------------------------------------------------------------------------

def _desp_largo(desp: dict) -> pd.DataFrame:
    """
    Convierte el resultado de calcular_serie a formato largo
    (ts, node, desp_a, desp_b, proc_a, proc_b).
    """
    da = desp["desp_a"]
    db = desp["desp_b"]
    pa_df = desp["proc_a"]
    pb_df = desp["proc_b"]

    n_ts = len(da.index)
    n_nodes = len(da.columns)

    # ts en el índice son strings ISO 8601 (asignado al final de calcular_serie)
    ts_arr = np.repeat(da.index.values, n_nodes)
    node_arr = np.tile(da.columns.values, n_ts)

    return pd.DataFrame({
        "ts":     ts_arr,
        "node":   node_arr.astype(np.int16),
        "desp_a": da.values.ravel().astype(np.float32),
        "desp_b": db.values.ravel().astype(np.float32),
        "proc_a": pa_df.values.ravel().astype(np.int8),
        "proc_b": pb_df.values.ravel().astype(np.int8),
    })


# ---------------------------------------------------------------------------
# Regeneración completa
# ---------------------------------------------------------------------------

def regenerar_calc(sensor_id: str) -> dict:
    """
    Regenera el calc completo: invalida el sello, recalcula todo el rango de
    campañas activas usando tramos por referencia (DEC-035), persiste en Parquet
    y escribe el sello nuevo.

    Devuelve dict con 'ok', tiempos en ms y estadísticas de la serie.
    """
    ipi_store.invalidar_sello(sensor_id)

    t_ini = time.perf_counter()
    config = ipi_store.config_calculo(sensor_id)
    contorno = ipi_store.leer_contorno(sensor_id)
    segmentos = ipi_store.segmentos_sensor(sensor_id)

    tramos = tramos_sensor(sensor_id)
    if not tramos:
        logger.warning("regenerar_calc('%s'): sin referencias → no se puede regenerar", sensor_id)
        return {"ok": False, "motivo": "sin referencias fijadas"}

    refs = ipi_store.referencias(sensor_id)
    ts_todos = ipi_store.timestamps_disponibles(sensor_id, solo_activas=True)
    if not ts_todos:
        logger.warning("regenerar_calc('%s'): sin campañas activas", sensor_id)
        return {"ok": False, "motivo": "sin campañas activas"}

    desde = ts_todos[0]
    hasta = ts_todos[-1]
    max_horas = config.get("arrastre_max_horas", 24.0)

    t1 = time.perf_counter()
    dev = ipi_store.matriz_dev(sensor_id, desde, hasta, lookback_horas=max_horas)
    t2 = time.perf_counter()

    desp, resumen = funciones_ipi.calcular_serie(
        dev, ts_todos, {}, config,
        contorno=contorno if contorno else None,
        segmentos=segmentos,
        tramos=tramos,
    )
    t3 = time.perf_counter()

    df_largo = _desp_largo(desp)
    n_filas = ipi_store.guardar_calc(sensor_id, df_largo, modo="reemplazar")
    _persist_deltas(sensor_id, resumen.get("deltas_contorno_a"), "a")
    _persist_deltas(sensor_id, resumen.get("deltas_contorno_b"), "b")

    # Eliminar particiones calc de años que ya no tienen campañas activas.
    # guardar_calc(modo="reemplazar") solo sobrescribe los años presentes en df_largo;
    # si se borró la única campaña de un año, su partición calc quedaría huérfana.
    # df_largo["ts"] son strings ISO 8601 ("YYYY-..."); se extrae el año con slicing.
    if not df_largo.empty:
        anios_nuevos = {int(ts[:4]) for ts in df_largo["ts"].unique()}
        dir_c = ipi_store._dir_calc(sensor_id)
        if dir_c.exists():
            for part in sorted(dir_c.iterdir()):
                if not part.is_dir():
                    continue
                try:
                    anio_part = int(part.name.split("=")[1])
                except (IndexError, ValueError):
                    continue
                if anio_part not in anios_nuevos:
                    p = part / "datos.parquet"
                    if p.exists():
                        p.unlink()
                    try:
                        part.rmdir()
                    except OSError:
                        pass
                    logger.debug(
                        "regenerar_calc('%s'): partición calc anio=%d eliminada (huérfana)",
                        sensor_id, anio_part,
                    )

    t4 = time.perf_counter()

    huella = huella_actual(sensor_id)
    rev = ipi_store.contorno_rev(sensor_id)
    drev = ipi_store.datos_rev(sensor_id)

    if len(refs) > 1:
        _todas = _calcular_todas_bases(
            sensor_id, refs, segmentos, config, contorno if contorno else {}
        )
        with _cache_lock:
            _cache_bases[sensor_id] = {"key": (json.dumps(refs), drev), "bases": _todas}
        logger.debug(
            "regenerar_calc('%s'): caché de bases precalentada (%d refs)", sensor_id, len(refs)
        )

    ipi_store.escribir_sello(sensor_id, huella, json.dumps(refs), desde, hasta, n_filas, rev, drev)

    ms_prep  = round((t1 - t_ini) * 1000)
    ms_dev   = round((t2 - t1) * 1000)
    ms_calc  = round((t3 - t2) * 1000)
    ms_write = round((t4 - t3) * 1000)
    ms_total = round((t4 - t_ini) * 1000)

    logger.info(
        "regenerar_calc('%s'): %d filas | prep=%dms dev=%dms calc=%dms write=%dms total=%dms",
        sensor_id, n_filas, ms_prep, ms_dev, ms_calc, ms_write, ms_total,
    )
    return {
        "ok":         True,
        "incremental": False,
        "n_filas":    n_filas,
        "ts_min":     desde,
        "ts_max":     hasta,
        "ms_prep":    ms_prep,
        "ms_dev":     ms_dev,
        "ms_calc":    ms_calc,
        "ms_write":   ms_write,
        "ms_total":   ms_total,
        **resumen,
    }


# ---------------------------------------------------------------------------
# Ampliar incremental
# ---------------------------------------------------------------------------

def ampliar_calc(sensor_id: str, ts_nuevos: list[str]) -> dict:
    """
    Amplía el calc con nuevos timestamps sin recalcular el rango existente.

    Si no hay sello, la huella cambió, los nuevos ts solapan con el rango almacenado,
    no hay referencias, los ts nuevos preceden o coinciden con la última referencia,
    o algún ts nuevo es una referencia, delega en regenerar_calc (recálculo completo).
    En caso contrario, calcula solo el tramo del último tramo (DEC-035).
    """
    sello = ipi_store.leer_sello(sensor_id)
    if sello is None:
        logger.info("ampliar_calc('%s'): sin sello → regenerar", sensor_id)
        return regenerar_calc(sensor_id)

    huella = huella_actual(sensor_id)
    if huella != sello["huella"]:
        logger.info("ampliar_calc('%s'): huella vencida → regenerar", sensor_id)
        return regenerar_calc(sensor_id)

    if calc_desactualizado(sensor_id):
        rev = ipi_store.contorno_rev(sensor_id)
        drev = ipi_store.datos_rev(sensor_id)
        c_sello = sello.get("contorno_rev_calc", 0)
        d_sello = sello.get("datos_rev_calc", 0)
        partes = []
        if rev != c_sello:
            partes.append(f"contorno_rev={rev}≠sello={c_sello}")
        if drev != d_sello:
            partes.append(f"datos_rev={drev}≠sello={d_sello}")
        logger.info(
            "ampliar_calc('%s'): desactualizado (%s) → regenerar",
            sensor_id, "; ".join(partes) or "?",
        )
        return regenerar_calc(sensor_id)

    if not ts_nuevos:
        return {"ok": True, "incremental": True, "n_filas": 0}

    config = ipi_store.config_calculo(sensor_id)
    contorno = ipi_store.leer_contorno(sensor_id)
    segmentos = ipi_store.segmentos_sensor(sensor_id)

    ts_nuevos_ord = sorted(ts_nuevos)
    if ts_nuevos_ord[0] <= sello["ts_max"]:
        logger.info(
            "ampliar_calc('%s'): ts nuevos solapan sello.ts_max=%s → regenerar",
            sensor_id, sello["ts_max"],
        )
        return regenerar_calc(sensor_id)

    refs = ipi_store.referencias(sensor_id)
    if not refs:
        logger.info("ampliar_calc('%s'): sin referencias → regenerar", sensor_id)
        return regenerar_calc(sensor_id)

    last_ref = refs[-1]
    if ts_nuevos_ord[0] <= last_ref:
        logger.info("ampliar_calc('%s'): ts nuevos ≤ última ref=%s → regenerar", sensor_id, last_ref)
        return regenerar_calc(sensor_id)

    refs_set = set(refs)
    if any(ts in refs_set for ts in ts_nuevos_ord):
        logger.info("ampliar_calc('%s'): nueva referencia entre ts nuevos → regenerar", sensor_id)
        return regenerar_calc(sensor_id)

    last_tramo_filas = ipi_store.perfil(sensor_id, last_ref)
    if not last_tramo_filas:
        logger.info("ampliar_calc('%s'): perfil de última ref vacío → regenerar", sensor_id)
        return regenerar_calc(sensor_id)

    base = base_tramo(sensor_id, last_ref, refs)
    tramos = [{
        "ts_ref": last_ref,
        "dev_a": {f["segment"]: f.get("dev_a") for f in last_tramo_filas},
        "dev_b": {f["segment"]: f.get("dev_b") for f in last_tramo_filas},
        "base": base,
    }]

    desde_nuevo = ts_nuevos_ord[0]
    hasta_nuevo = ts_nuevos_ord[-1]
    max_horas = config.get("arrastre_max_horas", 24.0)

    t1 = time.perf_counter()
    dev = ipi_store.matriz_dev(sensor_id, desde_nuevo, hasta_nuevo, lookback_horas=max_horas)
    t2 = time.perf_counter()

    desp, resumen = funciones_ipi.calcular_serie(
        dev, ts_nuevos_ord, {}, config,
        contorno=contorno if contorno else None,
        segmentos=segmentos,
        tramos=tramos,
    )
    t3 = time.perf_counter()

    df_largo = _desp_largo(desp)
    n_filas = ipi_store.guardar_calc(sensor_id, df_largo, modo="ampliar")
    _persist_deltas(sensor_id, resumen.get("deltas_contorno_a"), "a")
    _persist_deltas(sensor_id, resumen.get("deltas_contorno_b"), "b")
    t4 = time.perf_counter()

    rev = ipi_store.contorno_rev(sensor_id)
    drev = ipi_store.datos_rev(sensor_id)
    ipi_store.escribir_sello(
        sensor_id, huella, json.dumps(refs),
        sello["ts_min"], hasta_nuevo,
        sello["n_filas"] + n_filas,
        rev, drev,
    )

    ms_dev   = round((t2 - t1) * 1000)
    ms_calc  = round((t3 - t2) * 1000)
    ms_write = round((t4 - t3) * 1000)

    logger.info(
        "ampliar_calc('%s') incremental: %d filas | dev=%dms calc=%dms write=%dms",
        sensor_id, n_filas, ms_dev, ms_calc, ms_write,
    )
    return {
        "ok":        True,
        "incremental": True,
        "n_filas":   n_filas,
        "ts_min":    sello["ts_min"],
        "ts_max":    hasta_nuevo,
        "ms_dev":    ms_dev,
        "ms_calc":   ms_calc,
        "ms_write":  ms_write,
        **resumen,
    }


# ---------------------------------------------------------------------------
# Lectura con regeneración automática
# ---------------------------------------------------------------------------

def leer_calc_seguro(
    sensor_id: str,
    nodes: list[int] | None,
    desde: str | None,
    hasta: str | None,
) -> dict:
    """
    Lee el calc almacenado para los nodes y rango solicitados.
    Regenera automáticamente si el calc no está vigente.

    No usar desde callbacks: la regeneración es síncrona y congela la UI. En
    callbacks, comprobar calc_vigente() y lanzar la regeneración en ipi_trabajos.

    Devuelve el mismo formato que ipi_store.leer_calc.
    """
    if not calc_vigente(sensor_id):
        logger.warning("leer_calc_seguro('%s'): calc no vigente → regenerar", sensor_id)
        regenerar_calc(sensor_id)

    return ipi_store.leer_calc(sensor_id, nodes, desde, hasta)
