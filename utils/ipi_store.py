"""
Capa de datos hibrida para IPI: SQLite (metadatos) + Parquet particionado por anio (lecturas).

Reparto fisico por sensor:
    ipi_data/{sensor_id}/meta.db
    ipi_data/{sensor_id}/lecturas/anio=YYYY/datos.parquet

Modelo de tres niveles (ver funciones_ipi.py para el detalle):
  raw  -> valor crudo del fabricante. Se almacena en Parquet (raw_a, raw_b).
  dev  -> desviacion del segmento en mm, normalizada en la importacion. Se almacena (dev_a, dev_b).
  calc -> incremento respecto a la campana de referencia (flag referencia=1 en campanas). Derivado regenerable: se persiste
         en ipi_data/{sensor}/calc/anio=YYYY/datos.parquet (DEC-017); invalidado al cambiar referencia o reimportar.

Schema Parquet optimizado (Fase 1.1c):
  ts      -> pa.timestamp('s')   almacenado como timestamp nativo; la API publica usa string ISO 8601.
  segment -> pa.int16()
  raw_a, raw_b, dev_a, dev_b, temp -> pa.float32()
  compression -> snappy

API publica: sin imports de Dash, sin estado global, una conexion por operacion.
ts siempre entra y sale como string 'YYYY-MM-DDTHH:MM:SS'; la conversion a timestamp es interna.

La tabla 'campanas' es el indice temporal autoritativo: toda consulta sobre que timestamps
existen se responde en SQLite; el Parquet solo se abre para leer valores. La funcion
_timestamps_disponibles_parquet se conserva como linea base de verificacion de consistencia.
"""

import contextlib
import datetime as _dt
import json
import logging
import math
import os
import sqlite3
from pathlib import Path
from typing import Iterator

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

logger = logging.getLogger(__name__)

_RAIZ = Path(__file__).parent.parent / "ipi_data"

# snappy elegido sobre zstd: zstd reduce el tamano a la mitad pero su descompresion CPU
# penaliza serie() y leer_crudo() (escaneo completo del fichero) mas de lo que gana en I/O.
# perfil() se beneficia del menor tamano (pushdown toca <1% del fichero); serie() no.
# Con dos patrones de acceso opuestos sobre el mismo fichero, gana el compresor ligero.
_COMPRESION = "snappy"

_SCHEMA_LECTURAS = pa.schema([
    pa.field("ts",      pa.timestamp("s")),
    pa.field("segment", pa.int16()),
    pa.field("raw_a",   pa.float32()),
    pa.field("raw_b",   pa.float32()),
    pa.field("dev_a",   pa.float32()),
    pa.field("dev_b",   pa.float32()),
    pa.field("temp",    pa.float32()),
])

_FMT_TS = "%Y-%m-%dT%H:%M:%S"

_SCHEMA_CALC = pa.schema([
    pa.field("ts",     pa.timestamp("s")),
    pa.field("node",   pa.int16()),
    pa.field("desp_a", pa.float32()),
    pa.field("desp_b", pa.float32()),
    pa.field("proc_a", pa.int8()),
    pa.field("proc_b", pa.int8()),
])


# ---------------------------------------------------------------------------
# Helpers internos de tipos
# ---------------------------------------------------------------------------

def _df_a_arrow(df: pd.DataFrame) -> pa.Table:
    """
    Convierte DataFrame con ts como string al schema Arrow optimizado.
    La columna ts se convierte a timestamp[s] justo antes de serializar.
    """
    df2 = df.copy()
    df2["ts"] = pd.to_datetime(df2["ts"])
    return pa.Table.from_pandas(df2, schema=_SCHEMA_LECTURAS, preserve_index=False)


def _parquet_ts_a_str(df: pd.DataFrame) -> pd.DataFrame:
    """
    Convierte ts de datetime64[s] a string ISO 8601 via numpy (vectorizado en C).
    datetime64[s].astype(str) produce exactamente 'YYYY-MM-DDTHH:MM:SS', sin zona horaria.
    Sustituye .dt.strftime() elemento-a-elemento que penalizaba serie() y leer_crudo().
    """
    df = df.copy()
    df["ts"] = df["ts"].values.astype("datetime64[s]").astype(str)
    return df


def _nan_a_none(df: pd.DataFrame) -> list[dict]:
    """
    Convierte DataFrame a lista de dicts reemplazando NaN/NA por None en columnas numericas.

    Razon del try/except: float32 leido de Parquet llega como numpy.float32, que no es
    isinstance(..., float). math.isnan() acepta cualquier tipo con __float__ (incluyendo
    numpy.float32), y lanza TypeError para tipos no numericos (str, int de Python). Asi
    se evita importar numpy y el codigo es robusto a cambios de backend de pandas.
    """
    registros = df.to_dict(orient="records")
    for fila in registros:
        for k, v in fila.items():
            if v is None:
                continue
            try:
                if math.isnan(v):
                    fila[k] = None
            except TypeError:
                pass
    return registros


def _normalizar_rango(
    desde: str | None, hasta: str | None
) -> tuple[str | None, str | None]:
    """Normaliza el rango de fechas: extiende fechas sin hora al dia completo."""
    if desde is not None and len(desde) == 10:
        desde = desde + "T00:00:00"
    if hasta is not None and len(hasta) == 10:
        hasta = hasta + "T23:59:59"
    return desde, hasta


# ---------------------------------------------------------------------------
# Rutas
# ---------------------------------------------------------------------------

def _dir_sensor(sensor_id: str) -> Path:
    return _RAIZ / sensor_id


def _meta_db(sensor_id: str) -> Path:
    return _dir_sensor(sensor_id) / "meta.db"


def _dir_lecturas(sensor_id: str) -> Path:
    return _dir_sensor(sensor_id) / "lecturas"


def _parquet_anio(sensor_id: str, anio: int) -> Path:
    return _dir_lecturas(sensor_id) / f"anio={anio}" / "datos.parquet"


def _dir_calc(sensor_id: str) -> Path:
    return _dir_sensor(sensor_id) / "calc"


def _parquet_calc_anio(sensor_id: str, anio: int) -> Path:
    return _dir_calc(sensor_id) / f"anio={anio}" / "datos.parquet"


# ---------------------------------------------------------------------------
# Conexion SQLite
# ---------------------------------------------------------------------------

@contextlib.contextmanager
def _conectar(sensor_id: str) -> Iterator[sqlite3.Connection]:
    """
    Context manager de conexión a meta.db.
    Abre en modo WAL; hace commit si el bloque termina sin excepción, rollback si la hay,
    y cierra la conexión en cualquier caso al salir del with.
    """
    con = sqlite3.connect(_meta_db(sensor_id))
    con.execute("PRAGMA journal_mode=WAL")
    con.row_factory = sqlite3.Row
    try:
        with con:
            yield con
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Inicializacion de esquema
# ---------------------------------------------------------------------------

_DDL = """
CREATE TABLE IF NOT EXISTS info (
    clave TEXT PRIMARY KEY,
    valor TEXT
);

CREATE TABLE IF NOT EXISTS segments (
    segment   INTEGER PRIMARY KEY,
    depth     REAL NOT NULL,
    cota_abs  REAL,
    longitud  REAL,
    nombre    TEXT
);

CREATE TABLE IF NOT EXISTS campanas (
    ts              TEXT PRIMARY KEY,
    importado_en    TEXT NOT NULL,
    config_aplicada TEXT NOT NULL,
    config_override TEXT,
    activa          INTEGER NOT NULL DEFAULT 1,
    referencia      INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS calc_estado (
    id                INTEGER PRIMARY KEY CHECK (id = 1),
    huella            TEXT    NOT NULL,
    ts_referencia     TEXT    NOT NULL,
    ts_min            TEXT    NOT NULL,
    ts_max            TEXT    NOT NULL,
    n_filas           INTEGER NOT NULL,
    generado_en       TEXT    NOT NULL,
    contorno_rev_calc INTEGER NOT NULL DEFAULT 0,
    datos_rev_calc    INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS contorno (
    ts       TEXT    NOT NULL,
    eje      TEXT    NOT NULL CHECK (eje IN ('a','b')),
    nodo     INTEGER NOT NULL,
    valor    REAL    NOT NULL,
    delta    REAL,
    origen   TEXT    NOT NULL CHECK (origen IN ('import','manual')),
    ts_modif TEXT    NOT NULL,
    PRIMARY KEY (ts, eje, nodo)
    -- Sin clave foranea a campanas: coherente con el resto del esquema.
    -- La existencia de la campana es responsabilidad del caller.
);

CREATE INDEX IF NOT EXISTS idx_campanas_ref ON campanas(referencia, activa, ts);
"""


def _migrar_nodos_a_segments(con: sqlite3.Connection) -> None:
    """Migración tolerante: renombra tabla nodos→segments y columna nodo→segment."""
    tablas = {row[0] for row in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()}
    if "nodos" in tablas and "segments" not in tablas:
        con.execute("ALTER TABLE nodos RENAME TO segments")
        logger.info("Migración: tabla 'nodos' renombrada a 'segments'")
    elif "nodos" in tablas and "segments" in tablas:
        n_nodos = con.execute("SELECT COUNT(*) FROM nodos").fetchone()[0]
        n_segs = con.execute("SELECT COUNT(*) FROM segments").fetchone()[0]
        if n_nodos > 0 and n_segs == 0:
            # DDL creó segments vacía antes de que pudiéramos renombrar — copiar y eliminar
            con.execute(
                "INSERT INTO segments (segment, depth, cota_abs, longitud) "
                "SELECT nodo, depth, cota_abs, longitud FROM nodos"
            )
            con.execute("DROP TABLE nodos")
            logger.info(
                "Migración: %d filas de 'nodos' copiadas a 'segments' vacía; "
                "tabla 'nodos' eliminada", n_nodos
            )
    # RENAME COLUMN requiere SQLite 3.25+
    import sqlite3 as _sqlite3
    ver = tuple(int(x) for x in _sqlite3.sqlite_version.split("."))
    if ver < (3, 25, 0):
        logger.error(
            "Migración nodo→segment: SQLite %s < 3.25 — RENAME COLUMN no disponible; "
            "la columna 'nodo' permanece sin renombrar.",
            _sqlite3.sqlite_version,
        )
        return
    cols = {row["name"] for row in con.execute("PRAGMA table_info(segments)").fetchall()}
    if "nodo" in cols and "segment" not in cols:
        con.execute("ALTER TABLE segments RENAME COLUMN nodo TO segment")
        logger.info("Migración: columna 'nodo' renombrada a 'segment' en segments")


