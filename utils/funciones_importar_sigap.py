"""Funciones auxiliares para sensores con origen SIGAP (MariaDB)."""

import datetime
import logging
import re

from utils import ipi_conexiones

logger = logging.getLogger(__name__)


def parsear_lista_sensores(texto: str) -> list[str]:
    """
    Parsea texto libre con nombres de NOM_SENSOR separados por comas,
    saltos de linea o espacios. Devuelve lista de strings sin duplicados,
    preservando el orden de primera aparicion.
    """
    if not texto:
        return []
    partes = [n.strip() for n in re.split(r"[,\n\r]+", texto) if n.strip()]
    vistos: set[str] = set()
    resultado: list[str] = []
    for p in partes:
        if p not in vistos:
            vistos.add(p)
            resultado.append(p)
    return resultado


def verificar_sensores(nombre_conexion: str, nombres: list[str]) -> list[dict]:
    """
    Verifica existencia e historial de cada NOM_SENSOR en SIGAP.

    Consulta solo las tablas SENSOR e HISTORICO. SET SESSION TRANSACTION READ ONLY;
    no modifica la BD.

    Si la conexion falla o hay error de permisos, la excepcion se propaga directamente
    sin distribuirse por sensor: el llamador debe capturarla y mostrarla una sola vez.

    Devuelve lista de dicts en el mismo orden que la entrada:
        {
            "nombre":     str,
            "encontrado": bool,
            "id_sensor":  int | None,
            "borrado":    int | None,
            "fecha_min":  datetime | None,
            "fecha_max":  datetime | None,
            "error":      str | None
        }

    Valores posibles de error: None (OK), "no existe", "duplicado en SENSOR",
    "borrado", "sin datos".
    """
    if not nombres:
        return []

    with ipi_conexiones.abrir_conexion(nombre_conexion) as conn:
        with conn.cursor() as cur:
            cur.execute("SET SESSION TRANSACTION READ ONLY")

            # Consulta 1: existencia y estado en SENSOR (acceso por indice; cursor es tuple)
            ph1 = ", ".join(["%s"] * len(nombres))
            cur.execute(
                f"SELECT NOM_SENSOR, ID_SENSOR, BORRADO "
                f"FROM SENSOR "
                f"WHERE NOM_SENSOR IN ({ph1})",
                tuple(nombres),
            )
            # Agrupa: nombre -> list[(id_sensor, borrado)]
            por_nombre: dict[str, list[tuple[int, int]]] = {}
            for row in cur.fetchall():
                n, id_s, borrado = row[0], int(row[1]), int(row[2])
                if n not in por_nombre:
                    por_nombre[n] = []
                por_nombre[n].append((id_s, borrado))

            # Determinar IDs validos para Consulta 2 (unicos + BORRADO=0)
            ids_validos: list[int] = []
            for n, entries in por_nombre.items():
                if len(entries) == 1 and entries[0][1] == 0:
                    ids_validos.append(entries[0][0])

            # Consulta 2: rango de historico para IDs validos (batch IN)
            rango_por_nombre: dict[str, tuple] = {}
            if ids_validos:
                ph2 = ", ".join(["%s"] * len(ids_validos))
                cur.execute(
                    f"SELECT S.NOM_SENSOR, MIN(H.FECHA_MEDIDA), MAX(H.FECHA_MEDIDA) "
                    f"FROM HISTORICO H "
                    f"JOIN SENSOR S ON S.ID_SENSOR = H.ID_SENSOR "
                    f"WHERE H.ID_SENSOR IN ({ph2}) "
                    f"AND H.ID_ESTADO_DATO = 0 AND H.ID_FLAG <> 'F' "
                    f"AND S.BORRADO = 0 "
                    f"GROUP BY S.NOM_SENSOR",
                    tuple(ids_validos),
                )
                for row in cur.fetchall():
                    rango_por_nombre[row[0]] = (row[1], row[2])

    # Construir resultado en el orden de entrada
    resultado: list[dict] = []
    for nombre in nombres:
        if nombre not in por_nombre:
            resultado.append({
                "nombre": nombre,
                "encontrado": False,
                "id_sensor": None,
                "borrado": None,
                "fecha_min": None,
                "fecha_max": None,
                "error": "no existe",
            })
        elif len(por_nombre[nombre]) > 1:
            resultado.append({
                "nombre": nombre,
                "encontrado": True,
                "id_sensor": None,
                "borrado": None,
                "fecha_min": None,
                "fecha_max": None,
                "error": "duplicado en SENSOR",
            })
        else:
            id_s, borrado = por_nombre[nombre][0]
            if borrado != 0:
                resultado.append({
                    "nombre": nombre,
                    "encontrado": True,
                    "id_sensor": id_s,
                    "borrado": borrado,
                    "fecha_min": None,
                    "fecha_max": None,
                    "error": "borrado",
                })
            elif nombre not in rango_por_nombre:
                resultado.append({
                    "nombre": nombre,
                    "encontrado": True,
                    "id_sensor": id_s,
                    "borrado": 0,
                    "fecha_min": None,
                    "fecha_max": None,
                    "error": "sin datos",
                })
            else:
                f_min, f_max = rango_por_nombre[nombre]
                resultado.append({
                    "nombre": nombre,
                    "encontrado": True,
                    "id_sensor": id_s,
                    "borrado": 0,
                    "fecha_min": f_min,
                    "fecha_max": f_max,
                    "error": None,
                })

    return resultado


