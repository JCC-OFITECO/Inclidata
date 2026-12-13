"""
Calculo de normalizacion de lecturas crudas a desplazamiento en mm para IPI.

Modelo de tres niveles:
  raw  -> valor tal cual lo entrega el fabricante (grados, seno, digits...). Se almacena.
  dev  -> desviacion del segmento en mm, normalizada e independiente del fabricante.
          Se calcula en la importacion y se almacena.
  calc -> incremento respecto a la campana de referencia (flag referencia=1 en campanas), acumulado segun sentido_calculo.
          NO se almacena: se calcula al leer, porque el usuario puede cambiar la referencia.

Este modulo NO importa Dash ni accede a la base de datos.
"""

import logging
import math

import numpy as np
import pandas as pd
import plotly.graph_objects as go

logger = logging.getLogger(__name__)


def _formula_seno_grados(raw: float, signo: int, longitud_m: float, **_kwargs) -> float:
    """dev = signo * sin(radians(raw)) * longitud_m * 1000. Raw en grados."""
    return signo * math.sin(math.radians(raw)) * longitud_m * 1000.0


def _formula_seno_directo(raw: float, signo: int, longitud_m: float, **_kwargs) -> float:
    """dev = signo * raw * longitud_m * 1000. Raw ya es el seno (adimensional)."""
    return signo * raw * longitud_m * 1000.0


def _formula_digits_lineal(
    raw: float, signo: int, longitud_m: float, factor_calibracion: float, **_kwargs
) -> float:
    """dev = signo * raw * factor_calibracion * longitud_m * 1000. Raw en digits."""
    return signo * raw * factor_calibracion * longitud_m * 1000.0


def _formula_mm_directo(raw: float, signo: int, **_kwargs) -> float:
    """dev = signo * raw. El fabricante ya entrega el desplazamiento en mm."""
    return signo * raw


def _formula_mm_por_m(raw: float, signo: int, longitud_m: float, **_kwargs) -> float:
    """dev = signo * raw * longitud_m. Raw en mm/m; resultado en mm."""
    return signo * raw * longitud_m


# Registro de formulas: nombre -> funcion. Prohibido eval()/exec().
_FORMULAS: dict[str, callable] = {
    "seno_grados": _formula_seno_grados,
    "seno_directo": _formula_seno_directo,
    "digits_lineal": _formula_digits_lineal,
    "mm_directo": _formula_mm_directo,
    "mm_por_m": _formula_mm_por_m,
}

# Unidad del valor raw para cada formula (trazabilidad; no se usa en el calculo).
UNIDAD_RAW: dict[str, str] = {
    "seno_grados":  "deg",
    "seno_directo": "sin",
    "digits_lineal": "digits",
    "mm_directo":   "mm",
    "mm_por_m":     "mm/m",
}
assert set(UNIDAD_RAW) == set(_FORMULAS), "UNIDAD_RAW y _FORMULAS deben tener las mismas claves"


def signos(config: dict) -> tuple[int, int]:
    """Resuelve (signo_a, signo_b) con compatibilidad hacia 'signo'."""
    base = config.get("signo", 1)
    return config.get("signo_a", base), config.get("signo_b", base)


def normalizar_filas(filas: list[dict], config: dict) -> list[dict]:
    """
    Anade dev_a y dev_b a cada fila a partir de raw_a y raw_b.

    Parametros de config esperados:
        formula            : nombre de la formula (clave de _FORMULAS)
        signo              : +1 o -1 segun convenio del constructor (fallback si signo_a/b ausentes)
        signo_a            : signo para el eje A (opcional; si ausente, usa signo)
        signo_b            : signo para el eje B (opcional; si ausente, usa signo)
        longitud_m         : longitud del segmento en metros
        factor_calibracion : float o None (solo necesario para 'digits_lineal')
        unidad_raw         : cadena descriptiva de la unidad del raw (informativo)

    Reglas:
      - raw NULL -> dev NULL. NUNCA convertir NULL en 0.0.
      - Si la formula no existe -> ValueError con el nombre recibido.
    """
    nombre = config.get("formula", "")
    fn = _FORMULAS.get(nombre)
    if fn is None:
        raise ValueError(
            f"Formula desconocida: '{nombre}'. Disponibles: {sorted(_FORMULAS)}"
        )

    sa, sb = signos(config)
    _longitud = config["longitud_m"]
    _factor = config.get("factor_calibracion")
    kwargs_a = {"signo": sa, "longitud_m": _longitud, "factor_calibracion": _factor}
    kwargs_b = {"signo": sb, "longitud_m": _longitud, "factor_calibracion": _factor}

    resultado: list[dict] = []
    for fila in filas:
        nueva = dict(fila)

        raw_a = fila.get("raw_a")
        nueva["dev_a"] = fn(raw_a, **kwargs_a) if raw_a is not None else None

        raw_b = fila.get("raw_b")
        nueva["dev_b"] = fn(raw_b, **kwargs_b) if raw_b is not None else None

        resultado.append(nueva)

    logger.debug("normalizar_filas: %d filas procesadas con formula '%s'", len(filas), nombre)
    return resultado


def _rellenar_espacial(
    incr: "np.ndarray",
    x_mid: "np.ndarray",
    politica: str = "interpolar",
) -> "tuple[np.ndarray, np.ndarray, np.ndarray]":
    """
    Rellena NaN en incr (N segmentos) por interpolacion espacial lineal.
    Interior (validos a ambos lados en x_mid) → np.interp, proc=3.
    Exterior (sin valido a un lado) → 0.0, proc=2 (recto).
    Si politica != 'interpolar': todos los NaN → 0.0, proc=2.
    Retorna (incr_out, interp_mask, recto_mask). Las mascaras son disjuntas.
    """
    nan_mask = np.isnan(incr)
    interp_mask = np.zeros(len(incr), dtype=bool)
    recto_mask = np.zeros(len(incr), dtype=bool)
    if not nan_mask.any():
        return incr.copy(), interp_mask, recto_mask
    incr_out = incr.copy()
    if politica != "interpolar":
        incr_out[nan_mask] = 0.0
        recto_mask[:] = nan_mask
        return incr_out, interp_mask, recto_mask
    valid_mask = ~nan_mask
    if not valid_mask.any():
        incr_out[:] = 0.0
        recto_mask[:] = nan_mask
        return incr_out, interp_mask, recto_mask
    valid_x = x_mid[valid_mask]
    valid_y = incr[valid_mask]
    for i in np.where(nan_mask)[0]:
        xi = x_mid[i]
        if valid_x[0] < xi < valid_x[-1]:
            incr_out[i] = float(np.interp(xi, valid_x, valid_y))
            interp_mask[i] = True
        else:
            incr_out[i] = 0.0
            recto_mask[i] = True
    return incr_out, interp_mask, recto_mask


def _rellenar_df(
    df: "pd.DataFrame",
    x_mid: "np.ndarray",
    politica: str = "interpolar",
) -> "tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]":
    """
    Aplica _rellenar_espacial fila a fila sobre un DataFrame (T×N).
    Solo itera las filas con al menos un NaN. Retorna (df_relleno, interp_mask, recto_mask).
    """
    itp = pd.DataFrame(False, index=df.index, columns=df.columns, dtype=bool)
    rec = pd.DataFrame(False, index=df.index, columns=df.columns, dtype=bool)
    nan_rows = df.isna().any(axis=1)
    if not nan_rows.any():
        return df, itp, rec
    result = df.copy()
    for idx_i in df.index[nan_rows]:
        row = df.loc[idx_i].to_numpy(dtype=float, na_value=np.nan)
        out, itp_row, rec_row = _rellenar_espacial(row, x_mid, politica)
        result.loc[idx_i] = out
        itp.loc[idx_i] = itp_row
        rec.loc[idx_i] = rec_row
    return result, itp, rec


def calcular_incrementos(filas: list[dict], filas_ref: list[dict]) -> list[dict]:
    """
    Anade incr_dev_a e incr_dev_b = dev - dev_ref, emparejando por nodo.
    Si cualquiera de los dos operandos es None, el resultado es None. Nunca tratar None como 0.0.
    No muta las filas de entrada.
    """
    ref_por_nodo = {f["segment"]: f for f in filas_ref}
    resultado = []
    for fila in filas:
        nueva = dict(fila)
        ref = ref_por_nodo.get(fila["segment"])
        if ref is None:
            nueva["incr_dev_a"] = None
            nueva["incr_dev_b"] = None
        else:
            dev_a = fila.get("dev_a")
            dev_a_ref = ref.get("dev_a")
            nueva["incr_dev_a"] = (
                (dev_a - dev_a_ref)
                if (dev_a is not None and dev_a_ref is not None)
                else None
            )
            dev_b = fila.get("dev_b")
            dev_b_ref = ref.get("dev_b")
            nueva["incr_dev_b"] = (
                (dev_b - dev_b_ref)
                if (dev_b is not None and dev_b_ref is not None)
                else None
            )
        resultado.append(nueva)
    return resultado


def rellenar_huecos(
    filas: list[dict],
    anteriores: dict[int, dict],
    biaxial: bool,
) -> tuple[list[dict], list[dict]]:
    """
    Para cada fila con dev_a is None, si hay entrada en anteriores para ese nodo, copia su dev_a
    y marca la fila con arrastrado_a=True y arrastre_origen_a=<ts de origen>.
    Para el eje B, solo si biaxial=True: en uniaxial dev_b es NULL por diseno y no es un hueco.
    Toda fila lleva arrastrado_a y arrastrado_b como booleanos explicitos (False si medido).
    Devuelve (filas_resultado, lista_de_arrastres_aplicados).
    """
    resultado = []
    arrastres = []
    for fila in filas:
        nueva = dict(fila)
        nueva["arrastrado_a"] = False
        nueva["arrastrado_b"] = False

        if nueva.get("dev_a") is None and fila["segment"] in anteriores:
            ant = anteriores[fila["segment"]]
            nueva["dev_a"] = ant["dev_a"]
            nueva["arrastrado_a"] = True
            nueva["arrastre_origen_a"] = ant["ts"]
            arrastres.append({"segment": fila["segment"], "eje": "A", "ts_origen": ant["ts"]})

        if biaxial and nueva.get("dev_b") is None and fila["segment"] in anteriores:
            ant = anteriores[fila["segment"]]
            dev_b_ant = ant.get("dev_b")
            if dev_b_ant is not None:
                nueva["dev_b"] = dev_b_ant
                nueva["arrastrado_b"] = True
                nueva["arrastre_origen_b"] = ant["ts"]
                arrastres.append({"segment": fila["segment"], "eje": "B", "ts_origen": ant["ts"]})

        resultado.append(nueva)
    return resultado, arrastres