def _migrar_campanas(con: sqlite3.Connection) -> None:
    """Migración tolerante: añade activa y referencia a campanas si faltan."""
    cols = {row["name"] for row in con.execute("PRAGMA table_info(campanas)").fetchall()}
    if "activa" not in cols:
        con.execute("ALTER TABLE campanas ADD COLUMN activa INTEGER NOT NULL DEFAULT 1")
        logger.info("Migración: columna 'activa' añadida a campanas")
    if "referencia" not in cols:
        con.execute("ALTER TABLE campanas ADD COLUMN referencia INTEGER NOT NULL DEFAULT 0")
        logger.info("Migración: columna 'referencia' añadida a campanas")


def _migrar_segments_nombre(con: sqlite3.Connection) -> None:
    """Migración tolerante: añade nombre a segments si falta."""
    cols = {row["name"] for row in con.execute("PRAGMA table_info(segments)").fetchall()}
    if "nombre" not in cols:
        con.execute("ALTER TABLE segments ADD COLUMN nombre TEXT")
        logger.info("Migración: columna 'nombre' añadida a segments")


def _migrar_calc_estado_contorno_rev(con: sqlite3.Connection) -> None:
    """Migración tolerante: añade contorno_rev_calc a calc_estado si falta."""
    cols = {row["name"] for row in con.execute("PRAGMA table_info(calc_estado)").fetchall()}
    if "contorno_rev_calc" not in cols:
        con.execute(
            "ALTER TABLE calc_estado ADD COLUMN contorno_rev_calc INTEGER NOT NULL DEFAULT 0"
        )
        logger.info("Migración: columna 'contorno_rev_calc' añadida a calc_estado")


def _migrar_calc_estado_datos_rev(con: sqlite3.Connection) -> None:
    """Migración tolerante: añade datos_rev_calc a calc_estado si falta (DEC-036)."""
    cols = {row["name"] for row in con.execute("PRAGMA table_info(calc_estado)").fetchall()}
    if "datos_rev_calc" not in cols:
        con.execute(
            "ALTER TABLE calc_estado ADD COLUMN datos_rev_calc INTEGER NOT NULL DEFAULT 0"
        )
        logger.info("Migración: columna 'datos_rev_calc' añadida a calc_estado")


def _normalizar_referencias_inactivas(con: sqlite3.Connection) -> None:
    """Normaliza filas con referencia=1 y activa=0 → referencia=0 (DEC-035 S4a).
    Idempotente. No toca contadores ni sello."""
    cur = con.execute("UPDATE campanas SET referencia=0 WHERE referencia=1 AND activa=0")
    if cur.rowcount:
        logger.info(
            "Normalización: %d campaña(s) con referencia=1/activa=0 corregida(s) a referencia=0",
            cur.rowcount,
        )


def _inicializar_schema(con: sqlite3.Connection) -> None:
    con.executescript(_DDL)
    _migrar_campanas(con)
    _migrar_nodos_a_segments(con)
    _migrar_segments_nombre(con)
    _migrar_calc_estado_contorno_rev(con)
    _migrar_calc_estado_datos_rev(con)
    _normalizar_referencias_inactivas(con)  # DEC-035 S4a


# ---------------------------------------------------------------------------
# API publica
# ---------------------------------------------------------------------------

def crear_sensor(sensor_id: str, info: dict, segmentos: list[dict]) -> Path:
    """
    Crea la estructura de directorios y tablas para un sensor.
    Si ya existe, actualiza info y segmentos (upsert).
    Devuelve la ruta al directorio del sensor.
    """
    dir_s = _dir_sensor(sensor_id)
    dir_s.mkdir(parents=True, exist_ok=True)
    _dir_lecturas(sensor_id).mkdir(parents=True, exist_ok=True)

    with _conectar(sensor_id) as con:
        _inicializar_schema(con)
        for clave, valor in info.items():
            v = valor if isinstance(valor, str) else json.dumps(valor, ensure_ascii=False)
            con.execute(
                "INSERT OR REPLACE INTO info (clave, valor) VALUES (?, ?)", (clave, v)
            )
        for n in segmentos:
            con.execute(
                "INSERT OR REPLACE INTO segments (segment, depth, cota_abs, longitud, nombre) "
                "VALUES (:segment, :depth, :cota_abs, :longitud, :nombre)",
                {**n, "nombre": n.get("nombre")},
            )

    logger.info("Sensor '%s' creado/actualizado en %s", sensor_id, dir_s)
    return dir_s


def guardar_lecturas(
    sensor_id: str,
    filas: list[dict],
    config_aplicada: dict,
    renormalizado_en: str | None = None,
) -> int:
    """
    Persiste filas de lecturas YA NORMALIZADAS (con dev_a y dev_b calculados).
    No calcula nada: la normalizacion es responsabilidad del llamador.

    config_aplicada: configuracion con la que se calcularon dev_a/b. Debe contener
        al menos 'formula', 'signo' y 'longitud_m'. Lanza ValueError si faltan.
    renormalizado_en: si no es None, indica que es una renormalizacion (no importacion
        original). El UPSERT no actualiza importado_en; la fecha queda como marca en
        config_aplicada.

    ts en las filas de entrada: string ISO 8601. La conversion a timestamp Arrow es interna.

    Estrategia:
      - Agrupa filas por anio del campo ts.
      - Por cada anio: lee Parquet existente (ts -> string), concatena con el grupo nuevo,
        deduplica por (ts, nodo) conservando la ultima, ordena, escribe a temporal y
        reemplaza atomicamente (os.replace).

    Devuelve el numero de filas nuevas insertadas (no las reemplazadas).
    """
    claves_obligatorias = ("formula", "signo", "longitud_m")
    faltantes = [k for k in claves_obligatorias if k not in config_aplicada]
    if faltantes:
        raise ValueError(
            f"guardar_lecturas: config_aplicada debe contener {claves_obligatorias}. "
            f"Faltan: {faltantes}"
        )

    if not filas:
        return 0

    df_nuevo = pd.DataFrame(filas)
    df_nuevo["ts"] = pd.to_datetime(df_nuevo["ts"])  # normalizar a datetime nativo
    df_nuevo["anio"] = df_nuevo["ts"].dt.year

    total_nuevas = 0
    campanas_ts: set[str] = set()

    for anio, grupo in df_nuevo.groupby("anio"):
        grupo = grupo.drop(columns=["anio"])
        path_parquet = _parquet_anio(sensor_id, int(anio))
        path_parquet.parent.mkdir(parents=True, exist_ok=True)

        if path_parquet.exists():
            df_existente = pd.read_parquet(path_parquet)  # ts llega como datetime64 nativo
            n_antes = len(df_existente)
            df_combinado = pd.concat([df_existente, grupo], ignore_index=True)
        else:
            n_antes = 0
            df_combinado = grupo.copy()

        df_combinado = (
            df_combinado
            .drop_duplicates(subset=["ts", "segment"], keep="last")
            .sort_values(["ts", "segment"])
            .reset_index(drop=True)
        )

        n_despues = len(df_combinado)
        total_nuevas += max(0, n_despues - n_antes)

        path_tmp = path_parquet.with_suffix(".tmp.parquet")
        tabla = _df_a_arrow(df_combinado)
        pq.write_table(tabla, path_tmp, compression=_COMPRESION)
        os.replace(path_tmp, path_parquet)

        logger.debug("Parquet anio=%d: %d -> %d filas", anio, n_antes, n_despues)
        ts_unicos = grupo["ts"].drop_duplicates().values.astype("datetime64[s]").astype(str)
        campanas_ts.update(ts_unicos.tolist())

    _registrar_campanas(sensor_id, campanas_ts, config_aplicada, renormalizado_en)

    if campanas_ts:
        _sello = leer_sello(sensor_id)
        if _sello and min(campanas_ts) <= _sello["ts_max"]:
            with _conectar(sensor_id) as con:
                _inicializar_schema(con)
                _incrementar_datos_rev(con)

    logger.info(
        "guardar_lecturas('%s'): %d filas nuevas de %d recibidas",
        sensor_id, total_nuevas, len(filas),
    )
    return total_nuevas


def _registrar_campanas(
    sensor_id: str,
    campanas_ts: set[str],
    config_aplicada: dict,
    renormalizado_en: str | None = None,
) -> None:
    """
    Registra o actualiza en la tabla campanas los timestamps de importacion.

    Si renormalizado_en es None (importacion original): UPSERT actualiza importado_en y
    config_aplicada pero NO toca activa ni referencia (DEC-009).
    Si renormalizado_en no es None (renormalizacion): UPSERT actualiza solo config_aplicada;
    importado_en, activa y referencia quedan intactos.
    """
    import datetime

    ahora = datetime.datetime.now().isoformat(timespec="seconds")
    config_ref = {k: v for k, v in config_aplicada.items()
                  if k in ("formula", "signo", "longitud_m", "factor_calibracion", "unidad_raw")}
    if renormalizado_en is not None:
        config_ref["renormalizado_en"] = renormalizado_en
    config_json = json.dumps(config_ref, ensure_ascii=False)

    with _conectar(sensor_id) as con:
        _inicializar_schema(con)
        if renormalizado_en is None:
            for ts in campanas_ts:
                con.execute(
                    "INSERT INTO campanas (ts, importado_en, config_aplicada) "
                    "VALUES (?, ?, ?) "
                    "ON CONFLICT(ts) DO UPDATE SET "
                    "importado_en=excluded.importado_en, "
                    "config_aplicada=excluded.config_aplicada",
                    (ts, ahora, config_json),
                )
        else:
            for ts in campanas_ts:
                con.execute(
                    "INSERT INTO campanas (ts, importado_en, config_aplicada) "
                    "VALUES (?, ?, ?) "
                    "ON CONFLICT(ts) DO UPDATE SET "
                    "config_aplicada=excluded.config_aplicada",
                    (ts, ahora, config_json),
                )