def fecha_min_cadena(nombre_conexion: str, sensores: list[str]) -> str | None:
    """
    Devuelve el MIN(FECHA_MEDIDA) en formato 'YYYY-MM-DDTHH:MM:SS' para los sensores
    dados, aplicando los filtros habituales (ID_ESTADO_DATO=0, ID_FLAG<>'F', BORRADO=0).
    Devuelve None si no hay medidas o la lista está vacía.
    """
    if not sensores:
        return None
    with ipi_conexiones.abrir_conexion(nombre_conexion) as conn:
        with conn.cursor() as cur:
            cur.execute("SET SESSION TRANSACTION READ ONLY")
            ph = ", ".join(["%s"] * len(sensores))
            cur.execute(
                f"SELECT MIN(H.FECHA_MEDIDA) "
                f"FROM HISTORICO H "
                f"JOIN SENSOR S ON S.ID_SENSOR = H.ID_SENSOR "
                f"WHERE S.NOM_SENSOR IN ({ph}) "
                f"AND H.ID_ESTADO_DATO = 0 AND H.ID_FLAG <> 'F' AND S.BORRADO = 0",
                tuple(sensores),
            )
            row = cur.fetchone()
    if row is None or row[0] is None:
        return None
    dt = row[0]
    if isinstance(dt, str):
        return dt[:19].replace(" ", "T")
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def consultar_medidas(
    nombre_conexion: str,
    sensores: list[str],
    desde: str,
    hasta: str,
) -> list[dict]:
    """
    Consulta SIGAP y devuelve filas pivotadas en el formato del parser .dat.

    Query (READ ONLY):
        SELECT H.FECHA_MEDIDA, S.NOM_SENSOR, H.MEDIDA
        FROM HISTORICO H JOIN SENSOR S ON S.ID_SENSOR = H.ID_SENSOR
        WHERE S.NOM_SENSOR IN (%s, ...)
          AND H.FECHA_MEDIDA BETWEEN %s AND %s
          AND H.ID_ESTADO_DATO = 0 AND H.ID_FLAG <> 'F' AND S.BORRADO = 0
        ORDER BY H.FECHA_MEDIDA

    Pivota a filas: {ts, segment, raw_a, raw_b, temp}
      - segment: índice posicional del sensor en la lista `sensores` (0-based)
      - raw_a: float o None (valores no numéricos → None, registrados en el log)
      - raw_b, temp: siempre None

    Devuelve una fila por cada (ts, segment) presente; los segmentos ausentes en un ts
    se rellenan con raw_a=None. Ordenado por (ts, segment).
    """
    if not sensores or not desde or not hasta:
        return []

    idx_sensor: dict[str, int] = {n: i for i, n in enumerate(sensores)}
    n_sensores = len(sensores)

    with ipi_conexiones.abrir_conexion(nombre_conexion) as conn:
        with conn.cursor() as cur:
            cur.execute("SET SESSION TRANSACTION READ ONLY")
            ph = ", ".join(["%s"] * n_sensores)
            cur.execute(
                f"SELECT H.FECHA_MEDIDA, S.NOM_SENSOR, H.MEDIDA "
                f"FROM HISTORICO H "
                f"JOIN SENSOR S ON S.ID_SENSOR = H.ID_SENSOR "
                f"WHERE S.NOM_SENSOR IN ({ph}) "
                f"AND H.FECHA_MEDIDA BETWEEN %s AND %s "
                f"AND H.ID_ESTADO_DATO = 0 AND H.ID_FLAG <> 'F' AND S.BORRADO = 0 "
                f"ORDER BY H.FECHA_MEDIDA",
                tuple(sensores) + (desde, hasta),
            )
            rows = cur.fetchall()

    # Agrupar por timestamp preservando el orden de primera aparición
    por_ts: dict[str, dict[int, float | None]] = {}
    ts_orden: list[str] = []
    n_no_numericos = 0
    for row in rows:
        dt_raw, nom, medida_raw = row[0], row[1], row[2]
        if isinstance(dt_raw, str):
            ts = dt_raw[:19].replace(" ", "T")
        else:
            ts = dt_raw.strftime("%Y-%m-%dT%H:%M:%S")

        if ts not in por_ts:
            por_ts[ts] = {}
            ts_orden.append(ts)

        segment = idx_sensor.get(nom)
        if segment is None:
            continue

        try:
            valor: float | None = float(medida_raw)
        except (TypeError, ValueError):
            valor = None
            n_no_numericos += 1
        por_ts[ts][segment] = valor

    if n_no_numericos:
        logger.warning(
            "consultar_medidas('%s'): %d valor(es) no numérico(s) convertido(s) a None",
            nombre_conexion, n_no_numericos,
        )

    # Pivotar: una fila por (ts, segment); segmentos sin dato → raw_a=None
    filas: list[dict] = []
    for ts in ts_orden:
        segmentos_ts = por_ts[ts]
        for seg in range(n_sensores):
            filas.append({
                "ts":      ts,
                "segment": seg,
                "raw_a":   segmentos_ts.get(seg),
                "raw_b":   None,
                "temp":    None,
            })
    return filas


def resumir_campanas(filas: list[dict], n_nodos: int) -> list[dict]:
    """
    Agrupa filas por ts y cuenta cuántos tienen raw_a no None.
    Devuelve list[dict{ts, n_validos}] en el orden de primera aparición de ts.
    n_nodos se recibe por simetría con el resto de la API pero no altera la lógica.
    """
    orden: list[str] = []
    conteo: dict[str, int] = {}
    for f in filas:
        ts = f["ts"]
        if ts not in conteo:
            conteo[ts] = 0
            orden.append(ts)
        if f.get("raw_a") is not None:
            conteo[ts] += 1
    return [{"ts": ts, "n_validos": conteo[ts]} for ts in orden]