def acumular_desplazamientos(filas: list[dict], sentido: str, biaxial: bool = True) -> list[dict]:
    """
    Acumula los incrementos de los N segmentos y devuelve N+1 nodos con desplazamiento.

    Topologia (DEC-021): segment k (0..N-1) va del node k al node k+1.
    Regla F9: el node empotrado vale 0.0 siempre, incluso si su incr_dev es None.

    inicio-fin (ancla en node 0):
        desp[0] = 0.0
        desp[k] = desp[k-1] + incr[k-1],  k = 1..N

    fin-inicio (ancla en node N):
        desp[N] = 0.0
        desp[k] = desp[k+1] + incr[k],    k = N-1..0

    NaN: si incr[k] es None, ese node y todos los mas lejanos del ancla quedan None.
    proc del nodo = max de los proc de los segmentos del camino al ancla.
    proc: 0 = medido, 1 = arrastrado (F7), 2 = recto (F11: incr fijado a 0).
    El nodo ancla siempre tiene proc = 0.

    Devuelve lista de N+1 dicts {node, desp_a, desp_b, proc_a, proc_b}.
    """
    if sentido not in ("inicio-fin", "fin-inicio"):
        raise ValueError(
            f"sentido desconocido: '{sentido}'. Valores validos: 'inicio-fin', 'fin-inicio'."
        )

    filas_ord = sorted(filas, key=lambda f: f["segment"])
    n = len(filas_ord)

    def _proc_seg_a(seg: dict) -> int:
        if seg.get("interpolado_a"):
            return 3
        if seg.get("recto_a"):
            return 2
        if seg.get("arrastrado_a"):
            return 1
        return 0

    def _proc_seg_b(seg: dict) -> int:
        if seg.get("interpolado_b"):
            return 3
        if seg.get("recto_b"):
            return 2
        if seg.get("arrastrado_b"):
            return 1
        return 0

    if sentido == "inicio-fin":
        nodos: list[dict] = []
        nodos.append({
            "node": 0, "desp_a": 0.0, "desp_b": 0.0 if biaxial else None,
            "proc_a": 0, "proc_b": 0,
        })
        acum_a = 0.0
        acum_b = 0.0
        roto_a = False
        roto_b = not biaxial
        max_proc_a = 0
        max_proc_b = 0
        for i in range(n):
            seg = filas_ord[i]
            incr_a = seg.get("incr_dev_a")
            if incr_a is None or roto_a:
                roto_a = True
            else:
                acum_a += incr_a
                max_proc_a = max(max_proc_a, _proc_seg_a(seg))
            incr_b = seg.get("incr_dev_b")
            if incr_b is None or roto_b:
                roto_b = True
            else:
                acum_b += incr_b
                max_proc_b = max(max_proc_b, _proc_seg_b(seg))
            nodos.append({
                "node": i + 1,
                "desp_a": None if roto_a else acum_a,
                "desp_b": None if roto_b else acum_b,
                "proc_a": 0 if roto_a else max_proc_a,
                "proc_b": 0 if roto_b else max_proc_b,
            })
        return nodos

    else:  # fin-inicio: node N empotrado
        nodos_fi: list[dict | None] = [None] * (n + 1)
        nodos_fi[n] = {
            "node": n, "desp_a": 0.0, "desp_b": 0.0 if biaxial else None,
            "proc_a": 0, "proc_b": 0,
        }
        acum_a = 0.0
        acum_b = 0.0
        roto_a = False
        roto_b = not biaxial
        max_proc_a = 0
        max_proc_b = 0
        for i in range(n - 1, -1, -1):
            seg = filas_ord[i]
            incr_a = seg.get("incr_dev_a")
            if incr_a is None or roto_a:
                roto_a = True
            else:
                acum_a += incr_a
                max_proc_a = max(max_proc_a, _proc_seg_a(seg))
            incr_b = seg.get("incr_dev_b")
            if incr_b is None or roto_b:
                roto_b = True
            else:
                acum_b += incr_b
                max_proc_b = max(max_proc_b, _proc_seg_b(seg))
            nodos_fi[i] = {
                "node": i,
                "desp_a": None if roto_a else acum_a,
                "desp_b": None if roto_b else acum_b,
                "proc_a": 0 if roto_a else max_proc_a,
                "proc_b": 0 if roto_b else max_proc_b,
            }
        return nodos_fi  # type: ignore[return-value]


def etiqueta_nodo(node: int, sentido: str, segmentos_meta: list[dict]) -> str:
    """
    Devuelve la etiqueta legible de un nodo para UI y leyendas de figura.

    Formato: '<nombre> · <distancia> m'  si el segmento tiene nombre.
             '<distancia> m'             si no hay nombre.
             'Anclaje · <distancia> m'   para el nodo empotrado.

    inicio-fin: ancla en nodo 0; nodo k (k>=1) representa el extremo del segmento k-1.
    fin-inicio: ancla en nodo N; nodo k (k<N) representa el extremo del segmento k.
    distancia: profundidad del nodo calculada desde depth y longitud de segmentos_meta.
    """
    n = len(segmentos_meta)
    segs_sorted = sorted(segmentos_meta, key=lambda s: s["segment"])

    depth_por_node: dict[int, float] = {s["segment"]: s["depth"] for s in segs_sorted}
    if segs_sorted:
        ult = segs_sorted[-1]
        depth_por_node[n] = ult["depth"] + (ult.get("longitud") or 0.0)
    distancia = depth_por_node.get(node, 0.0) or 0.0
    dist_str = f"{distancia:.4g} m"

    if (sentido == "inicio-fin" and node == 0) or (sentido == "fin-inicio" and node == n):
        return f"Anclaje · {dist_str}"

    seg_idx = (node - 1) if sentido == "inicio-fin" else node
    nombre = None
    for s in segs_sorted:
        if s["segment"] == seg_idx:
            nombre = s.get("nombre")
            break

    if nombre:
        return f"{nombre} · {dist_str}"
    return dist_str


def posiciones_nodo(segmentos: list[dict]) -> np.ndarray:
    """
    Posición acumulada de cada nodo desde el nodo físico 0 (metros).
    x[0] = 0.0; x[k] = x[k-1] + longitud_{k-1}.
    Independiente del sentido y de la convención de depth.
    Devuelve array (N+1,) para N segmentos.
    """
    segs = sorted(segmentos, key=lambda s: s["segment"])
    x = np.zeros(len(segs) + 1, dtype=np.float64)
    for k, s in enumerate(segs):
        x[k + 1] = x[k] + (s.get("longitud") or 0.0)
    return x


def validar_contorno(puntos: list[tuple[int, float]], n_nodos: int) -> None:
    """
    Valida la lista de puntos de control (nodo, valor_mm).
    Lanza ValueError si la lista está vacía, algún nodo no es entero en [0, n_nodos],
    hay nodos duplicados, o algún valor no es finito.
    """
    if not puntos:
        raise ValueError("contorno: la lista de puntos de control está vacía")
    nodos: list[int] = []
    for i, (nodo, valor) in enumerate(puntos):
        if not isinstance(nodo, (int, np.integer)) or not (0 <= int(nodo) <= n_nodos):
            raise ValueError(
                f"contorno: nodo {nodo!r} en posición {i} no es un entero en [0, {n_nodos}]"
            )
        if not math.isfinite(float(valor)):
            raise ValueError(
                f"contorno: valor {valor!r} en posición {i} (nodo {nodo}) no es finito"
            )
        nodos.append(int(nodo))
    if len(nodos) != len(set(nodos)):
        dup = [n for n in set(nodos) if nodos.count(n) > 1]
        raise ValueError(f"contorno: nodos duplicados: {dup}")


def aplicar_contorno(
    desp: np.ndarray,
    x: np.ndarray,
    puntos: list[tuple[int, float]],
) -> tuple[np.ndarray, dict[int, float]]:
    """
    Aplica la corrección de condiciones de contorno por interpolación lineal del error.

    Para cada punto j: δ_j = desp[p_j] − v_j.
    corr = np.interp(x, x[p_sorted], δ)  (clamp fuera del rango extremo).
    desp_corr = desp − corr.

    desp: array (N+1,) float64.
    x:    array (N+1,) de posiciones acumuladas en metros.
    puntos: [(nodo, valor_mm), ...] — al menos 1.

    Devuelve (desp_corr, {nodo: delta}).
    """
    puntos_s = sorted(puntos, key=lambda t: int(t[0]))
    p = np.array([int(t[0]) for t in puntos_s], dtype=int)
    v = np.array([float(t[1]) for t in puntos_s], dtype=np.float64)
    delta = desp[p] - v
    corr = np.interp(x, x[p], delta)
    return desp - corr, {int(p[j]): float(delta[j]) for j in range(len(p))}