def listar_campanas(
    sensor_id: str,
    desde: str | None = None,
    hasta: str | None = None,
    limite: int | None = None,
) -> list[dict]:
    """
    Devuelve las campanas del sensor ordenadas por ts, con flags activa y referencia.
    Incluye resumen de contorno (contorno_a/b, delta_max_a/b) en una sola consulta batch.
    NO filtra por activa: es la fuente de la tabla de gestion y muestra tambien las descartadas.
    """
    if not _meta_db(sensor_id).exists():
        return []
    desde, hasta = _normalizar_rango(desde, hasta)
    sql = "SELECT ts, importado_en, activa, referencia FROM campanas"
    conditions: list[str] = []
    params: list = []
    if desde:
        conditions.append("ts >= ?")
        params.append(desde)
    if hasta:
        conditions.append("ts <= ?")
        params.append(hasta)
    if conditions:
        sql += " WHERE " + " AND ".join(conditions)
    sql += " ORDER BY ts"
    if limite is not None:
        sql += " LIMIT ?"
        params.append(limite)
    with _conectar(sensor_id) as con:
        _inicializar_schema(con)
        filas = con.execute(sql, params).fetchall()
        # Resumen de contorno en batch (sin consultas N+1)
        contorno_por_ts: dict = {}
        if filas:
            ts_vals = [f["ts"] for f in filas]
            ph = ",".join("?" * len(ts_vals))
            c_rows = con.execute(
                f"SELECT ts, eje, nodo, valor, delta FROM contorno "
                f"WHERE ts IN ({ph}) ORDER BY ts, eje, nodo",
                ts_vals,
            ).fetchall()
            for cr in c_rows:
                ts = cr["ts"]
                eje = cr["eje"]
                if ts not in contorno_por_ts:
                    contorno_por_ts[ts] = {"a": [], "b": []}
                contorno_por_ts[ts][eje].append((cr["nodo"], cr["valor"], cr["delta"]))

    def _resumen(puntos: list) -> str:
        if not puntos:
            return "—"
        puntos_ord = sorted(puntos, key=lambda x: x[0])
        return f"{puntos_ord[0][1]:.2f} | {puntos_ord[-1][1]:.2f}"

    def _delta_max(puntos: list):
        deltas = [abs(p[2]) for p in puntos if p[2] is not None]
        return round(max(deltas), 3) if deltas else None

    return [
        {
            "ts":           f["ts"],
            "importado_en": f["importado_en"],
            "activa":       bool(f["activa"]),
            "referencia":   bool(f["referencia"]),
            "contorno_a":   _resumen(contorno_por_ts.get(f["ts"], {}).get("a", [])),
            "delta_max_a":  _delta_max(contorno_por_ts.get(f["ts"], {}).get("a", [])),
            "contorno_b":   _resumen(contorno_por_ts.get(f["ts"], {}).get("b", [])),
            "delta_max_b":  _delta_max(contorno_por_ts.get(f["ts"], {}).get("b", [])),
        }
        for f in filas
    ]


def contar_campanas(
    sensor_id: str, desde: str | None = None, hasta: str | None = None
) -> int:
    """Numero de campanas en el rango. Permite aplicar topes de filas en la UI sin traer datos."""
    if not _meta_db(sensor_id).exists():
        return 0
    desde, hasta = _normalizar_rango(desde, hasta)
    sql = "SELECT COUNT(*) FROM campanas"
    conditions: list[str] = []
    params: list = []
    if desde:
        conditions.append("ts >= ?")
        params.append(desde)
    if hasta:
        conditions.append("ts <= ?")
        params.append(hasta)
    if conditions:
        sql += " WHERE " + " AND ".join(conditions)
    with _conectar(sensor_id) as con:
        _inicializar_schema(con)
        fila = con.execute(sql, params).fetchone()
    return fila[0]


def dias_con_datos(sensor_id: str, solo_activas: bool = True) -> list[str]:
    """Lista de fechas YYYY-MM-DD con al menos una campana. solo_activas=True filtra activa=1."""
    if not _meta_db(sensor_id).exists():
        return []
    sql = "SELECT DISTINCT substr(ts,1,10) AS dia FROM campanas"
    if solo_activas:
        sql += " WHERE activa=1"
    sql += " ORDER BY dia"
    with _conectar(sensor_id) as con:
        _inicializar_schema(con)
        filas = con.execute(sql).fetchall()
    return [f["dia"] for f in filas]


def campanas_del_dia(sensor_id: str, dia: str, solo_activas: bool = True) -> list[str]:
    """
    Timestamps completos de las campanas del dia dado (YYYY-MM-DD).
    Usa comparacion de rango, no LIKE: ts >= 'YYYY-MM-DDT00:00:00' AND ts <= 'YYYY-MM-DDT23:59:59'.
    """
    if not _meta_db(sensor_id).exists():
        return []
    desde = dia + "T00:00:00"
    hasta = dia + "T23:59:59"
    sql = "SELECT ts FROM campanas WHERE ts >= ? AND ts <= ?"
    params: list = [desde, hasta]
    if solo_activas:
        sql += " AND activa=1"
    sql += " ORDER BY ts"
    with _conectar(sensor_id) as con:
        _inicializar_schema(con)
        filas = con.execute(sql, params).fetchall()
    return [f["ts"] for f in filas]


def marcar_campanas(sensor_id: str, ts_list: list[str], activa: bool) -> int:
    """
    Marca las campañas indicadas como activas (activa=True) o inactivas (activa=False).
    Incrementa datos_rev si al menos un flag cambia realmente (DEC-036).
    Devuelve el número de filas afectadas.
    """
    if not ts_list:
        return 0
    valor = 1 if activa else 0
    placeholders = ",".join("?" * len(ts_list))
    with _conectar(sensor_id) as con:
        _inicializar_schema(con)
        if not activa:  # guard DEC-035 S4a: no desactivar campañas de referencia
            filas_ref = con.execute(
                f"SELECT ts FROM campanas WHERE referencia=1 AND ts IN ({placeholders})",
                list(ts_list),
            ).fetchall()
            if filas_ref:
                ts_refs = [f["ts"] for f in filas_ref]
                raise ValueError(
                    f"No se puede desactivar una campaña de referencia de cálculo: {ts_refs}. "
                    "Quite la referencia antes de desactivar."
                )
        n_cambian = con.execute(
            f"SELECT COUNT(*) AS n FROM campanas WHERE ts IN ({placeholders}) AND activa != ?",
            list(ts_list) + [valor],
        ).fetchone()["n"]
        cur = con.execute(
            f"UPDATE campanas SET activa=? WHERE ts IN ({placeholders})",
            [valor] + list(ts_list),
        )
        if n_cambian > 0:
            _incrementar_datos_rev(con)
        return cur.rowcount


def aplicar_cambios_campanas(
    sensor_id: str,
    activa: dict[str, bool] | None = None,
    referencia: dict[str, bool] | None = None,
) -> dict:
    """
    Aplica cambios de flags activa y referencia en una sola transacción (DEC-035 S4a).

    Orden de operaciones:
      1. Quitar referencias (referencia[ts] = False)
      2. Aplicar activa
      3. Poner referencias (referencia[ts] = True), forzando activa=1

    Reglas:
    - Todo ts en activa o referencia debe existir en campanas; si no → ValueError + rollback.
    - Poner una referencia fuerza activa=1 en esa campaña.
    - Al final, si alguna fila queda con referencia=1 y activa=0 → ValueError + rollback.
    - datos_rev se incrementa como máximo una vez si algún flag activa cambia realmente.

    Devuelve: {"activa_cambiadas": int, "refs_puestas": int, "refs_quitadas": int}
    """
    activa = activa or {}
    referencia = referencia or {}
    if not activa and not referencia:
        return {"activa_cambiadas": 0, "refs_puestas": 0, "refs_quitadas": 0}

    todos_ts = sorted(set(activa) | set(referencia))
    ph = ",".join("?" * len(todos_ts))

    with _conectar(sensor_id) as con:
        _inicializar_schema(con)

        # Validar existencia de todos los ts
        ts_exist = {f["ts"] for f in con.execute(
            f"SELECT ts FROM campanas WHERE ts IN ({ph})", todos_ts
        ).fetchall()}
        faltantes = set(todos_ts) - ts_exist
        if faltantes:
            raise ValueError(
                f"Campañas no encontradas en '{sensor_id}': {sorted(faltantes)}"
            )

        # Estado activa antes (para contar cambios reales)
        estado_antes = {f["ts"]: f["activa"] for f in con.execute(
            f"SELECT ts, activa FROM campanas WHERE ts IN ({ph})", todos_ts
        ).fetchall()}

        # Paso 1: quitar referencias
        ts_quitar = [ts for ts, v in referencia.items() if not v]
        if ts_quitar:
            ph2 = ",".join("?" * len(ts_quitar))
            con.execute(f"UPDATE campanas SET referencia=0 WHERE ts IN ({ph2})", ts_quitar)

        # Paso 2: aplicar activa
        ts_on = [ts for ts, v in activa.items() if v]
        ts_off = [ts for ts, v in activa.items() if not v]
        if ts_on:
            ph3 = ",".join("?" * len(ts_on))
            con.execute(f"UPDATE campanas SET activa=1 WHERE ts IN ({ph3})", ts_on)
        if ts_off:
            ph4 = ",".join("?" * len(ts_off))
            con.execute(f"UPDATE campanas SET activa=0 WHERE ts IN ({ph4})", ts_off)

        # Paso 3: poner referencias, forzando activa=1
        ts_poner = [ts for ts, v in referencia.items() if v]
        if ts_poner:
            ph5 = ",".join("?" * len(ts_poner))
            con.execute(f"UPDATE campanas SET referencia=1, activa=1 WHERE ts IN ({ph5})", ts_poner)

        # Invariante: no debe quedar referencia=1 y activa=0 en todo el sensor
        fila_inv = con.execute(
            "SELECT ts FROM campanas WHERE referencia=1 AND activa=0 LIMIT 1"
        ).fetchone()
        if fila_inv:
            raise ValueError(
                f"Invariante roto: campaña '{fila_inv['ts']}' quedaría con referencia=1 "
                "y activa=0. No se aplicaron cambios."
            )

        # Contar cambios reales de activa para datos_rev
        estado_despues = {f["ts"]: f["activa"] for f in con.execute(
            f"SELECT ts, activa FROM campanas WHERE ts IN ({ph})", todos_ts
        ).fetchall()}
        n_activa_cambiadas = sum(
            1 for ts in todos_ts
            if estado_antes.get(ts) != estado_despues.get(ts)
        )
        if n_activa_cambiadas > 0:
            _incrementar_datos_rev(con)

        refs_puestas = len(ts_poner)
        refs_quitadas = len(ts_quitar)

    return {
        "activa_cambiadas": n_activa_cambiadas,
        "refs_puestas": refs_puestas,
        "refs_quitadas": refs_quitadas,
    }


def referencias(sensor_id: str) -> list[str]:
    """Devuelve ts con referencia=1 y activa=1, ordenados."""
    if not _meta_db(sensor_id).exists():
        return []
    with _conectar(sensor_id) as con:
        _inicializar_schema(con)
        filas = con.execute(
            "SELECT ts FROM campanas WHERE referencia=1 AND activa=1 ORDER BY ts"
        ).fetchall()
    return [f["ts"] for f in filas]


def listar_sensores() -> list[str]:
    """Devuelve los IDs de todos los sensores con directorio en ipi_data/."""
    if not _RAIZ.exists():
        return []
    return sorted(
        p.name for p in _RAIZ.iterdir()
        if p.is_dir() and (_meta_db(p.name)).exists()
    )


def actualizar_info(sensor_id: str, cambios: dict) -> None:
    """
    Actualiza claves de la tabla info.
    Lista blanca: nom_sensor, signo_a/b, formula, factor_calibracion, longitud_m,
    sentido_calculo, arrastre_max_horas, politica_relleno, trabajo_pendiente.
    valor=None elimina la clave (DELETE FROM info WHERE clave=?).
    Lanza ValueError si se intenta modificar una clave no permitida o si
    politica_relleno no es "interpolar" ni "recto".
    """
    _LISTA_BLANCA = {
        "nom_sensor", "signo_a", "signo_b", "formula",
        "factor_calibracion", "longitud_m", "sentido_calculo",
        "arrastre_max_horas", "trabajo_pendiente", "contorno_defecto",
        "politica_relleno",
    }
    invalidas = set(cambios) - _LISTA_BLANCA
    if invalidas:
        raise ValueError(
            f"actualizar_info: claves no permitidas {sorted(invalidas)}. "
            f"Permitidas: {sorted(_LISTA_BLANCA)}"
        )
    if "politica_relleno" in cambios:
        valor_pol = cambios["politica_relleno"]
        if valor_pol is not None and valor_pol not in ("interpolar", "recto"):
            raise ValueError(
                f"actualizar_info: politica_relleno debe ser 'interpolar' o 'recto'; "
                f"recibido: {valor_pol!r}"
            )
    if not cambios:
        return
    with _conectar(sensor_id) as con:
        _inicializar_schema(con)
        for clave, valor in cambios.items():
            if valor is None:
                con.execute("DELETE FROM info WHERE clave = ?", (clave,))
            else:
                v = valor if isinstance(valor, str) else json.dumps(valor, ensure_ascii=False)
                con.execute(
                    "INSERT OR REPLACE INTO info (clave, valor) VALUES (?, ?)",
                    (clave, v),
                )
        con.commit()


def actualizar_config_importador(sensor_id: str, cambios: dict) -> dict:
    """
    Actualiza subclaves editables de config_importador.
    Lista blanca: {"min_sensores_campana"}.
    Las claves origen, conexion, sensores y columnas_orden son inmutables.
    Lanza ValueError si se intenta modificar una clave no permitida o si
    min_sensores_campana no es un entero en [1, num_segmentos].
    Devuelve el config_importador resultante.
    """
    _LISTA_BLANCA_CI = {"min_sensores_campana"}
    invalidas = set(cambios) - _LISTA_BLANCA_CI
    if invalidas:
        raise ValueError(
            f"actualizar_config_importador: claves no permitidas {sorted(invalidas)}. "
            f"Editables: {sorted(_LISTA_BLANCA_CI)}"
        )
    if not cambios:
        ci = info_sensor(sensor_id).get("config_importador") or {}
        return ci if isinstance(ci, dict) else {}

    if "min_sensores_campana" in cambios:
        valor = cambios["min_sensores_campana"]
        num_segs = len(segmentos_sensor(sensor_id))
        if not isinstance(valor, int) or not (1 <= valor <= num_segs):
            raise ValueError(
                f"min_sensores_campana debe ser un entero entre 1 y {num_segs} "
                f"(sensor '{sensor_id}' tiene {num_segs} segmentos); recibido: {valor!r}"
            )

    with _conectar(sensor_id) as con:
        _inicializar_schema(con)
        fila = con.execute(
            "SELECT valor FROM info WHERE clave = ?", ("config_importador",)
        ).fetchone()
        ci_actual: dict = {}
        if fila is not None:
            try:
                ci_actual = json.loads(fila["valor"])
                if not isinstance(ci_actual, dict):
                    ci_actual = {}
            except (json.JSONDecodeError, TypeError):
                ci_actual = {}
        ci_nuevo = {**ci_actual, **cambios}
        con.execute(
            "INSERT OR REPLACE INTO info (clave, valor) VALUES (?, ?)",
            ("config_importador", json.dumps(ci_nuevo, ensure_ascii=False)),
        )
        con.commit()
    return ci_nuevo


def actualizar_longitud(sensor_id: str, longitud_m: float) -> None:
    """
    Actualiza la longitud de todos los segmentos y recalcula su depth.
    depth = segment * longitud_m (extremo superior del segmento, 0-based).
    """
    with _conectar(sensor_id) as con:
        _inicializar_schema(con)
        con.execute(
            "UPDATE segments SET longitud = ?, depth = segment * ?",
            (longitud_m, longitud_m),
        )
        con.commit()


def info_sensor(sensor_id: str) -> dict:
    """Devuelve el diccionario de metadatos (tabla info) del sensor."""
    with _conectar(sensor_id) as con:
        _inicializar_schema(con)
        filas = con.execute("SELECT clave, valor FROM info").fetchall()
    resultado = {}
    for f in filas:
        try:
            resultado[f["clave"]] = json.loads(f["valor"])
        except (json.JSONDecodeError, TypeError):
            resultado[f["clave"]] = f["valor"]
    return resultado


def segmentos_sensor(sensor_id: str) -> list[dict]:
    """Devuelve la lista de segmentos del sensor ordenada por indice."""
    with _conectar(sensor_id) as con:
        _inicializar_schema(con)
        filas = con.execute(
            "SELECT segment, depth, cota_abs, longitud, nombre FROM segments ORDER BY segment"
        ).fetchall()
    return [dict(f) for f in filas]


def _timestamps_disponibles_parquet(
    sensor_id: str, desde: str | None = None, hasta: str | None = None
) -> list[str]:
    """
    Implementacion historica por escaneo de Parquet. Se conserva SOLO como linea base de
    medicion y como verificador de consistencia frente a la tabla campanas. No es API publica
    ni debe usarse en callbacks.
    """
    dir_l = _dir_lecturas(sensor_id)
    if not dir_l.exists():
        return []

    frames = []
    for particion in sorted(dir_l.iterdir()):
        p = particion / "datos.parquet"
        if not p.exists():
            continue
        df = pd.read_parquet(p, columns=["ts"])
        frames.append(df)

    if not frames:
        return []

    ts_dt = pd.concat(frames)["ts"].drop_duplicates().sort_values()
    ts_s = pd.Series(ts_dt.values.astype("datetime64[s]").astype(str))
    if desde:
        ts_s = ts_s[ts_s >= desde]
    if hasta:
        ts_s = ts_s[ts_s <= hasta]
    return ts_s.tolist()


def timestamps_disponibles(
    sensor_id: str,
    desde: str | None = None,
    hasta: str | None = None,
    solo_activas: bool = False,
) -> list[str]:
    """
    Devuelve lista de timestamps de campanas registradas en SQLite.
    solo_activas=True filtra solo las campanas con activa=1; default False preserva semantica anterior.
    Si meta.db no existe, devuelve [].
    """
    if not _meta_db(sensor_id).exists():
        return []
    desde, hasta = _normalizar_rango(desde, hasta)
    sql = "SELECT ts FROM campanas"
    conditions: list[str] = []
    params: list = []
    if desde:
        conditions.append("ts >= ?")
        params.append(desde)
    if hasta:
        conditions.append("ts <= ?")
        params.append(hasta)
    if solo_activas:
        conditions.append("activa=1")
    if conditions:
        sql += " WHERE " + " AND ".join(conditions)
    sql += " ORDER BY ts"
    with _conectar(sensor_id) as con:
        _inicializar_schema(con)
        filas = con.execute(sql, params).fetchall()
    return [f["ts"] for f in filas]


def perfil(sensor_id: str, ts: str) -> list[dict]:
    """
    Devuelve todas las filas de un timestamp concreto (un perfil completo).
    Filtro pushdown de pyarrow: solo lee las filas del ts pedido.
    ts parametro: string ISO 8601. ts en los dicts devueltos: string ISO 8601.
    Columnas: todas (nodo, raw_a, raw_b, dev_a, dev_b, temp, ts).
    """
    anio = int(ts[:4])
    path_p = _parquet_anio(sensor_id, anio)
    if not path_p.exists():
        return []

    filtros = [("ts", "==", pd.Timestamp(ts))]
    tabla = pq.read_table(path_p, filters=filtros)
    df = _parquet_ts_a_str(tabla.to_pandas()).sort_values("segment")
    return _nan_a_none(df)