def _aplicar_contorno_matrix(
    desp_df: pd.DataFrame,
    x: np.ndarray,
    contorno_por_ts: dict,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Versión vectorizada de aplicar_contorno para múltiples campañas.

    desp_df: DataFrame (ts × N+1) con columnas node 0..N.
    x: array (N+1,) de posiciones acumuladas en metros.
    contorno_por_ts: {ts: [(nodo, valor_mm), ...]}; solo las campañas a corregir.

    Agrupa por tupla de nodos de control; para cada grupo construye W (m × N+1)
    con np.interp sobre la base unitaria (una vez) y aplica corr = D @ W.
    D[ts, j] = desp[ts, p_j] − v_j.

    Devuelve (desp_corr_df, deltas_df).
    deltas_df: índice = ts corregidos, columnas = int nodos de control, valores = delta en mm.
    """
    if not contorno_por_ts:
        return desp_df.copy(), pd.DataFrame(dtype=float)

    desp_corr = desp_df.copy().astype(np.float64)
    N1 = len(x)

    # Agrupar ts por la tupla de nodos de control (ordenada)
    grupos: dict[tuple[int, ...], list[tuple]] = {}
    for ts, puntos in contorno_por_ts.items():
        if ts not in desp_df.index:
            continue
        puntos_s = sorted(puntos, key=lambda t: int(t[0]))
        clave = tuple(int(t[0]) for t in puntos_s)
        grupos.setdefault(clave, []).append((ts, puntos_s))

    all_deltas_rows: list[dict] = []

    for nodos_ctrl, grupo in grupos.items():
        m = len(nodos_ctrl)
        x_ctrl = x[list(nodos_ctrl)]

        # W: m × N+1 — base unitaria interpolada (construida una sola vez por grupo)
        e = np.eye(m, dtype=np.float64)
        W = np.zeros((m, N1), dtype=np.float64)
        for j in range(m):
            W[j, :] = np.interp(x, x_ctrl, e[j])

        ts_list = [g[0] for g in grupo]
        vals_matrix = np.array(
            [[float(t[1]) for t in g[1]] for g in grupo], dtype=np.float64,
        )

        desp_sub = desp_df.loc[ts_list, list(nodos_ctrl)].values.astype(np.float64)
        D = desp_sub - vals_matrix  # (n_ts, m)
        corr = D @ W                # (n_ts, N+1)
        desp_corr.loc[ts_list] = desp_df.loc[ts_list].values.astype(np.float64) - corr

        for i, ts in enumerate(ts_list):
            row: dict = {"ts": ts}
            for j, nodo in enumerate(nodos_ctrl):
                row[nodo] = D[i, j]
            all_deltas_rows.append(row)

    if all_deltas_rows:
        deltas_df = pd.DataFrame(all_deltas_rows).set_index("ts")
        nodo_cols = sorted(c for c in deltas_df.columns if isinstance(c, int))
        deltas_df = deltas_df[nodo_cols]
    else:
        deltas_df = pd.DataFrame(dtype=float)

    return desp_corr, deltas_df


def calcular_perfil(
    filas: list[dict],
    filas_ref: list[dict],
    anteriores: dict[int, dict],
    config: dict,
    anteriores_ref: dict[int, dict] | None = None,
    contorno: dict | None = None,
    segmentos: list[dict] | None = None,
    es_referencia: bool = False,
    base: dict | None = None,
) -> tuple[list[dict], dict]:
    """
    Punto de entrada unico del nivel calc. Orquesta en orden:
      1. rellenar_huecos en la referencia (si anteriores_ref no es None)
      2. rellenar_huecos en la campana actual
      3. calcular_incrementos
      4. acumular_desplazamientos (con regla F9: nodo empotrado = 0.0)
      5. suma de la base heredada por tramo (DEC-035), si base no es None
      6. correccion por condiciones de contorno (F11-S2), si contorno no es None

    El parametro anteriores_ref permite rellenar huecos en la referencia antes de restar.
    Motivo: un hueco en la referencia envenena TODAS las campanas de forma permanente porque
    la referencia es fija. Con el 50% de campanas de LINEA3 con huecos en nodos 11 y 22,
    la mitad de las referencias posibles romperia la cadena de forma permanente en esas
    posiciones. El arrastre temporal sobre la referencia mitiga esto.

    base: {"a": {nodo: mm}, "b": {nodo: mm}} — D_pre de la referencia del tramo (DEC-035).
    None (por defecto) equivale a base cero: comportamiento anterior. Se suma nodo a nodo
    al desplazamiento acumulado, antes del contorno. En sensor uniaxial el eje b no se toca
    (NULL sigue siendo NULL). La base no altera proc_a/b.

    es_referencia: True significa primera referencia r0 → contorno ignorado con aviso.
    Para r_i (i≥1), quien llama pasa es_referencia=False con filas==filas_ref y su base,
    y el contorno se aplica normalmente.

    config es lo que devuelve ipi_store.config_calculo().
    Devuelve (filas_segs, filas_nodos, resumen).
    filas_segs: lista de N dicts de segmento con dev, incr_dev y arrastrado (sin desp).
    filas_nodos: lista de N+1 dicts de node con {node, desp_a, desp_b, proc_a, proc_b}.
    Los avisos del resumen estan listos para la UI.
    """
    biaxial: bool = config.get("biaxial", False)
    sentido: str = config.get("sentido_calculo", "inicio-fin")

    # Rellenar huecos en la referencia si se provee el historico previo a ts_ref
    filas_ref_usadas = filas_ref
    huecos_ref = 0
    arrastrados_ref = 0
    sin_historico_ref: list[int] = []
    if anteriores_ref is not None:
        filas_ref_rellenas, arrastres_ref = rellenar_huecos(filas_ref, anteriores_ref, biaxial)
        filas_ref_usadas = filas_ref_rellenas
        huecos_ref = sum(1 for f in filas_ref if f.get("dev_a") is None)
        arrastrados_ref = sum(1 for a in arrastres_ref if a["eje"] == "A")
        sin_historico_ref = [f["segment"] for f in filas_ref_rellenas if f.get("dev_a") is None]
        if huecos_ref > 0:
            logger.debug(
                "calcular_perfil: referencia con %d huecos, %d arrastrados, %d sin historico",
                huecos_ref, arrastrados_ref, len(sin_historico_ref),
            )

    filas_rellenas, arrastres = rellenar_huecos(filas, anteriores, biaxial)
    filas_incr = calcular_incrementos(filas_rellenas, filas_ref_usadas)

    # Relleno espacial (DEC-039): interiores → interpola; extremos → recto (0.0).
    politica = config.get("politica_relleno", "interpolar")
    rectos_a = 0
    interpolados_a = 0
    rectos_b = 0
    interpolados_b = 0
    filas_incr_ord_esp = sorted(filas_incr, key=lambda f: f["segment"])
    if segmentos is not None and len(segmentos) == len(filas_incr_ord_esp):
        _xn_esp = posiciones_nodo(segmentos)
        _xm_esp = (_xn_esp[:-1] + _xn_esp[1:]) / 2
    else:
        _xm_esp = None
    _arr_a = np.array(
        [f["incr_dev_a"] if f["incr_dev_a"] is not None else np.nan
         for f in filas_incr_ord_esp],
        dtype=np.float64,
    )
    if _xm_esp is not None:
        _out_a, _itp_a, _rec_a = _rellenar_espacial(_arr_a, _xm_esp, politica)
    else:
        _itp_a = np.zeros(len(_arr_a), dtype=bool)
        _rec_a = np.isnan(_arr_a)
        _out_a = np.where(_rec_a, 0.0, _arr_a)
    for k, fila in enumerate(filas_incr_ord_esp):
        fila["incr_dev_a"] = float(_out_a[k])
        fila["interpolado_a"] = bool(_itp_a[k])
        fila["recto_a"] = bool(_rec_a[k])
    rectos_a = int(_rec_a.sum())
    interpolados_a = int(_itp_a.sum())
    if biaxial:
        _arr_b = np.array(
            [f["incr_dev_b"] if f["incr_dev_b"] is not None else np.nan
             for f in filas_incr_ord_esp],
            dtype=np.float64,
        )
        if _xm_esp is not None:
            _out_b, _itp_b, _rec_b = _rellenar_espacial(_arr_b, _xm_esp, politica)
        else:
            _itp_b = np.zeros(len(_arr_b), dtype=bool)
            _rec_b = np.isnan(_arr_b)
            _out_b = np.where(_rec_b, 0.0, _arr_b)
        for k, fila in enumerate(filas_incr_ord_esp):
            fila["incr_dev_b"] = float(_out_b[k])
            fila["interpolado_b"] = bool(_itp_b[k])
            fila["recto_b"] = bool(_rec_b[k])
        rectos_b = int(_rec_b.sum())
        interpolados_b = int(_itp_b.sum())
    else:
        for fila in filas_incr_ord_esp:
            fila["recto_b"] = False
            fila["interpolado_b"] = False

    filas_nodos = acumular_desplazamientos(filas_incr, sentido, biaxial=biaxial)

    # Suma la base heredada por tramo (DEC-035). None en base o en desp: sin cambio.
    if base is not None:
        base_a = base.get("a") or {}
        base_b = base.get("b") or {}
        for f in filas_nodos:
            node = f["node"]
            v_a = base_a.get(node)
            if v_a is not None and f.get("desp_a") is not None:
                f["desp_a"] = f["desp_a"] + v_a
            if biaxial:
                v_b = base_b.get(node)
                if v_b is not None and f.get("desp_b") is not None:
                    f["desp_b"] = f["desp_b"] + v_b

    # Corrección por condiciones de contorno (F11-S2) ─────────────────────
    contorno_deltas: dict[str, dict[int, float]] = {}
    contorno_avisos: list[str] = []
    if contorno is not None:
        if es_referencia:
            contorno_avisos.append("[CONTORNO] Ignorado en la campaña de referencia.")
            logger.warning("calcular_perfil: contorno ignorado en campaña de referencia")
        else:
            if segmentos is None:
                raise ValueError(
                    "calcular_perfil: se requiere 'segmentos' cuando se usa 'contorno'"
                )
            x_pos = posiciones_nodo(segmentos)
            n_nodos = len(filas_nodos) - 1
            filas_nodos_ord = sorted(filas_nodos, key=lambda f: f["node"])
            filas_incr_ord = sorted(filas_incr, key=lambda f: f["segment"])
            delta_sign = 1.0 if sentido == "inicio-fin" else -1.0

            def _corr_eje(campo_desp: str, campo_incr: str, eje_key: str) -> None:
                puntos = contorno.get(eje_key)
                if not puntos:
                    return
                validar_contorno(puntos, n_nodos)
                desp_arr = np.array(
                    [f[campo_desp] if f[campo_desp] is not None else np.nan
                     for f in filas_nodos_ord],
                    dtype=np.float64,
                )
                p_nodes = sorted(int(t[0]) for t in puntos)
                if any(np.isnan(desp_arr[p]) for p in p_nodes):
                    contorno_avisos.append(
                        f"[CONTORNO] Eje {eje_key.upper()}: nodo de control con "
                        f"desplazamiento NaN; corrección omitida."
                    )
                    return
                desp_corr_arr, deltas = aplicar_contorno(desp_arr, x_pos, puntos)
                contorno_deltas[eje_key] = deltas
                corr_arr = desp_arr - desp_corr_arr
                for f in filas_nodos:
                    v = desp_corr_arr[f["node"]]
                    f[campo_desp] = None if np.isnan(v) else float(v)
                for k, fila in enumerate(filas_incr_ord):
                    v_incr = fila.get(campo_incr)
                    if v_incr is not None:
                        fila[campo_incr] = float(v_incr) - delta_sign * float(
                            corr_arr[k + 1] - corr_arr[k]
                        )

            _corr_eje("desp_a", "incr_dev_a", "a")
            if biaxial:
                _corr_eje("desp_b", "incr_dev_b", "b")
            elif contorno.get("b"):
                contorno_avisos.append("[CONTORNO] Eje B ignorado en sensor uniaxial.")

    huecos_a = sum(1 for f in filas if f.get("dev_a") is None)
    huecos_b = sum(1 for f in filas if f.get("dev_b") is None) if biaxial else 0
    arrastrados_a = sum(1 for a in arrastres if a["eje"] == "A")
    arrastrados_b = sum(1 for a in arrastres if a["eje"] == "B")
    sin_historico = [f["segment"] for f in filas_rellenas if f.get("dev_a") is None]

    avisos: list[str] = []
    if huecos_ref > 0:
        avisos.append(f"[REFERENCIA] {huecos_ref} segmento(s) sin medida.")
    if arrastrados_ref > 0:
        avisos.append(f"[REFERENCIA] {arrastrados_ref} segmento(s) con valor arrastrado.")
    if sin_historico_ref:
        avisos.append(f"[REFERENCIA] Segmento(s) {sin_historico_ref} sin historico: cadena interrumpida en la referencia.")
    partes_a = []
    if arrastrados_a > 0:
        partes_a.append(f"{arrastrados_a} arrastrado(s)")
    if interpolados_a > 0:
        partes_a.append(f"{interpolados_a} interpolado(s)")
    if rectos_a > 0:
        partes_a.append(f"{rectos_a} en recto")
    if partes_a:
        avisos.append(f"Eje A: {', '.join(partes_a)}.")
    if biaxial:
        partes_b = []
        if arrastrados_b > 0:
            partes_b.append(f"{arrastrados_b} arrastrado(s)")
        if interpolados_b > 0:
            partes_b.append(f"{interpolados_b} interpolado(s)")
        if rectos_b > 0:
            partes_b.append(f"{rectos_b} en recto")
        if partes_b:
            avisos.append(f"Eje B: {', '.join(partes_b)}.")
    avisos.extend(contorno_avisos)

    resumen = {
        "nodos_total": len(filas),
        "huecos_a": huecos_a,
        "huecos_b": huecos_b,
        "arrastrados_a": arrastrados_a,
        "arrastrados_b": arrastrados_b,
        "interpolados_a": interpolados_a,
        "interpolados_b": interpolados_b,
        "rectos_a": rectos_a,
        "rectos_b": rectos_b,
        "sin_historico": sin_historico,
        "huecos_ref": huecos_ref,
        "arrastrados_ref": arrastrados_ref,
        "sin_historico_ref": sin_historico_ref,
        "avisos": avisos,
        "contorno_deltas": contorno_deltas,
    }

    logger.debug(
        "calcular_perfil: segs=%d huecos_a=%d arrastrados_a=%d rectos_a=%d sin_historico=%d",
        len(filas), huecos_a, arrastrados_a, rectos_a, len(sin_historico),
    )
    return filas_incr, filas_nodos, resumen


def segmentos_con_hueco(filas: list[dict], biaxial: bool) -> list[int]:
    """
    Segmentos con dev_a None, mas los de dev_b None si biaxial=True.
    Ordenados y sin duplicados.
    En uniaxiales, dev_b es NULL por diseno, no un hueco: no se incluye.
    """
    segmentos: set[int] = set()
    for f in filas:
        if f.get("dev_a") is None:
            segmentos.add(f["segment"])
        if biaxial and f.get("dev_b") is None:
            segmentos.add(f["segment"])
    return sorted(segmentos)


def construir_figura_perfil(
    filas: list[dict],
    nodos_meta: list[dict],
    campo: str,
    config: dict,
    titulo: str,
    eje: str = "A",
    uirevision: str = "perfil",
    filas_sin_corregir: list[dict] | None = None,
) -> go.Figure:
    """
    Construye una figura Plotly de perfil de desplazamiento o incremental.

    campo:      'desp' (desplazamiento acumulado, filas de nodos) o 'incr_dev' (por segmento).
    eje:        'A' o 'B' — solo se dibuja el eje indicado.
    uirevision: identificador de estado de vista para Plotly; cambiar sensor -> nuevo valor.

    Desplazamiento: posicion en la depth del node.
    Incremental:    posicion en el centro del segmento (depth + longitud/2).

    disposicion == 'vertical':  valor en X, posicion (depth) en Y invertida.
    disposicion == 'horizontal': posicion en X, valor en Y.

    Los valores None/NaN se pasan a Plotly como huecos visibles en la linea.
    No importa Dash ni accede a la base de datos.
    """
    campo_eje = campo + ("_a" if eje == "A" else "_b")
    proc_key = "proc_a" if eje == "A" else "proc_b"
    arr_key = "arrastrado_a" if eje == "A" else "arrastrado_b"
    rect_key = "recto_a" if eje == "A" else "recto_b"
    interp_key = "interpolado_a" if eje == "A" else "interpolado_b"
    # Hex directos: CSS vars no se resuelven en Scattergl/WebGL.
    # #4A6FA5 = --id-primary (igual en light y dark). #fd7e14 = Mantine orange-6.
    color_eje = "#4A6FA5" if eje == "A" else "#fd7e14"
    nombre_eje = f"Eje {eje}"
    disposicion = config.get("disposicion", "vertical")

    if campo == "desp":
        # filas son nodos: {node, desp_a, desp_b, proc_a, proc_b}
        sentido = config.get("sentido_calculo", "inicio-fin")
        filas_ord = sorted(filas, key=lambda f: f["node"])
        n_segs = len(nodos_meta)
        depth_por_node: dict[int, float] = {n["segment"]: n["depth"] for n in nodos_meta}
        if nodos_meta:
            ult = max(nodos_meta, key=lambda n: n["segment"])
            depth_por_node[n_segs] = ult["depth"] + (ult.get("longitud") or 0.0)
        raw_pos = [depth_por_node.get(f["node"]) for f in filas_ord]
        labels = [f["node"] for f in filas_ord]

        def _hover(label, pos, val):
            etiq = etiqueta_nodo(label, sentido, nodos_meta)
            val_str = f"{val:.3f} mm" if val is not None else "—"
            pos_str = f"{pos:.2f} m" if pos is not None else "—"
            return f"{etiq}<br>Prof. {pos_str}<br>{val_str}"
    else:
        # filas son segmentos: {segment, incr_dev_a, incr_dev_b, arrastrado_a, recto_a, ...}
        filas_ord = sorted(filas, key=lambda f: f["segment"])
        depth_por_segment = {n["segment"]: n["depth"] for n in nodos_meta}
        longitud_por_segment = {n["segment"]: (n.get("longitud") or 0.0) for n in nodos_meta}
        raw_pos = [
            depth_por_segment.get(f["segment"], 0.0)
            + longitud_por_segment.get(f["segment"], 0.0) / 2.0
            for f in filas_ord
        ]
        labels = [f["segment"] for f in filas_ord]

        def _hover(label, pos, val):
            val_str = f"{val:.3f} mm" if val is not None else "—"
            return f"Segmento {label} · Centro {pos:.2f} m · {val_str}"

    raw_vals = [f.get(campo_eje) for f in filas_ord]
    proc_list = [int(f.get(proc_key) or 0) for f in filas_ord]
    hover_txt = [_hover(lbl, p, v) for lbl, p, v in zip(labels, raw_pos, raw_vals)]

    posiciones = np.array([v if v is not None else np.nan for v in raw_pos], dtype=float)
    valores = np.array([v if v is not None else np.nan for v in raw_vals], dtype=float)
    proc_arr = np.array(proc_list, dtype=np.int8)

    fig = go.Figure()

    def _xy(pos, val):
        if disposicion == "horizontal":
            return pos, val
        return val, pos

    # Traza principal (medidos y arrastrados juntos como línea continua)
    x_m, y_m = _xy(posiciones, valores)
    fig.add_trace(go.Scattergl(
        x=x_m,
        y=y_m,
        mode="lines+markers",
        name=nombre_eje,
        line=dict(color=color_eje, width=2),
        marker=dict(size=5, color=color_eje),
        hovertemplate="%{customdata}<extra></extra>",
        customdata=hover_txt,
    ))

    # Índices y nombres de trazas de procedencia (origen distinto por campo)
    if campo == "incr_dev":
        # Segmentos: procedencia directa desde booleanos arrastrado_*/recto_*/interpolado_*
        idx_arr = np.where([bool(f.get(arr_key)) for f in filas_ord])[0]
        idx_rect = np.where([bool(f.get(rect_key)) for f in filas_ord])[0]
        idx_interp = np.where([bool(f.get(interp_key)) for f in filas_ord])[0]
        name_arr = f"Eje {eje} arrastrado ({len(idx_arr)} segm.)"
        name_rect = f"Eje {eje} recto ({len(idx_rect)} segm.)"
        name_interp = f"Eje {eje} interpolado ({len(idx_interp)} segm.)"
    else:
        # Nodos (desp): proc es el cummax de segmentos contribuyentes (DEC-029/DEC-039)
        idx_arr = np.where(proc_arr >= 1)[0]
        idx_rect = np.where(proc_arr == 2)[0]
        idx_interp = np.where(proc_arr == 3)[0]
        name_arr = f"Eje {eje} afectado por relleno ({len(idx_arr)} nodos)"
        name_rect = f"Eje {eje} afectado por tramo recto ({len(idx_rect)} nodos)"
        name_interp = f"Eje {eje} afectado por interpolación ({len(idx_interp)} nodos)"
    n_trazas = 1
    if len(idx_arr) > 0:
        x_arr, y_arr = _xy(posiciones[idx_arr], valores[idx_arr])
        hover_arr = [hover_txt[i] for i in idx_arr]
        fig.add_trace(go.Scattergl(
            x=x_arr,
            y=y_arr,
            mode="markers",
            name=name_arr,
            marker=dict(symbol="diamond-open", size=9, color=color_eje),
            hovertemplate="%{customdata}<extra></extra>",
            customdata=hover_arr,
        ))
        n_trazas = 2
    if len(idx_rect) > 0:
        x_rect, y_rect = _xy(posiciones[idx_rect], valores[idx_rect])
        hover_rect = [hover_txt[i] for i in idx_rect]
        fig.add_trace(go.Scattergl(
            x=x_rect,
            y=y_rect,
            mode="markers",
            name=name_rect,
            marker=dict(symbol="x-thin-open", size=9, color=color_eje),
            hovertemplate="%{customdata}<extra></extra>",
            customdata=hover_rect,
        ))
        n_trazas = 3
    if len(idx_interp) > 0:
        x_interp, y_interp = _xy(posiciones[idx_interp], valores[idx_interp])
        hover_interp = [hover_txt[i] for i in idx_interp]
        fig.add_trace(go.Scattergl(
            x=x_interp,
            y=y_interp,
            mode="markers",
            name=name_interp,
            marker=dict(symbol="triangle-up-open", size=9, color=color_eje),
            hovertemplate="%{customdata}<extra></extra>",
            customdata=hover_interp,
        ))
        n_trazas = 4

    # Traza sin corregir (misma profundidad, valores sin corrección de contorno)
    if filas_sin_corregir is not None:
        if campo == "desp":
            sc_ord = sorted(filas_sin_corregir, key=lambda f: f["node"])
        else:
            sc_ord = sorted(filas_sin_corregir, key=lambda f: f["segment"])
        sc_vals_raw = [f.get(campo_eje) for f in sc_ord]
        sc_arr = np.array([v if v is not None else np.nan for v in sc_vals_raw], dtype=float)
        x_sc, y_sc = _xy(posiciones, sc_arr)
        fig.add_trace(go.Scattergl(
            x=x_sc, y=y_sc,
            mode="lines",
            name="Sin corregir",
            line=dict(dash="dash", color="#888888", width=1),
            hoverinfo="skip",
        ))
        n_trazas += 1

    # Linea de cero
    if disposicion == "horizontal":
        fig.add_vline(x=0, line_dash="dash", line_color="gray", opacity=0.5)
    else:
        fig.add_hline(y=0, line_dash="dash", line_color="gray", opacity=0.5)

    layout_kwargs: dict = dict(
        title=dict(text=titulo, font=dict(size=13, family="Inter, sans-serif"), x=0.02),
        margin=dict(l=50, r=20, t=45, b=50),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(family="Inter, system-ui, sans-serif", size=11),
        showlegend=(n_trazas > 1),
        legend=dict(bgcolor="rgba(0,0,0,0)", font=dict(size=10)),
        uirevision=uirevision,
        hovermode="closest",
    )

    if disposicion == "vertical":
        layout_kwargs["xaxis"] = dict(
            title="Desplazamiento (mm)",
            zeroline=True,
            zerolinecolor="gray",
            zerolinewidth=1,
        )
        layout_kwargs["yaxis"] = dict(
            title="Profundidad (m)",
            autorange="reversed",
        )
    else:
        layout_kwargs["xaxis"] = dict(title="Distancia (m)")
        layout_kwargs["yaxis"] = dict(
            title="Desplazamiento (mm)",
            zeroline=True,
            zerolinecolor="gray",
            zerolinewidth=1,
        )

    fig.update_layout(**layout_kwargs)
    return fig


# ── Cálculo vectorizado de series temporales (Fase 4.1) ─────────────────────


def _ffill_ventana(
    df: pd.DataFrame,
    max_horas: float,
    activa_mask: "pd.Series | None" = None,
) -> pd.DataFrame:
    """
    Forward-fill por columna dentro de la ventana max_horas.
    Semantica identica a ultimos_valores_antes: estrictamente anterior, dentro de max_horas.
    Un valor NaN que no tiene candidato en ventana permanece NaN.
    activa_mask: Serie booleana alineada con df.index; solo filas True pueden ser origen
    del relleno. Sin activa_mask cualquier fila con valor es origen (comportamiento original).
    Los valores originales no NaN se preservan siempre, sea la fila activa o no.
    """
    ts_index = df.index  # DatetimeIndex
    ts_series = pd.Series(ts_index.values, index=ts_index, dtype="datetime64[ns]")
    result = df.copy()

    for col in df.columns:
        s = df[col]
        mask = s.notna() if activa_mask is None else s.notna() & activa_mask
        if not mask.any():
            continue
        valid_ts = ts_series.where(mask).ffill()
        gap_h = (ts_series - valid_ts).dt.total_seconds() / 3600.0
        filled = s.where(mask).ffill()
        result[col] = s.combine_first(filled.where(gap_h <= max_horas))

    return result


def _ffill_ventana_con_carrier(
    df_b: pd.DataFrame,
    df_a: pd.DataFrame,
    max_horas: float,
    activa_mask: "pd.Series | None" = None,
) -> pd.DataFrame:
    """
    Forward-fill dev_b usando como carrier las filas donde dev_a no es NaN.
    Replica el comportamiento de ipi_store.ultimos_valores_antes en sensores biaxiales:
    dev_b viene de la misma fila que el ultimo dev_a valido (no del ultimo dev_b valido).
    activa_mask: Serie booleana alineada con df_a.index; solo filas True sirven de carrier.
    """
    ts_index = df_a.index
    ts_series = pd.Series(ts_index.values, index=ts_index, dtype="datetime64[ns]")
    result = pd.DataFrame(np.nan, index=ts_index, columns=df_b.columns, dtype=float)

    for col in df_b.columns:
        sa = df_a[col]
        sb = df_b[col]
        mask_a = sa.notna() if activa_mask is None else sa.notna() & activa_mask
        if not mask_a.any():
            continue
        valid_ts_a = ts_series.where(mask_a).ffill()
        gap_h = (ts_series - valid_ts_a).dt.total_seconds() / 3600.0
        # dev_b se propaga solo desde filas donde dev_a era valido (y campana activa)
        result[col] = sb.where(mask_a).ffill().where(gap_h <= max_horas)

    return result


def _acumular_matrix(incr: pd.DataFrame, sentido: str) -> pd.DataFrame:
    """
    Acumulacion vectorizada (ts × node) nueva topologia DEC-021.

    Topologia: segment k (0..N-1) va del node k al k+1.
    inicio-fin: node 0 empotrado; node k = sum(incr[0..k-1]), k=1..N.
    fin-inicio: node N empotrado; node k = sum(incr[k..N-1]), k=0..N-1.
    Salida: DataFrame (ts × N+1) con columnas node 0..N.

    NaN en incr[k] propaga NaN a todos los nodes mas lejanos del ancla.
    """
    if incr.empty:
        n = len(incr.columns)
        return pd.DataFrame(index=incr.index, columns=list(range(n + 1)), dtype=float)

    segs = sorted(incr.columns)
    n = len(segs)
    df = incr[segs]

    if sentido == "fin-inicio":
        df = df[segs[::-1]]

    nan_mask = df.isna()
    # has_nan_up_to[:, k] = True si algun incr[0..k] era NaN en esa fila
    has_nan_up_to = nan_mask.cumsum(axis=1).astype(bool)

    # cumsum sin shift: cumsum[:, k] = sum(incr[0..k]), valido solo si no hay NaN en [0..k]
    cumsum = df.fillna(0.0).cumsum(axis=1)
    cumsum_masked = cumsum.where(~has_nan_up_to)
    # cumsum_masked[:,k] → node k+1 para inicio-fin (col k = sum incr[0..k])

    # Columna ancla = 0.0 siempre (node 0 o node N segun sentido)
    anchor = pd.DataFrame(0.0, index=df.index, columns=["_a"])
    result = pd.concat([anchor, cumsum_masked], axis=1)

    if sentido == "inicio-fin":
        result.columns = list(range(n + 1))  # [0, 1, ..., N]
    else:
        # Sentido revertido: ancla → node N; col k del cumsum → node N-k-1
        result.columns = list(range(n, -1, -1))  # [N, N-1, ..., 0]
        result = result[list(range(n + 1))]       # ordenar a [0..N]

    return result


def _expandir_procedencia(proc_segs: pd.DataFrame, sentido: str) -> pd.DataFrame:
    """
    Expande la matriz de procedencia por segmento (ts × N_segs) a (ts × N+1_nodes).

    proc del nodo k = max de los proc de los segmentos que contribuyen a su acumulacion.
    Valores: 0 = medido, 1 = arrastrado, 2 = recto.
    Ancla (node 0 o N) siempre 0.
    """
    segs = sorted(proc_segs.columns)
    n = len(segs)
    arr = proc_segs[segs].astype(np.int8)

    if sentido == "inicio-fin":
        # node k = max(seg 0..k-1); node 0 = 0
        cum_max = arr.cummax(axis=1)
        zero_col = pd.DataFrame(np.int8(0), index=arr.index, columns=["_a"])
        result = pd.concat([zero_col, cum_max], axis=1)
        result.columns = list(range(n + 1))
    else:
        # node k = max(seg k..N-1); node N = 0
        arr_rev = arr[segs[::-1]]
        cum_max_rev = arr_rev.cummax(axis=1)
        zero_col = pd.DataFrame(np.int8(0), index=arr.index, columns=["_a"])
        result = pd.concat([zero_col, cum_max_rev], axis=1)
        result.columns = list(range(n, -1, -1))
        result = result[list(range(n + 1))]

    return result.astype(np.int8)


def reducir_minmax(x_ms: np.ndarray, Y: np.ndarray, n_tramos: int = 750) -> list:
    """
    Reduce Y (n_pts × n_segmentos) a ≤ 2×n_tramos puntos por segmento preservando picos locales.

    Por cada tramo de igual numero de indices emite el minimo y el maximo (con su ts real),
    en orden temporal. Tramo todo NaN → un punto NaN (corte de linea).
    Si n_pts ≤ 2×n_tramos, devuelve los arrays sin reducir (vistas sin copia extra del heap).

    Devuelve list[ (x_segment, y_segment) ] de longitud n_segments.
    Requisito: Y.ndim == 2, shape (n_pts, n_segments). Sin dependencias nuevas.
    """
    n_pts = Y.shape[0]
    n_segments = Y.shape[1]

    if n_pts <= 2 * n_tramos:
        return [(x_ms, Y[:, j]) for j in range(n_segments)]

    pts_por_tramo = n_pts // n_tramos
    n_t = n_pts // pts_por_tramo        # n_tramos reales (puede superar n_tramos ligeramente)
    n_recortar = n_t * pts_por_tramo    # ultimos puntos residuales se descartan

    X_3d = x_ms[:n_recortar].reshape(n_t, pts_por_tramo)           # (n_t, p)
    Y_3d = Y[:n_recortar, :].reshape(n_t, pts_por_tramo, n_segments)  # (n_t, p, n)

    todo_nan = np.all(np.isnan(Y_3d), axis=1)  # (n_t, n_segments)

    # Sustituir NaN por 0 para que argmin/argmax no lancen ValueError en tramos todo-NaN
    Y_safe = np.where(np.isnan(Y_3d), 0.0, Y_3d)
    idx_min = np.argmin(Y_safe, axis=1)   # (n_t, n_segments)
    idx_max = np.argmax(Y_safe, axis=1)   # (n_t, n_segments)

    t_range = np.arange(n_t)
    n_range = np.arange(n_segments)

    x_min = X_3d[t_range[:, None], idx_min]                           # (n_t, n_segments)
    x_max = X_3d[t_range[:, None], idx_max]
    val_min = Y_3d[t_range[:, None], idx_min, n_range[None, :]]      # (n_t, n_segments)
    val_max = Y_3d[t_range[:, None], idx_max, n_range[None, :]]

    # Tramos todo NaN: timestamp central, valor NaN
    x_mid = X_3d[:, pts_por_tramo // 2]                              # (n_t,)
    x_min = np.where(todo_nan, x_mid[:, None], x_min)
    x_max = np.where(todo_nan, x_mid[:, None], x_max)
    val_min = np.where(todo_nan, np.nan, val_min)
    val_max = np.where(todo_nan, np.nan, val_max)

    # Interleave en orden temporal: primero el punto con menor x  (2*n_t, n_segments)
    primero_min = x_min <= x_max
    x_out = np.empty((2 * n_t, n_segments), dtype=np.float64)
    y_out = np.empty((2 * n_t, n_segments), dtype=np.float64)
    x_out[0::2] = np.where(primero_min, x_min, x_max)
    y_out[0::2] = np.where(primero_min, val_min, val_max)
    x_out[1::2] = np.where(primero_min, x_max, x_min)
    y_out[1::2] = np.where(primero_min, val_max, val_min)

    return [(x_out[:, j], y_out[:, j]) for j in range(n_segments)]


def calcular_serie(
    dev: dict,
    ts_rango: list[str],
    ref_dev: dict,
    config: dict,
    contorno: dict | None = None,
    segmentos: list[dict] | None = None,
    tramos: list[dict] | None = None,
) -> tuple[dict, dict]:
    """
    Calcula el nivel calc (desplazamiento acumulado) para una serie de timestamps.
    Semantica identica a calcular_perfil: mismas reglas F7, F9, NULL!=0, sentido_calculo.
    Sin bucles Python por timestamp; operaciones matriciales ts x nodo.

    Parametros:
      dev       — salida de ipi_store.matriz_dev: {"ts", "dev_a", "dev_b"}.
                  Rango dev: [desde - lookback_horas, hasta]; incluye datos previos
                  a ts_rango para que F7 tenga historico en los primeros timestamps.
      ts_rango  — lista de timestamps activos de salida (strings ISO 8601), subconjunto
                  de dev["ts"]. Solo estos aparecen en el resultado.
      ref_dev   — salida de ipi_store.ref_dev_serie: {"dev_a": {segment:float|None},
                  "dev_b": {segment:float|None}, "ts_ref": str}. F7 ya aplicado.
                  Ignorado cuando tramos != None.
      config    — salida de ipi_store.config_calculo: {"sentido_calculo", "biaxial",
                  "arrastre_max_horas"}.
      tramos    — lista ordenada por ts_ref de dicts por tramo (DEC-035 S2):
                  {"ts_ref": str, "dev_a": {segment: float|None},
                   "dev_b": {segment: float|None},
                   "base": opcional {"a": {nodo: mm}, "b": {nodo: mm}}}.
                  Los dev_* llegan SIN rellenar.
                  tramos=None (por defecto) → comportamiento anterior usando ref_dev.
                  Con tramos:
                    - F7 por tramo: sin origen anterior a tramos[i]["ts_ref"] (r_i).
                    - Resta contra la referencia del tramo.
                    - Base del tramo i: "base" si se proporciona; si no, D_pre en u_i
                      (último ts en ts_rango estrictamente antes de r_i) del tramo
                      anterior; tramo 0 sin "base" → ceros.
                    - Base usa D_pre pre-contorno (DEC-035).
                    - Contorno: solo tramos[0]["ts_ref"] (r0) se salta.
                    - ts en ts_rango < tramos[0]["ts_ref"] se excluyen de la salida.
                    - deltas_contorno_a/b en resumen: DataFrames vacíos (S3 los persistirá
                      por tramo cuando orqueste el ciclo completo).

    Devuelve:
      (desp, resumen)

      desp: {
        "desp_a": pd.DataFrame,  # index=ts (str ISO 8601), columns=node (int, 0..N), float/NaN
        "desp_b": pd.DataFrame,  # idem; todo NaN si sensor uniaxial
        "proc_a": pd.DataFrame,  # int8: 0=medido, 1=arrastrado (F7), 2=recto (F11)
        "proc_b": pd.DataFrame,  # idem eje B; todo 0 si uniaxial
      }

      resumen: {
        "huecos_a": int,                    # (ts,nodo) con dev_a NaN original en ts_rango
        "arrastrados_a": int,               # de esos, cubiertos por F7
        "sin_historico_a": int,             # de esos, sin candidato en ventana
        "huecos_b": int,                    # idem eje B (0 si uniaxial)
        "arrastrados_b": int,
        "sin_historico_b": int,
        "rectos_a": int,                    # (ts,nodo) con incr NaN tras F7 → fijado a 0
        "rectos_b": int,
        "acumulaciones_interrumpidas": int, # (ts,nodo) con desp_a NaN residual
      }
    """
    biaxial: bool = config.get("biaxial", False)
    sentido: str = config.get("sentido_calculo", "inicio-fin")
    max_horas: float = config.get("arrastre_max_horas", 24.0)

    dev_a_wide: pd.DataFrame = dev["dev_a"]
    dev_b_wide: pd.DataFrame = dev["dev_b"]

    _resumen_vacio = {
        "huecos_a": 0, "arrastrados_a": 0, "sin_historico_a": 0,
        "huecos_b": 0, "arrastrados_b": 0, "sin_historico_b": 0,
        "rectos_a": 0, "rectos_b": 0,
        "acumulaciones_interrumpidas": 0,
    }
    if dev_a_wide.empty or not ts_rango:
        empty = pd.DataFrame(index=pd.Index(ts_rango), columns=dev_a_wide.columns, dtype=float)
        empty_i = pd.DataFrame(
            np.int8(0), index=pd.Index(ts_rango), columns=dev_a_wide.columns, dtype=np.int8,
        )
        return {
            "desp_a": empty, "desp_b": empty.copy(),
            "proc_a": empty_i, "proc_b": empty_i.copy(),
        }, _resumen_vacio

    # ── Modo tramos DEC-035 S2: F7 por tramo, referencias múltiples ──────────
    if tramos is not None:
        ts_r0_str = tramos[0]["ts_ref"]
        ts_activos_set_t = set(pd.to_datetime(ts_rango))
        ts_rango_dti = pd.DatetimeIndex(ts_rango)  # conversión única; tramo boundaries con searchsorted

        desp_a_list: list[pd.DataFrame] = []
        desp_b_list: list[pd.DataFrame] = []
        proc_a_list: list[pd.DataFrame] = []
        proc_b_list: list[pd.DataFrame] = []
        deltas_a_list: list[pd.DataFrame] = []
        deltas_b_list: list[pd.DataFrame] = []

        totales: dict = {
            "huecos_a": 0, "arrastrados_a": 0, "sin_historico_a": 0,
            "huecos_b": 0, "arrastrados_b": 0, "sin_historico_b": 0,
            "rectos_a": 0, "rectos_b": 0, "interpolados_a": 0, "interpolados_b": 0,
            "acumulaciones_interrumpidas": 0,
        }

        prev_desp_a_pre: pd.DataFrame | None = None
        prev_desp_b_pre: pd.DataFrame | None = None

        politica_t = config.get("politica_relleno", "interpolar")
        _xn_t = posiciones_nodo(segmentos) if segmentos is not None else None
        x_pos_t = _xn_t if (contorno is not None) else None
        _xm_t = (_xn_t[:-1] + _xn_t[1:]) / 2 if _xn_t is not None else None
        _use_spatial_t = (
            _xm_t is not None
            and segmentos is not None
            and len(segmentos) == dev_a_wide.shape[1]
        )

        # F7 vectorizado sobre el rango completo — una sola llamada, O(T_total)
        activa_mask_t = pd.Series(
            dev_a_wide.index.isin(ts_activos_set_t),
            index=dev_a_wide.index,
            dtype=bool,
        )
        dev_a_f_all = _ffill_ventana(dev_a_wide, max_horas, activa_mask_t)
        if biaxial:
            dev_b_f_all = _ffill_ventana_con_carrier(
                dev_b_wide, dev_a_wide, max_horas, activa_mask_t,
            )
        else:
            dev_b_f_all = pd.DataFrame(
                np.nan, index=dev_a_wide.index, columns=dev_a_wide.columns, dtype=float,
            )

        # Invalidar fills cruzados globalmente en O(T_total) con cumsum numpy (DEC-035 S2):
        # ninguna fila del tramo i puede heredar un origen de ts < r_i.
        # Nota: Timestamp.value es ns pero DatetimeIndex.asi8 es μs en pandas 2.x
        # con resolución μs → usar searchsorted pandas-level para evitar la discrepancia.
        _r_ts = pd.DatetimeIndex([pd.Timestamp(t["ts_ref"]) for t in tramos])
        _tramo_lbl_arr = np.clip(
            _r_ts.searchsorted(dev_a_wide.index, side="right") - 1,
            0, len(tramos) - 1,
        ).astype(np.intp)
        # _act_nna_vals[t,c] = True si dev_a original es no-NaN Y campaña activa
        _act_nna_vals = dev_a_wide.notna().values & activa_mask_t.values[:, np.newaxis]
        _cum_total = _act_nna_vals.cumsum(axis=0)  # (T_all, C), cumsum global

        # Para cada tramo i, offset = cumsum justo antes de que empiece ese tramo.
        # Preappend una fila de ceros: _cum_padded[_tramo_starts[i]] = valor antes del tramo i.
        _tramo_starts = np.searchsorted(_tramo_lbl_arr, np.arange(len(tramos)), side='left')
        _cum_padded = np.vstack([
            np.zeros((1, _cum_total.shape[1]), dtype=_cum_total.dtype), _cum_total,
        ])
        # cumsum within-tramo para cada fila
        _cum_tramo_vals = _cum_total - _cum_padded[_tramo_starts[_tramo_lbl_arr]]

        _has_cur_vals = _cum_tramo_vals > 0              # origen en [r_i, t] — para dev_b
        _has_pri_vals = _cum_tramo_vals > _act_nna_vals  # origen en [r_i, t) — para dev_a

        _cross_a_gl = dev_a_wide.isna().values & dev_a_f_all.notna().values & ~_has_pri_vals
        dev_a_f_all = pd.DataFrame(
            np.where(_cross_a_gl, np.nan, dev_a_f_all.values),
            index=dev_a_f_all.index, columns=dev_a_f_all.columns,
        )
        if biaxial:
            _cross_b_gl = dev_b_f_all.notna().values & ~_has_cur_vals
            dev_b_f_all = pd.DataFrame(
                np.where(_cross_b_gl, np.nan, dev_b_f_all.values),
                index=dev_b_f_all.index, columns=dev_b_f_all.columns,
            )

        for i, tramo in enumerate(tramos):
            r_i_dt = pd.Timestamp(tramo["ts_ref"])
            r_next_dt = pd.Timestamp(tramos[i + 1]["ts_ref"]) if i + 1 < len(tramos) else None

            # ts_tramo: searchsorted O(log T) en lugar de list comprehension O(T)
            lo = ts_rango_dti.searchsorted(r_i_dt, side='left')
            hi = (
                ts_rango_dti.searchsorted(r_next_dt, side='left')
                if r_next_dt is not None else len(ts_rango_dti)
            )
            ts_tramo = ts_rango[lo:hi]
            if not ts_tramo:
                continue
            ts_dt_i = ts_rango_dti[lo:hi]

            _start = dev_a_wide.index.searchsorted(r_i_dt, side='left')
            _end = (
                dev_a_wide.index.searchsorted(r_next_dt, side='left')
                if r_next_dt is not None else len(dev_a_wide)
            )
            # Fills cruzados ya invalidados en pre-bucle; slices son views O(1)
            dev_a_slice_i = dev_a_wide.iloc[_start:_end]
            dev_a_f_i = dev_a_f_all.iloc[_start:_end]
            if biaxial:
                dev_b_slice_i = dev_b_wide.iloc[_start:_end]
                dev_b_f_i = dev_b_f_all.iloc[_start:_end]
            else:
                dev_b_f_i = dev_b_f_all.iloc[_start:_end]

            dev_a_out_i = dev_a_f_i.reindex(ts_dt_i)
            dev_b_out_i = dev_b_f_i.reindex(ts_dt_i)

            # Resumen huecos del tramo
            orig_a_i = dev_a_slice_i.reindex(ts_dt_i)
            fill_a_i = dev_a_out_i
            hueco_a_m = orig_a_i.isna()
            arras_a_m = hueco_a_m & fill_a_i.notna()
            h_a = int(hueco_a_m.values.sum())
            ar_a = int(arras_a_m.values.sum())
            totales["huecos_a"] += h_a
            totales["arrastrados_a"] += ar_a
            totales["sin_historico_a"] += h_a - ar_a

            arras_a_segs = arras_a_m.reindex(ts_dt_i).fillna(value=False)
            arras_a_segs.index = ts_tramo
            arras_a_segs.columns.name = None

            if biaxial:
                orig_b_i = dev_b_slice_i.reindex(ts_dt_i)
                fill_b_i = dev_b_out_i
                hueco_b_m = orig_b_i.isna() & ~orig_a_i.isna()
                arras_b_m = hueco_b_m & fill_b_i.notna()
                h_b = int(hueco_b_m.values.sum())
                ar_b = int(arras_b_m.values.sum())
                totales["huecos_b"] += h_b
                totales["arrastrados_b"] += ar_b
                totales["sin_historico_b"] += h_b - ar_b
                arras_b_segs = arras_b_m.reindex(ts_dt_i).fillna(value=False)
                arras_b_segs.index = ts_tramo
                arras_b_segs.columns.name = None
            else:
                arras_b_segs = pd.DataFrame(
                    False, index=pd.Index(ts_tramo), columns=arras_a_segs.columns, dtype=bool,
                )

            # Incremento vs referencia del tramo
            ref_a_i = pd.Series(tramo.get("dev_a") or {}, dtype=float)
            incr_a_i = dev_a_out_i.sub(ref_a_i, axis=1)
            if biaxial:
                ref_b_i = pd.Series(tramo.get("dev_b") or {}, dtype=float)
                incr_b_i = dev_b_out_i.sub(ref_b_i, axis=1)
            else:
                incr_b_i = pd.DataFrame(
                    np.nan, index=dev_a_out_i.index, columns=dev_a_out_i.columns, dtype=float,
                )

            # Relleno espacial (DEC-039)
            if _use_spatial_t:
                incr_a_i, interp_a_m, recto_a_m = _rellenar_df(incr_a_i, _xm_t, politica_t)
                if biaxial:
                    incr_b_i, interp_b_m, recto_b_m = _rellenar_df(incr_b_i, _xm_t, politica_t)
                else:
                    interp_b_m = pd.DataFrame(False, index=incr_a_i.index, columns=incr_a_i.columns, dtype=bool)
                    recto_b_m = pd.DataFrame(False, index=incr_a_i.index, columns=incr_a_i.columns, dtype=bool)
            else:
                recto_a_m = incr_a_i.isna()
                incr_a_i = incr_a_i.fillna(0.0)
                interp_a_m = pd.DataFrame(False, index=incr_a_i.index, columns=incr_a_i.columns, dtype=bool)
                if biaxial:
                    recto_b_m = incr_b_i.isna()
                    incr_b_i = incr_b_i.fillna(0.0)
                else:
                    recto_b_m = pd.DataFrame(False, index=incr_a_i.index, columns=incr_a_i.columns, dtype=bool)
                interp_b_m = pd.DataFrame(False, index=incr_a_i.index, columns=incr_a_i.columns, dtype=bool)
            totales["rectos_a"] += int(recto_a_m.values.sum())
            totales["rectos_b"] += int(recto_b_m.values.sum()) if biaxial else 0
            totales["interpolados_a"] += int(interp_a_m.values.sum())
            totales["interpolados_b"] += int(interp_b_m.values.sum()) if biaxial else 0

            # Acumulación vectorizada
            desp_a_i = _acumular_matrix(incr_a_i, sentido)
            desp_b_i = _acumular_matrix(incr_b_i, sentido) if biaxial else pd.DataFrame(
                np.nan, index=incr_a_i.index, columns=desp_a_i.columns, dtype=float,
            )
            totales["acumulaciones_interrumpidas"] += int(desp_a_i.isna().values.sum())

            # Base del tramo
            base_i = tramo.get("base")
            if base_i is None:
                if i == 0:
                    base_i = {"a": {}, "b": {}}
                else:
                    ts_antes = [ts for ts in ts_rango if pd.Timestamp(ts) < r_i_dt]
                    if not ts_antes or prev_desp_a_pre is None:
                        raise ValueError(
                            f"calcular_serie (tramos): tramo {i} ts_ref={tramo['ts_ref']!r}: "
                            "sin 'base' y ningún ts anterior en ts_rango para derivarla."
                        )
                    u_i = ts_antes[-1]
                    if u_i not in prev_desp_a_pre.index:
                        raise ValueError(
                            f"calcular_serie (tramos): tramo {i} u_i={u_i!r} no está "
                            "en el resultado del tramo anterior."
                        )
                    base_a_raw = prev_desp_a_pre.loc[u_i].to_dict()
                    base_i = {
                        "a": {k: v for k, v in base_a_raw.items() if not pd.isna(v)},
                        "b": {},
                    }
                    if biaxial and prev_desp_b_pre is not None:
                        base_b_raw = prev_desp_b_pre.loc[u_i].to_dict()
                        base_i["b"] = {k: v for k, v in base_b_raw.items() if not pd.isna(v)}

            # Suma base vectorizada (NaN + cualquier valor = NaN: invariante preservado)
            _ba = np.array(
                [float((base_i.get("a") or {}).get(int(c), 0.0)) for c in desp_a_i.columns],
                dtype=np.float64,
            )
            desp_a_i = desp_a_i + _ba
            if biaxial:
                _bb = np.array(
                    [float((base_i.get("b") or {}).get(int(c), 0.0)) for c in desp_b_i.columns],
                    dtype=np.float64,
                )
                desp_b_i = desp_b_i + _bb

            # Índices a strings ISO 8601
            desp_a_i.index = ts_tramo
            desp_b_i.index = ts_tramo

            # Guardar D_pre pre-contorno para derivar base del tramo siguiente
            prev_desp_a_pre = desp_a_i.copy()
            prev_desp_b_pre = desp_b_i.copy() if biaxial else None

            # Procedencia por segmento
            recto_a_segs_t = recto_a_m.copy()
            recto_a_segs_t.index = ts_tramo
            interp_a_segs_t = interp_a_m.copy()
            interp_a_segs_t.index = ts_tramo
            proc_segs_a_i = arras_a_segs.astype(np.int8)
            proc_segs_a_i = proc_segs_a_i.where(~recto_a_segs_t, np.int8(2))
            proc_segs_a_i = proc_segs_a_i.where(~interp_a_segs_t, np.int8(3))

            if biaxial:
                recto_b_segs_t = recto_b_m.copy()
                recto_b_segs_t.index = ts_tramo
                interp_b_segs_t = interp_b_m.copy()
                interp_b_segs_t.index = ts_tramo
                proc_segs_b_i = arras_b_segs.astype(np.int8)
                proc_segs_b_i = proc_segs_b_i.where(~recto_b_segs_t, np.int8(2))
                proc_segs_b_i = proc_segs_b_i.where(~interp_b_segs_t, np.int8(3))
            else:
                proc_segs_b_i = pd.DataFrame(
                    np.int8(0), index=pd.Index(ts_tramo), columns=arras_a_segs.columns, dtype=np.int8,
                )

            proc_a_i = _expandir_procedencia(proc_segs_a_i, sentido)
            proc_b_i = (
                _expandir_procedencia(proc_segs_b_i, sentido) if biaxial
                else pd.DataFrame(
                    np.int8(0), index=pd.Index(ts_tramo), columns=desp_a_i.columns, dtype=np.int8,
                )
            )

            # Contorno: salta solo r0 (tramos[0]["ts_ref"])
            if x_pos_t is not None:
                def _ctorno_tramo(eje_key: str, _ts_t: list[str]) -> dict:
                    out: dict = {}
                    for ts_c, d in contorno.items():
                        if ts_c == ts_r0_str or ts_c not in _ts_t:
                            continue
                        puntos = d.get(eje_key) if isinstance(d, dict) else None
                        if puntos:
                            out[ts_c] = puntos
                    return out

                c_a_t = _ctorno_tramo("a", ts_tramo)
                if c_a_t:
                    desp_a_i, da_delta = _aplicar_contorno_matrix(desp_a_i, x_pos_t, c_a_t)
                    deltas_a_list.append(da_delta)
                if biaxial:
                    c_b_t = _ctorno_tramo("b", ts_tramo)
                    if c_b_t:
                        desp_b_i, db_delta = _aplicar_contorno_matrix(desp_b_i, x_pos_t, c_b_t)
                        deltas_b_list.append(db_delta)

            desp_a_list.append(desp_a_i)
            desp_b_list.append(desp_b_i)
            proc_a_list.append(proc_a_i)
            proc_b_list.append(proc_b_i)

        if not desp_a_list:
            empty_t = pd.DataFrame(
                index=pd.Index([], dtype=str), columns=dev_a_wide.columns, dtype=float,
            )
            empty_ti = pd.DataFrame(
                np.int8(0), index=pd.Index([], dtype=str), columns=dev_a_wide.columns, dtype=np.int8,
            )
            totales["deltas_contorno_a"] = pd.DataFrame(dtype=float)
            totales["deltas_contorno_b"] = pd.DataFrame(dtype=float)
            return {
                "desp_a": empty_t, "desp_b": empty_t.copy(),
                "proc_a": empty_ti, "proc_b": empty_ti.copy(),
            }, totales

        totales["deltas_contorno_a"] = (
            pd.concat(deltas_a_list) if deltas_a_list else pd.DataFrame(dtype=float)
        )
        totales["deltas_contorno_b"] = (
            pd.concat(deltas_b_list) if deltas_b_list else pd.DataFrame(dtype=float)
        )

        logger.debug(
            "calcular_serie (tramos=%d): %d ts | rectos_a=%d interpolados_a=%d",
            len(tramos), sum(len(d) for d in desp_a_list),
            totales["rectos_a"], totales["interpolados_a"],
        )
        return {
            "desp_a": pd.concat(desp_a_list),
            "desp_b": pd.concat(desp_b_list),
            "proc_a": pd.concat(proc_a_list),
            "proc_b": pd.concat(proc_b_list),
        }, totales

    # ── F7 vectorizado sobre el rango ampliado ────────────────────────────────
    # Solo las campanas activas sirven de origen: ts_rango contiene exactamente las activas
    ts_activos_set = set(pd.to_datetime(ts_rango))
    activa_mask = pd.Series(
        dev_a_wide.index.isin(ts_activos_set),
        index=dev_a_wide.index,
        dtype=bool,
    )
    dev_a_f = _ffill_ventana(dev_a_wide, max_horas, activa_mask)
    if biaxial:
        dev_b_f = _ffill_ventana_con_carrier(dev_b_wide, dev_a_wide, max_horas, activa_mask)
    else:
        dev_b_f = pd.DataFrame(np.nan, index=dev_a_wide.index, columns=dev_a_wide.columns, dtype=float)

    # ── Recortar al rango de salida (descarta el periodo de lookback) ─────────
    ts_dt = pd.to_datetime(ts_rango)
    dev_a_out = dev_a_f.reindex(ts_dt)
    dev_b_out = dev_b_f.reindex(ts_dt)

    # ── Resumen de huecos (sobre ts_rango, antes y despues de F7) ─────────────
    mask_rango = dev_a_wide.index.isin(set(ts_dt))
    orig_a = dev_a_wide.loc[mask_rango]
    fill_a = dev_a_f.loc[mask_rango]

    huecos_a_mask = orig_a.isna()
    arrastrados_a_mask = huecos_a_mask & fill_a.notna()
    huecos_a = int(huecos_a_mask.values.sum())
    arrastrados_a = int(arrastrados_a_mask.values.sum())
    sin_historico_a = huecos_a - arrastrados_a

    if biaxial:
        orig_b = dev_b_wide.loc[mask_rango]
        fill_b = dev_b_f.loc[mask_rango]
        huecos_b_mask = orig_b.isna() & ~orig_a.isna()
        arrastrados_b_mask = huecos_b_mask & fill_b.notna()
        arrastrados_b = int(arrastrados_b_mask.values.sum())
        huecos_b = int(huecos_b_mask.values.sum())
        sin_historico_b = huecos_b - arrastrados_b
    else:
        arrastrados_b_mask = None
        huecos_b = arrastrados_b = sin_historico_b = 0

    # ── Máscaras de arrastre F7 por segmento (reindexadas a ts_rango) ─────────
    arrastrado_a_segs = arrastrados_a_mask.reindex(ts_dt).fillna(value=False)
    arrastrado_a_segs.index = ts_rango
    arrastrado_a_segs.columns.name = None

    if biaxial and arrastrados_b_mask is not None:
        arrastrado_b_segs = arrastrados_b_mask.reindex(ts_dt).fillna(value=False)
        arrastrado_b_segs.index = ts_rango
        arrastrado_b_segs.columns.name = None
    else:
        arrastrado_b_segs = pd.DataFrame(
            False, index=pd.Index(ts_rango), columns=arrastrado_a_segs.columns, dtype=bool,
        )

    # ── Incremento respecto a la referencia ───────────────────────────────────
    ref_a_series = pd.Series(ref_dev["dev_a"], dtype=float)
    incr_a = dev_a_out.sub(ref_a_series, axis=1)

    if biaxial:
        ref_b_series = pd.Series(ref_dev["dev_b"], dtype=float)
        incr_b = dev_b_out.sub(ref_b_series, axis=1)
    else:
        incr_b = pd.DataFrame(np.nan, index=dev_a_out.index, columns=dev_a_out.columns, dtype=float)

    # ── Relleno espacial (DEC-039): interior → interpola; extremos → recto. ──
    politica = config.get("politica_relleno", "interpolar")
    if segmentos is not None and len(segmentos) == incr_a.shape[1]:
        _xn = posiciones_nodo(segmentos)
        _xm = (_xn[:-1] + _xn[1:]) / 2
        incr_a, interp_a_mask, recto_a_mask = _rellenar_df(incr_a, _xm, politica)
        if biaxial:
            incr_b, interp_b_mask, recto_b_mask = _rellenar_df(incr_b, _xm, politica)
        else:
            interp_b_mask = pd.DataFrame(False, index=incr_a.index, columns=incr_a.columns, dtype=bool)
            recto_b_mask = pd.DataFrame(False, index=incr_a.index, columns=incr_a.columns, dtype=bool)
    else:
        recto_a_mask = incr_a.isna()
        incr_a = incr_a.fillna(0.0)
        interp_a_mask = pd.DataFrame(False, index=incr_a.index, columns=incr_a.columns, dtype=bool)
        if biaxial:
            recto_b_mask = incr_b.isna()
            incr_b = incr_b.fillna(0.0)
        else:
            recto_b_mask = pd.DataFrame(False, index=incr_a.index, columns=incr_a.columns, dtype=bool)
        interp_b_mask = pd.DataFrame(False, index=incr_a.index, columns=incr_a.columns, dtype=bool)

    rectos_a = int(recto_a_mask.values.sum())
    rectos_b = int(recto_b_mask.values.sum()) if biaxial else 0
    interpolados_a = int(interp_a_mask.values.sum())
    interpolados_b = int(interp_b_mask.values.sum()) if biaxial else 0

    # ── Acumulacion con F9; incr_a/b ya sin NaN para los ejes activos ─────────
    desp_a = _acumular_matrix(incr_a, sentido)
    desp_b = _acumular_matrix(incr_b, sentido) if biaxial else pd.DataFrame(
        np.nan, index=incr_a.index, columns=desp_a.columns, dtype=float,
    )

    interrupciones = int(desp_a.isna().values.sum())

    # ── Procedencia por segmento (int8): 0=medido, 1=arrastrado, 2=recto, 3=interpolado ──
    recto_a_segs = recto_a_mask.copy()
    recto_a_segs.index = ts_rango
    interp_a_segs = interp_a_mask.copy()
    interp_a_segs.index = ts_rango
    proc_segs_a = arrastrado_a_segs.astype(np.int8)
    proc_segs_a = proc_segs_a.where(~recto_a_segs, np.int8(2))
    proc_segs_a = proc_segs_a.where(~interp_a_segs, np.int8(3))

    if biaxial:
        recto_b_segs = recto_b_mask.copy()
        recto_b_segs.index = ts_rango
        interp_b_segs = interp_b_mask.copy()
        interp_b_segs.index = ts_rango
        proc_segs_b = arrastrado_b_segs.astype(np.int8)
        proc_segs_b = proc_segs_b.where(~recto_b_segs, np.int8(2))
        proc_segs_b = proc_segs_b.where(~interp_b_segs, np.int8(3))
    else:
        proc_segs_b = pd.DataFrame(
            np.int8(0), index=pd.Index(ts_rango), columns=arrastrado_a_segs.columns, dtype=np.int8,
        )

    # ── Expandir procedencia de segmentos a nodos (max acumulado por sentido) ──
    proc_a = _expandir_procedencia(proc_segs_a, sentido)
    proc_b = (
        _expandir_procedencia(proc_segs_b, sentido) if biaxial
        else pd.DataFrame(
            np.int8(0), index=pd.Index(ts_rango), columns=desp_a.columns, dtype=np.int8,
        )
    )

    # Indice de vuelta a strings ISO 8601
    desp_a.index = ts_rango
    desp_b.index = ts_rango

    # Corrección por condiciones de contorno (F11-S2) ─────────────────────
    if contorno is not None and segmentos is not None:
        x_pos = posiciones_nodo(segmentos)
        ts_ref_str = ref_dev.get("ts_ref")

        def _contorno_eje_serie(eje_key: str) -> dict:
            resultado: dict = {}
            for ts_c, d in contorno.items():
                if ts_c == ts_ref_str:
                    logger.warning(
                        "calcular_serie: contorno ignorado en campaña de referencia ts=%s", ts_c,
                    )
                    continue
                puntos = d.get(eje_key) if isinstance(d, dict) else None
                if puntos:
                    resultado[ts_c] = puntos
            return resultado

        deltas_a: pd.DataFrame = pd.DataFrame(dtype=float)
        deltas_b: pd.DataFrame = pd.DataFrame(dtype=float)

        c_a = _contorno_eje_serie("a")
        if c_a:
            desp_a, deltas_a = _aplicar_contorno_matrix(desp_a, x_pos, c_a)

        if biaxial:
            c_b = _contorno_eje_serie("b")
            if c_b:
                desp_b, deltas_b = _aplicar_contorno_matrix(desp_b, x_pos, c_b)
    else:
        deltas_a = pd.DataFrame(dtype=float)
        deltas_b = pd.DataFrame(dtype=float)

    resumen = {
        "huecos_a": huecos_a,
        "arrastrados_a": arrastrados_a,
        "sin_historico_a": sin_historico_a,
        "huecos_b": huecos_b,
        "arrastrados_b": arrastrados_b,
        "sin_historico_b": sin_historico_b,
        "interpolados_a": interpolados_a,
        "interpolados_b": interpolados_b,
        "rectos_a": rectos_a,
        "rectos_b": rectos_b,
        "acumulaciones_interrumpidas": interrupciones,
        "deltas_contorno_a": deltas_a,  # DataFrame(ts × nodo) con deltas calculados por eje A
        "deltas_contorno_b": deltas_b,  # ídem eje B; vacío si uniaxial o sin contorno
    }

    logger.debug(
        "calcular_serie: %d ts × %d segmentos | huecos_a=%d arrastrados_a=%d "
        "interpolados_a=%d rectos_a=%d sin_hist_a=%d",
        len(ts_rango), len(dev_a_out.columns),
        huecos_a, arrastrados_a, interpolados_a, rectos_a, sin_historico_a,
    )
    return {
        "desp_a": desp_a,
        "desp_b": desp_b,
        "proc_a": proc_a,
        "proc_b": proc_b,
    }, resumen