def serie(
    sensor_id: str,
    segmentos: list[int],
    desde: str | None = None,
    hasta: str | None = None,
) -> dict[int, list[dict]]:
    """
    Devuelve series temporales de los segmentos solicitados en el rango dado.
    Solo lee los Parquets de los anios del rango.
    ts en los dicts devueltos: string ISO 8601.
    Columnas: todas (ts, segment, raw_a, raw_b, dev_a, dev_b, temp).
    """
    dir_l = _dir_lecturas(sensor_id)
    if not dir_l.exists():
        return {n: [] for n in segmentos}

    anio_desde = int(desde[:4]) if desde else None
    anio_hasta = int(hasta[:4]) if hasta else None

    filtros = [("segment", "in", segmentos)]
    if desde:
        filtros.append(("ts", ">=", pd.Timestamp(desde)))
    if hasta:
        filtros.append(("ts", "<=", pd.Timestamp(hasta)))

    frames = []
    for particion in sorted(dir_l.iterdir()):
        if not particion.is_dir():
            continue
        try:
            anio = int(particion.name.split("=")[1])
        except (IndexError, ValueError):
            continue
        if anio_desde and anio < anio_desde:
            continue
        if anio_hasta and anio > anio_hasta:
            continue
        p = particion / "datos.parquet"
        if p.exists():
            tabla = pq.read_table(p, filters=filtros)
            frames.append(_parquet_ts_a_str(tabla.to_pandas()))

    if not frames:
        return {n: [] for n in segmentos}

    df = pd.concat(frames).sort_values(["segment", "ts"])
    resultado: dict[int, list[dict]] = {}
    for segment in segmentos:
        sub = df[df["segment"] == segment]
        resultado[segment] = _nan_a_none(sub)
    return resultado


def rango_fechas(sensor_id: str) -> tuple[str, str]:
    """Devuelve (ts_min, ts_max) segun la tabla campanas de SQLite. No abre ningun Parquet."""
    if not _meta_db(sensor_id).exists():
        return ("", "")
    with _conectar(sensor_id) as con:
        _inicializar_schema(con)
        fila = con.execute("SELECT MIN(ts), MAX(ts) FROM campanas").fetchone()
    if fila is None or fila[0] is None:
        return ("", "")
    return (fila[0], fila[1])


def config_normalizacion(sensor_id: str, ts: str | None = None) -> dict:
    """
    Devuelve la configuracion de normalizacion activa.
    Si ts es None: config por defecto almacenada en info.
    Si ts tiene valor: config de la campana (con override si existe), o defecto.
    """
    info = info_sensor(sensor_id)
    _signo = info.get("signo", 1)
    config_defecto = {
        "formula": info.get("formula", "seno_grados"),
        "signo": _signo,
        "signo_a": info.get("signo_a", _signo),
        "signo_b": info.get("signo_b", _signo),
        "longitud_m": info.get("longitud_m", 1.0),
        "factor_calibracion": info.get("factor_calibracion"),
        "unidad_raw": info.get("unidad_raw", "deg"),
    }

    if ts is None:
        return config_defecto

    with _conectar(sensor_id) as con:
        _inicializar_schema(con)
        fila = con.execute(
            "SELECT config_aplicada, config_override FROM campanas WHERE ts = ?", (ts,)
        ).fetchone()

    if fila is None:
        return config_defecto

    override = fila["config_override"]
    if override:
        try:
            return json.loads(override)
        except (json.JSONDecodeError, TypeError):
            pass

    try:
        parsed = json.loads(fila["config_aplicada"])
        if isinstance(parsed, dict) and "formula" in parsed:
            return parsed
    except (json.JSONDecodeError, TypeError):
        pass
    return config_defecto


def config_calculo(sensor_id: str) -> dict:
    """
    Devuelve la configuracion del nivel calc (incremento y acumulacion de desplazamientos).
    Distinta de config_normalizacion (nivel dev): esta rige como se acumulan los desplazamientos.
    Tolerante a claves ausentes: sensores dados de alta antes de Fase 3.3a no tienen arrastre_max_horas.
    """
    info = info_sensor(sensor_id)
    return {
        "sentido_calculo": info.get("sentido_calculo", "inicio-fin"),
        "biaxial": bool(info.get("biaxial", 0)),
        "arrastre_max_horas": float(info.get("arrastre_max_horas", 24.0)),
        "politica_relleno": str(info.get("politica_relleno") or "interpolar"),
    }


def ultimos_valores_antes(
    sensor_id: str,
    ts: str,
    segmentos: list[int],
    max_horas: float,
    ts_desde: str | None = None,
) -> dict[int, dict]:
    """
    Para cada segmento de `segmentos`, busca la lectura mas reciente estrictamente anterior a `ts`
    y no anterior a `ts - max_horas` cuyo dev_a no sea NULL.
    ts_desde: límite inferior inclusivo de la ventana; por defecto sin límite adicional.
    Devuelve {segment: {"ts": str, "dev_a": float, "dev_b": float | None}}, omitiendo segmentos sin candidato.
    Lee todas las particiones de anio que el intervalo abarque (el retroceso puede cruzar el 1 de enero).
    Usa filtro pushdown de pyarrow sobre ts y segment, y lee solo las columnas ts, segment, dev_a, dev_b.
    Es una consulta de datos, sin politica: no decide que es un hueco, solo responde que habia antes.
    """
    if not segmentos:
        return {}

    import datetime as _dt

    ts_obj = _dt.datetime.fromisoformat(ts)
    ts_lower = ts_obj - _dt.timedelta(hours=max_horas)
    if ts_desde is not None:
        ts_desde_obj = _dt.datetime.fromisoformat(ts_desde)
        if ts_desde_obj > ts_lower:
            ts_lower = ts_desde_obj
    anios = list(range(ts_lower.year, ts_obj.year + 1))

    filtros = [
        ("ts", ">=", pd.Timestamp(ts_lower)),
        ("ts", "<", pd.Timestamp(ts_obj)),
        ("segment", "in", list(segmentos)),
    ]

    frames = []
    for anio in anios:
        path_p = _parquet_anio(sensor_id, anio)
        if path_p.exists():
            tabla = pq.read_table(
                path_p,
                columns=["ts", "segment", "dev_a", "dev_b"],
                filters=filtros,
            )
            if tabla.num_rows > 0:
                frames.append(_parquet_ts_a_str(tabla.to_pandas()))

    if not frames:
        return {}

    df = pd.concat(frames, ignore_index=True).sort_values("ts")
    df = df[df["dev_a"].notna()]  # NULL en dev_a = segmento sin medida, no es candidato de arrastre

    # Excluir campanas inactivas: activa=0 no puede ser origen de arrastre (Fase 5.a)
    if not df.empty:
        with _conectar(sensor_id) as con:
            _inicializar_schema(con)
            activas = {
                row["ts"] for row in con.execute(
                    "SELECT ts FROM campanas WHERE ts >= ? AND ts < ? AND activa=1",
                    (ts_lower.strftime(_FMT_TS), ts),
                ).fetchall()
            }
        df = df[df["ts"].isin(activas)]

    resultado: dict[int, dict] = {}
    for segment in segmentos:
        sub = df[df["segment"] == segment]
        if sub.empty:
            continue
        ultima = sub.iloc[-1]
        dev_b_val = ultima["dev_b"]
        resultado[int(segment)] = {
            "ts": ultima["ts"],
            "dev_a": float(ultima["dev_a"]),
            "dev_b": float(dev_b_val) if pd.notna(dev_b_val) else None,
        }

    logger.debug(
        "ultimos_valores_antes('%s', %s): %d/%d segmentos con historico en ventana de %.1f h",
        sensor_id, ts, len(resultado), len(segmentos), max_horas,
    )
    return resultado


def segmentos_reportados_por_campana(
    sensor_id: str,
    ts_list: list[str],
) -> dict[str, int]:
    """
    Para cada ts en ts_list, cuenta los segmentos distintos cuyo dev_a no sea NULL.
    Lee el Parquet en batch (filtro de rango ts_min..ts_max) para minimizar I/O.
    Devuelve {ts: n_segmentos_reportados}; un ts sin ninguna fila no aparece en el dict.
    Un segmento con dev_a NULL se considera no reportado (hueco real, no medida de valor cero).
    Uso tipico: determinar si una campana es completa comparando con info_sensor["num_nodos"].
    Los anios consultados se derivan del rango de ts_list; se abren solo los Parquets necesarios.
    """
    if not ts_list:
        return {}

    ts_set = set(ts_list)
    ts_sorted = sorted(ts_set)
    ts_min, ts_max = ts_sorted[0], ts_sorted[-1]
    anios = sorted({int(ts[:4]) for ts in ts_sorted})

    filtros = [
        ("ts", ">=", pd.Timestamp(ts_min)),
        ("ts", "<=", pd.Timestamp(ts_max)),
    ]

    frames = []
    for anio in anios:
        path_p = _parquet_anio(sensor_id, anio)
        if path_p.exists():
            tabla = pq.read_table(path_p, columns=["ts", "segment", "dev_a"], filters=filtros)
            if tabla.num_rows > 0:
                df_pq = tabla.to_pandas()
                df_pq["ts"] = df_pq["ts"].values.astype("datetime64[s]").astype(str)
                frames.append(df_pq)

    if not frames:
        return {}

    df = pd.concat(frames, ignore_index=True)
    df = df[df["ts"].isin(ts_set) & df["dev_a"].notna()]
    return df.groupby("ts")["segment"].nunique().to_dict()


def leer_crudo(
    sensor_id: str,
    desde: str | None = None,
    hasta: str | None = None,
) -> list[dict]:
    """
    Devuelve todas las filas crudas (con raw_a y raw_b) en el rango dado.
    Utilizado por renormalizar.py para recalcular dev sin volver a importar.
    ts en los dicts devueltos: string ISO 8601.
    """
    dir_l = _dir_lecturas(sensor_id)
    if not dir_l.exists():
        return []

    anio_desde = int(desde[:4]) if desde else None
    anio_hasta = int(hasta[:4]) if hasta else None

    filtros = []
    if desde:
        filtros.append(("ts", ">=", pd.Timestamp(desde)))
    if hasta:
        filtros.append(("ts", "<=", pd.Timestamp(hasta)))

    frames = []
    for particion in sorted(dir_l.iterdir()):
        if not particion.is_dir():
            continue
        try:
            anio = int(particion.name.split("=")[1])
        except (IndexError, ValueError):
            continue
        if anio_desde and anio < anio_desde:
            continue
        if anio_hasta and anio > anio_hasta:
            continue
        p = particion / "datos.parquet"
        if p.exists():
            tabla = pq.read_table(p, filters=filtros if filtros else None)
            frames.append(_parquet_ts_a_str(tabla.to_pandas()))

    if not frames:
        return []

    df = pd.concat(frames).sort_values(["ts", "segment"])
    return _nan_a_none(df)


def matriz_dev(
    sensor_id: str,
    desde: str,
    hasta: str,
    lookback_horas: float,
) -> dict:
    """
    Lee dev_a y dev_b para el rango ampliado [desde - lookback_horas, hasta].

    El rango ampliado incluye datos anteriores a desde para que funciones_ipi.calcular_serie
    pueda aplicar F7 (arrastre temporal) a campanas al inicio del rango de salida.

    Devuelve:
      {
        "ts":    list[str],        # todos los ts en el rango ampliado, ISO 8601, ordenados
        "dev_a": pd.DataFrame,     # index=ts (datetime64), columns=nodo (int), values=float/NaN
        "dev_b": pd.DataFrame,     # idem
      }

    NaN donde no hay valor (NULL en Parquet o nodo ausente en una campana).
    Sin calculo ni filtro por activa o referencia: la campana referencia y el recorte
    a ts activos son responsabilidad del llamador.
    """
    ts_desde_obj = _dt.datetime.fromisoformat(desde) - _dt.timedelta(hours=lookback_horas)
    desde_ampliado = ts_desde_obj.strftime(_FMT_TS)

    anio_desde = int(desde_ampliado[:4])
    anio_hasta = int(hasta[:4])

    filtros = [
        ("ts", ">=", pd.Timestamp(desde_ampliado)),
        ("ts", "<=", pd.Timestamp(hasta)),
    ]

    dir_l = _dir_lecturas(sensor_id)
    if not dir_l.exists():
        return {"ts": [], "dev_a": pd.DataFrame(), "dev_b": pd.DataFrame()}

    frames = []
    for anio in range(anio_desde, anio_hasta + 1):
        path_p = _parquet_anio(sensor_id, anio)
        if path_p.exists():
            tabla = pq.read_table(
                path_p,
                columns=["ts", "segment", "dev_a", "dev_b"],
                filters=filtros,
            )
            if tabla.num_rows > 0:
                frames.append(tabla.to_pandas())

    if not frames:
        return {"ts": [], "dev_a": pd.DataFrame(), "dev_b": pd.DataFrame()}

    df = pd.concat(frames, ignore_index=True)
    df["ts"] = pd.to_datetime(df["ts"])

    n_ts = df["ts"].nunique()
    n_segments = df["segment"].nunique()

    if len(df) == n_ts * n_segments:
        # Matriz completa: los Parquet se escriben ordenados por (ts, segment);
        # el concat por año preserva el orden monotono. Reshape es ~10x más rápido que pivot.
        segments = np.sort(df["segment"].unique()).astype(int)
        ts_vals = df["ts"].values[::n_segments]
        dev_a = pd.DataFrame(
            df["dev_a"].values.reshape(n_ts, n_segments).astype("float64"),
            index=ts_vals, columns=segments,
        )
        dev_b = pd.DataFrame(
            df["dev_b"].values.reshape(n_ts, n_segments).astype("float64"),
            index=ts_vals, columns=segments,
        )
    else:
        df = df.sort_values(["ts", "segment"])
        dev_a = df.pivot(index="ts", columns="segment", values="dev_a")
        dev_b = df.pivot(index="ts", columns="segment", values="dev_b")
        dev_a.columns.name = None
        dev_b.columns.name = None

    # numpy strftime: ~17x más rápido que bucle Python sobre datetime objects
    ts_list = dev_a.index.values.astype("datetime64[s]").astype(str).tolist()

    logger.debug(
        "matriz_dev('%s'): %d ts × %d segmentos (lookback=%.0f h)",
        sensor_id, len(ts_list), len(dev_a.columns), lookback_horas,
    )
    return {"ts": ts_list, "dev_a": dev_a, "dev_b": dev_b}


def leer_sello(sensor_id: str) -> dict | None:
    """
    Lee el sello de procedencia del calc almacenado.

    Devuelve dict con claves (huella, ts_referencia, ts_min, ts_max, n_filas, generado_en)
    o None si no hay sello o el sensor no existe.
    """
    if not _meta_db(sensor_id).exists():
        return None
    try:
        with _conectar(sensor_id) as con:
            _inicializar_schema(con)
            fila = con.execute("SELECT * FROM calc_estado WHERE id = 1").fetchone()
            return dict(fila) if fila else None
    except Exception:
        return None


def escribir_sello(
    sensor_id: str,
    huella: str,
    ts_referencia: str,
    ts_min: str,
    ts_max: str,
    n_filas: int,
    contorno_rev_calc: int,
    datos_rev_calc: int,
) -> None:
    """Inserta o reemplaza el sello de procedencia del calc."""
    generado_en = _dt.datetime.now().strftime(_FMT_TS)
    with _conectar(sensor_id) as con:
        _inicializar_schema(con)
        con.execute(
            """
            INSERT INTO calc_estado
                (id, huella, ts_referencia, ts_min, ts_max, n_filas, generado_en,
                 contorno_rev_calc, datos_rev_calc)
            VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                huella            = excluded.huella,
                ts_referencia     = excluded.ts_referencia,
                ts_min            = excluded.ts_min,
                ts_max            = excluded.ts_max,
                n_filas           = excluded.n_filas,
                generado_en       = excluded.generado_en,
                contorno_rev_calc = excluded.contorno_rev_calc,
                datos_rev_calc    = excluded.datos_rev_calc
            """,
            (huella, ts_referencia, ts_min, ts_max, n_filas, generado_en,
             contorno_rev_calc, datos_rev_calc),
        )
        con.commit()


def invalidar_sello(sensor_id: str) -> None:
    """Elimina el sello; la próxima lectura del calc deberá regenerarlo."""
    if not _meta_db(sensor_id).exists():
        return
    try:
        with _conectar(sensor_id) as con:
            _inicializar_schema(con)
            con.execute("DELETE FROM calc_estado WHERE id = 1")
            con.commit()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Contorno de condiciones de contorno (F11-S3)
# ---------------------------------------------------------------------------

def _incrementar_contorno_rev(con: sqlite3.Connection) -> None:
    """Incrementa info.contorno_rev dentro de la transacción activa. Crea el contador si no existe."""
    con.execute(
        "INSERT INTO info (clave, valor) VALUES ('contorno_rev', '1') "
        "ON CONFLICT(clave) DO UPDATE SET valor = CAST(valor AS INTEGER) + 1"
    )


def _incrementar_datos_rev(con: sqlite3.Connection) -> None:
    """Incrementa info.datos_rev dentro de la transacción activa. Crea el contador si no existe."""
    con.execute(
        "INSERT INTO info (clave, valor) VALUES ('datos_rev', '1') "
        "ON CONFLICT(clave) DO UPDATE SET valor = CAST(valor AS INTEGER) + 1"
    )


def leer_contorno(sensor_id: str) -> dict:
    """
    Devuelve todos los contornos del sensor: {ts: {"a": [(nodo, valor), ...], "b": [...]}}.
    Dict vacío si no hay contorno. Tuplas ordenadas por nodo.
    """
    with _conectar(sensor_id) as con:
        _inicializar_schema(con)
        filas = con.execute(
            "SELECT ts, eje, nodo, valor FROM contorno ORDER BY ts, eje, nodo"
        ).fetchall()
    resultado: dict = {}
    for f in filas:
        ts, eje, nodo, valor = f["ts"], f["eje"], f["nodo"], f["valor"]
        if ts not in resultado:
            resultado[ts] = {"a": [], "b": []}
        resultado[ts][eje].append((nodo, valor))
    return resultado


def contorno_campana(sensor_id: str, ts: str) -> dict:
    """
    Devuelve el contorno de una campaña: {"a": [(nodo, valor), ...], "b": [...]}.
    Ejes vacíos si no hay puntos. Tuplas ordenadas por nodo.
    """
    with _conectar(sensor_id) as con:
        _inicializar_schema(con)
        filas = con.execute(
            "SELECT eje, nodo, valor FROM contorno WHERE ts=? ORDER BY eje, nodo",
            (ts,),
        ).fetchall()
    resultado: dict = {"a": [], "b": []}
    for f in filas:
        resultado[f["eje"]].append((f["nodo"], f["valor"]))
    return resultado


def _validar_puntos_contorno(puntos: list, n_nodos: int) -> None:
    """Validación de puntos de contorno (lista no vacía, nodos en rango, valores finitos, sin duplicados)."""
    if not puntos:
        raise ValueError("contorno: la lista de puntos de control está vacía")
    nodos: list[int] = []
    for i, (nodo, valor) in enumerate(puntos):
        if not isinstance(nodo, int) or not (0 <= nodo <= n_nodos):
            raise ValueError(f"contorno: nodo {nodo!r} en posición {i} no es un entero en [0, {n_nodos}]")
        if not math.isfinite(float(valor)):
            raise ValueError(f"contorno: valor {valor!r} en posición {i} (nodo {nodo}) no es finito")
        nodos.append(nodo)
    if len(nodos) != len(set(nodos)):
        dup = [n for n in set(nodos) if nodos.count(n) > 1]
        raise ValueError(f"contorno: nodos duplicados: {dup}")


def sustituir_contorno(
    sensor_id: str, ts: str, eje: str, puntos: list[tuple[int, float]], origen: str = "manual"
) -> None:
    """
    Reemplaza todos los puntos del (ts, eje). Actualiza contorno_modif_max.
    Valida los puntos (lista no vacía, nodos en rango, valores finitos, sin duplicados).
    Rechaza eje='b' en sensores uniaxiales (biaxial=False en config_calculo).
    origen: 'manual' (UI) o 'import' (importación masiva).
    contorno_rev solo se incrementa si el ts ya está cubierto por el calc (ts ≤ sello.ts_max);
    sin sello, no se incrementa porque el próximo ampliar/regenerar leerá el contorno fresco.
    """
    if origen not in ("manual", "import"):
        raise ValueError(
            f"sustituir_contorno: origen debe ser 'manual' o 'import'; recibido: {origen!r}"
        )
    n_nodos = len(segmentos_sensor(sensor_id))
    _validar_puntos_contorno(puntos, n_nodos)
    if eje == "b":
        cfg = config_calculo(sensor_id)
        if not cfg.get("biaxial", False):
            raise ValueError(
                f"sustituir_contorno: sensor '{sensor_id}' es uniaxial; eje 'b' no permitido"
            )
    ts_modif = _dt.datetime.now().strftime(_FMT_TS)
    with _conectar(sensor_id) as con:
        _inicializar_schema(con)
        con.execute("DELETE FROM contorno WHERE ts=? AND eje=?", (ts, eje))
        for nodo, valor in puntos:
            con.execute(
                "INSERT INTO contorno (ts, eje, nodo, valor, delta, origen, ts_modif) "
                "VALUES (?, ?, ?, ?, NULL, ?, ?)",
                (ts, eje, int(nodo), float(valor), origen, ts_modif),
            )
        # Solo marcar calc como desactualizado si el ts ya fue calculado
        sello_fila = con.execute("SELECT ts_max FROM calc_estado WHERE id=1").fetchone()
        if sello_fila and ts <= sello_fila["ts_max"]:
            _incrementar_contorno_rev(con)
        con.commit()


def borrar_contorno(
    sensor_id: str, ts: str | None = None, eje: str | None = None
) -> None:
    """
    Borra filas de contorno y actualiza contorno_modif_max.
    ts=None → borra toda la tabla.
    eje=None (con ts dado) → borra ambos ejes del ts.
    contorno_rev solo se incrementa si algún ts afectado es ≤ sello.ts_max.
    """
    with _conectar(sensor_id) as con:
        _inicializar_schema(con)
        # Decidir si hay que invalidar el calc (verificar antes de borrar)
        sello_fila = con.execute("SELECT ts_max FROM calc_estado WHERE id=1").fetchone()
        debe_incrementar = False
        if sello_fila:
            ts_max_sello = sello_fila["ts_max"]
            if ts is None:
                fila = con.execute(
                    "SELECT 1 FROM contorno WHERE ts <= ? LIMIT 1", (ts_max_sello,)
                ).fetchone()
                debe_incrementar = fila is not None
            else:
                # Solo invalidar si hay filas que realmente se borrarán
                if eje is None:
                    fila = con.execute(
                        "SELECT 1 FROM contorno WHERE ts=? LIMIT 1", (ts,)
                    ).fetchone()
                else:
                    fila = con.execute(
                        "SELECT 1 FROM contorno WHERE ts=? AND eje=? LIMIT 1", (ts, eje)
                    ).fetchone()
                debe_incrementar = fila is not None and ts <= ts_max_sello
        if ts is None:
            con.execute("DELETE FROM contorno")
        elif eje is None:
            con.execute("DELETE FROM contorno WHERE ts=?", (ts,))
        else:
            con.execute("DELETE FROM contorno WHERE ts=? AND eje=?", (ts, eje))
        if debe_incrementar:
            _incrementar_contorno_rev(con)
        con.commit()


def borrar_campanas(sensor_id: str, ts_lista: list[str]) -> dict:
    """
    Elimina físicamente campañas de Parquet de lecturas y de SQLite (campanas + contorno).

    Validaciones previas (lanza ValueError en español):
      - ts_lista no vacía.
      - Todos los ts deben existir en campanas.
      - Ningún ts puede ser la campaña de referencia.
      - Tras el borrado debe quedar al menos una campaña activa.

    Pasos:
      (a) Por cada año afectado: leer Parquet, filtrar ts, reescribir .tmp → os.replace.
          Si el año queda vacío, eliminar el archivo y el directorio de partición.
      (b) En SQLite, en una sola transacción: DELETE contorno y campanas.
          Si algún ts afectado tenía contorno y era ≤ sello.ts_max, incrementar contorno_rev.
      (c) Invalidar el sello calc.

    Devuelve: {n_campanas, n_filas_parquet, n_contorno, anios_reescritos}
    """
    if not ts_lista:
        raise ValueError("La lista de campañas a eliminar está vacía.")

    ts_set = set(ts_lista)
    placeholders = ",".join("?" * len(ts_lista))

    # ── Validaciones previas ──────────────────────────────────────────────────
    with _conectar(sensor_id) as con:
        _inicializar_schema(con)

        filas_exist = con.execute(
            f"SELECT ts FROM campanas WHERE ts IN ({placeholders})",
            list(ts_lista),
        ).fetchall()
        ts_existentes = {f["ts"] for f in filas_exist}
        faltantes = ts_set - ts_existentes
        if faltantes:
            muestra = sorted(faltantes)[:3]
            sufijo = " ..." if len(faltantes) > 3 else ""
            raise ValueError(
                f"Campañas no encontradas: {', '.join(muestra)}{sufijo}"
            )

        filas_ref = con.execute(
            f"SELECT ts FROM campanas WHERE referencia=1 AND ts IN ({placeholders})",
            list(ts_lista),
        ).fetchall()
        if filas_ref:
            ts_refs_str = ", ".join(f"'{f['ts']}'" for f in filas_ref)
            raise ValueError(
                f"Las siguientes campañas son referencias de cálculo y no pueden eliminarse: "
                f"{ts_refs_str}. Quite las referencias antes de borrar."
            )

        n_activas_total = con.execute(
            "SELECT COUNT(*) AS n FROM campanas WHERE activa=1"
        ).fetchone()["n"]
        n_activas_borrar = con.execute(
            f"SELECT COUNT(*) AS n FROM campanas WHERE activa=1 AND ts IN ({placeholders})",
            list(ts_lista),
        ).fetchone()["n"]

        if n_activas_total - n_activas_borrar < 1:
            raise ValueError(
                "Tras el borrado no quedaría ninguna campaña activa. "
                "Active al menos una campaña fuera de la selección antes de eliminar."
            )

    # ── (a) Parquet lecturas ──────────────────────────────────────────────────
    ts_pd = {pd.Timestamp(ts) for ts in ts_lista}
    dir_l = _dir_lecturas(sensor_id)
    n_filas_parquet = 0
    anios_reescritos: list[int] = []

    if dir_l.exists():
        for particion in sorted(dir_l.iterdir()):
            if not particion.is_dir():
                continue
            try:
                anio = int(particion.name.split("=")[1])
            except (IndexError, ValueError):
                continue
            path_p = particion / "datos.parquet"
            if not path_p.exists():
                continue

            df_anio = pd.read_parquet(path_p)
            mask_borrar = df_anio["ts"].isin(ts_pd)
            n_borrar = int(mask_borrar.sum())
            if n_borrar == 0:
                continue

            n_filas_parquet += n_borrar
            df_filtrado = df_anio[~mask_borrar]

            if df_filtrado.empty:
                path_p.unlink()
                try:
                    particion.rmdir()
                except OSError:
                    pass
                logger.debug("borrar_campanas: particion anio=%d eliminada", anio)
            else:
                path_tmp = path_p.with_suffix(".tmp.parquet")
                tabla = _df_a_arrow(df_filtrado.reset_index(drop=True))
                pq.write_table(tabla, path_tmp, compression=_COMPRESION)
                os.replace(path_tmp, path_p)
                logger.debug(
                    "borrar_campanas: anio=%d reescrito (%d filas borradas)", anio, n_borrar
                )

            anios_reescritos.append(anio)

    # ── (b) SQLite: contorno + campanas en una sola transacción ──────────────
    n_contorno = 0
    with _conectar(sensor_id) as con:
        _inicializar_schema(con)

        sello_fila = con.execute(
            "SELECT ts_max FROM calc_estado WHERE id=1"
        ).fetchone()
        debe_incrementar_rev = False
        if sello_fila:
            ts_max_sello = sello_fila["ts_max"]
            fila_con = con.execute(
                f"SELECT 1 FROM contorno WHERE ts IN ({placeholders}) AND ts <= ? LIMIT 1",
                list(ts_lista) + [ts_max_sello],
            ).fetchone()
            debe_incrementar_rev = fila_con is not None

        n_contorno = con.execute(
            f"SELECT COUNT(*) AS n FROM contorno WHERE ts IN ({placeholders})",
            list(ts_lista),
        ).fetchone()["n"]

        con.execute(f"DELETE FROM contorno WHERE ts IN ({placeholders})", list(ts_lista))
        con.execute(f"DELETE FROM campanas WHERE ts IN ({placeholders})", list(ts_lista))

        if debe_incrementar_rev:
            _incrementar_contorno_rev(con)

        _incrementar_datos_rev(con)
        con.commit()

    # ── (c) Invalidar sello calc ──────────────────────────────────────────────
    invalidar_sello(sensor_id)

    logger.info(
        "borrar_campanas('%s'): %d campañas, %d filas Parquet, %d contorno, años=%s",
        sensor_id, len(ts_lista), n_filas_parquet, n_contorno, anios_reescritos,
    )
    return {
        "n_campanas": len(ts_lista),
        "n_filas_parquet": n_filas_parquet,
        "n_contorno": n_contorno,
        "anios_reescritos": anios_reescritos,
    }


def guardar_deltas_contorno(sensor_id: str, filas: list[dict]) -> None:
    """
    Actualiza la columna delta en filas existentes de contorno SIN tocar ts_modif.
    filas: [{"ts": str, "eje": "a"|"b", "nodo": int, "delta": float|None}, ...]
    No actualiza contorno_modif_max: delta es un derivado del calc, no input del usuario.
    Si la fila no existe (nunca se llamó sustituir_contorno para ese punto), el UPDATE es silencioso.
    """
    if not filas:
        return
    with _conectar(sensor_id) as con:
        _inicializar_schema(con)
        for f in filas:
            delta = f.get("delta")
            con.execute(
                "UPDATE contorno SET delta = ? WHERE ts = ? AND eje = ? AND nodo = ?",
                (
                    float(delta) if delta is not None else None,
                    f["ts"], f["eje"], int(f["nodo"]),
                ),
            )
        con.commit()


def contorno_rev(sensor_id: str) -> int:
    """
    Revisión del contorno: entero que se incrementa con cada sustituir_contorno o borrar_contorno.
    0 si nunca se ha modificado el contorno. Almacenado como info.clave='contorno_rev'.
    """
    with _conectar(sensor_id) as con:
        _inicializar_schema(con)
        fila = con.execute(
            "SELECT valor FROM info WHERE clave='contorno_rev'"
        ).fetchone()
    return int(fila["valor"]) if fila else 0


def datos_rev(sensor_id: str) -> int:
    """
    Revisión de los datos: entero que se incrementa con cada cambio de activa,
    borrado de campaña, o reimportación sobre ts ≤ sello.ts_max (DEC-036).
    0 si nunca ha ocurrido ninguno de esos cambios. Almacenado como info.clave='datos_rev'.
    """
    with _conectar(sensor_id) as con:
        _inicializar_schema(con)
        fila = con.execute(
            "SELECT valor FROM info WHERE clave='datos_rev'"
        ).fetchone()
    return int(fila["valor"]) if fila else 0


def guardar_calc(sensor_id: str, df: pd.DataFrame, modo: str = "reemplazar") -> int:
    """
    Persiste el DataFrame de calc en formato largo, particionado por año.

    Columnas esperadas: ts (str ISO 8601 o datetime64), node (int), desp_a (float),
    desp_b (float), proc_a (int8), proc_b (int8).

    Ordenado por (node, ts) con row_group_size = n_ts del año (un row group por node)
    para que el filtro por node reduzca el I/O en n_nodes/n_seleccionados.

    modo='reemplazar': sobrescribe las particiones del año de df.
    modo='ampliar':    concatena con filas existentes, deduplicando por (ts, node).

    Devuelve el número de filas escritas.
    """
    if df.empty:
        return 0

    df = df.copy()
    if not pd.api.types.is_datetime64_any_dtype(df["ts"]):
        df["ts"] = pd.to_datetime(df["ts"])

    df["_anio"] = df["ts"].dt.year
    dir_c = _dir_calc(sensor_id)
    dir_c.mkdir(parents=True, exist_ok=True)

    total = 0
    for anio, grupo in df.groupby("_anio"):
        grupo = grupo.drop(columns=["_anio"])

        if modo == "ampliar":
            path_p = _parquet_calc_anio(sensor_id, int(anio))
            if path_p.exists():
                existente = pq.read_table(path_p).to_pandas()
                existente["ts"] = pd.to_datetime(existente["ts"])
                grupo = pd.concat([existente, grupo], ignore_index=True)
                grupo = grupo.drop_duplicates(subset=["ts", "node"], keep="last")

        grupo = grupo.sort_values(["node", "ts"])
        n_ts_anio = grupo["ts"].nunique()

        tabla = pa.Table.from_pandas(grupo, schema=_SCHEMA_CALC, preserve_index=False)
        path_p = _parquet_calc_anio(sensor_id, int(anio))
        path_p.parent.mkdir(parents=True, exist_ok=True)
        tmp = path_p.with_suffix(".tmp")
        pq.write_table(tabla, tmp, compression=_COMPRESION, row_group_size=n_ts_anio)
        os.replace(tmp, path_p)
        total += len(grupo)
        logger.debug("guardar_calc anio=%d: %d filas", anio, len(grupo))

    return total


def leer_calc(
    sensor_id: str,
    nodes: list[int] | None,
    desde: str | None,
    hasta: str | None,
) -> dict:
    """
    Lee el calc almacenado para un rango de ts y lista de nodes.

    Devuelve:
      {
        "desp_a": pd.DataFrame,  # index=ts (str ISO 8601), columns=node (int), float/NaN
        "desp_b": pd.DataFrame,
        "proc_a": pd.DataFrame,  # int8: 0=medido, 1=arrastrado, 2=recto
        "proc_b": pd.DataFrame,
      }

    DataFrames vacíos si no hay datos.
    """
    vacio = pd.DataFrame()
    ret_vacio = {"desp_a": vacio, "desp_b": vacio.copy(), "proc_a": vacio.copy(), "proc_b": vacio.copy()}

    dir_c = _dir_calc(sensor_id)
    if not dir_c.exists():
        return ret_vacio

    filtros = []
    if nodes is not None:
        filtros.append(("node", "in", list(nodes)))
    if desde:
        filtros.append(("ts", ">=", pd.Timestamp(desde)))
    if hasta:
        filtros.append(("ts", "<=", pd.Timestamp(hasta)))

    anio_desde = int(desde[:4]) if desde else None
    anio_hasta = int(hasta[:4]) if hasta else None

    frames = []
    for particion in sorted(dir_c.iterdir()):
        if not particion.is_dir():
            continue
        try:
            anio = int(particion.name.split("=")[1])
        except (IndexError, ValueError):
            continue
        if anio_desde and anio < anio_desde:
            continue
        if anio_hasta and anio > anio_hasta:
            continue
        p = particion / "datos.parquet"
        if p.exists():
            tabla = pq.read_table(p, filters=filtros if filtros else None)
            if tabla.num_rows > 0:
                frames.append(tabla.to_pandas())

    if not frames:
        return ret_vacio

    # Reshape por año: el Parquet está ordenado por (nodo, ts) dentro de cada año,
    # pero la concatenación de años rompe ese orden global. El reshape se aplica por año
    # y los DataFrames anuales se apilan luego por ts.
    cols_float = ("desp_a", "desp_b")
    cols_int   = ("proc_a", "proc_b")
    partes: dict[str, list] = {c: [] for c in (*cols_float, *cols_int)}
    use_pivot = False

    for frame in frames:
        node_arr   = frame["node"].values
        # O(log n) vs O(n) nunique: calc ordenado por (node, ts), rejilla completa por construcción
        n_ts_f     = int(np.searchsorted(node_arr, node_arr[0], side="right"))
        n_nodes_f  = len(frame) // n_ts_f if n_ts_f else 0
        if n_ts_f == 0 or n_nodes_f * n_ts_f != len(frame):
            use_pivot = True
            break
        segments_f = node_arr[::n_ts_f].astype(int)
        # Solo convertir los primeros n_ts_f timestamps; el resto del frame no se necesita
        ts_f    = frame["ts"].values[:n_ts_f].astype("datetime64[s]").astype(str)
        for col in cols_float:
            partes[col].append(pd.DataFrame(
                frame[col].values.astype("float64").reshape(n_nodes_f, n_ts_f).T,
                index=ts_f, columns=segments_f,
            ))
        for col in cols_int:
            partes[col].append(pd.DataFrame(
                frame[col].values.reshape(n_nodes_f, n_ts_f).T,
                index=ts_f, columns=segments_f,
            ))

    if not use_pivot:
        return {col: pd.concat(partes[col], axis=0) for col in (*cols_float, *cols_int)}

    # Fallback a pivot para datos incompletos
    df = pd.concat(frames, ignore_index=True)
    df["ts"] = df["ts"].values.astype("datetime64[s]").astype(str)

    def _pivotar(col: str) -> pd.DataFrame:
        t = df.pivot(index="ts", columns="node", values=col)
        t.columns.name = None
        return t

    return {
        "desp_a": _pivotar("desp_a"),
        "desp_b": _pivotar("desp_b"),
        "proc_a": _pivotar("proc_a"),
        "proc_b": _pivotar("proc_b"),
    }


def _leer_crudo_nativo(
    sensor_id: str,
    desde: str | None = None,
    hasta: str | None = None,
) -> list[dict]:
    """
    Variante interna de leer_crudo que preserva ts en tipo nativo (datetime64).
    Elimina el round-trip datetime64 -> str -> datetime64 del ciclo renormalizar.
    Uso exclusivo de renormalizar.py. No es API publica.
    """
    dir_l = _dir_lecturas(sensor_id)
    if not dir_l.exists():
        return []

    anio_desde = int(desde[:4]) if desde else None
    anio_hasta = int(hasta[:4]) if hasta else None

    filtros = []
    if desde:
        filtros.append(("ts", ">=", pd.Timestamp(desde)))
    if hasta:
        filtros.append(("ts", "<=", pd.Timestamp(hasta)))

    frames = []
    for particion in sorted(dir_l.iterdir()):
        if not particion.is_dir():
            continue
        try:
            anio = int(particion.name.split("=")[1])
        except (IndexError, ValueError):
            continue
        if anio_desde and anio < anio_desde:
            continue
        if anio_hasta and anio > anio_hasta:
            continue
        p = particion / "datos.parquet"
        if p.exists():
            tabla = pq.read_table(p, filters=filtros if filtros else None)
            frames.append(tabla.to_pandas())  # ts queda como datetime64, sin strftime

    if not frames:
        return []

    df = pd.concat(frames).sort_values(["ts", "segment"])
    return _nan_a_none(df)
