"""
Registro en memoria de trabajos de fondo (renormalización / regeneración de calc / borrado).
Un único trabajo global a la vez. Seguro para hilos con threading.Lock.
"""
import threading
import logging
import datetime

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_trabajo: dict | None = None


def lanzar(sensor_id: str, tipo: str, cambios: dict) -> bool:
    """
    Lanza un trabajo de fondo. Retorna False si ya hay uno en curso.
    tipo: "renormalizar" | "regenerar" | "borrar" | "calc_importacion"
    cambios: dict de claves de info a actualizar (sin trabajo_pendiente; se añade aquí).
             Para tipo="borrar" debe contener {"ts": [lista de ts a eliminar]}.
             Para tipo="calc_importacion" debe contener {"modo": "regenerar"|"ampliar", "ts": list[str]}.
    """
    global _trabajo
    with _lock:
        if _trabajo is not None and _trabajo["fase"] == "en curso":
            return False
        _trabajo = {
            "sensor": sensor_id,
            "tipo": tipo,
            "fase": "en curso",
            "inicio": datetime.datetime.now().isoformat(timespec="seconds"),
            "fin": None,
            "duracion_s": None,
            "mensaje": None,
        }
    t = threading.Thread(target=_ejecutar, args=(sensor_id, tipo, cambios), daemon=True)
    t.start()
    return True


def estado() -> dict | None:
    """Devuelve copia del estado del trabajo actual, o None si no hay ninguno."""
    with _lock:
        return dict(_trabajo) if _trabajo else None


def en_curso(sensor_id: str | None = None) -> bool:
    """True si hay un trabajo en fase 'en curso', opcionalmente filtrando por sensor."""
    with _lock:
        if _trabajo is None or _trabajo["fase"] != "en curso":
            return False
        return _trabajo["sensor"] == sensor_id if sensor_id is not None else True


def _ejecutar(sensor_id: str, tipo: str, cambios: dict) -> None:
    from utils import ipi_store, ipi_calc
    from utils import renormalizar as _rn

    global _trabajo
    t_ini = datetime.datetime.now()
    try:
        if tipo == "borrar":
            # "ts" no está en la lista blanca de actualizar_info; se gestiona por separado
            ts_lista = cambios.get("ts", [])
            ipi_store.actualizar_info(sensor_id, {"trabajo_pendiente": "borrar"})
            resumen = ipi_store.borrar_campanas(sensor_id, ts_lista)
            ipi_calc.regenerar_calc(sensor_id)
            ipi_store.actualizar_info(sensor_id, {"trabajo_pendiente": None})
            duracion = (datetime.datetime.now() - t_ini).total_seconds()
            with _lock:
                _trabajo["fase"] = "ok"
                _trabajo["fin"] = datetime.datetime.now().isoformat(timespec="seconds")
                _trabajo["duracion_s"] = round(duracion, 1)
                _trabajo["mensaje"] = (
                    f"{resumen['n_campanas']} campaña(s) eliminada(s), "
                    f"{resumen['n_filas_parquet']} filas Parquet borradas"
                )
        elif tipo == "calc_importacion":
            ts = cambios.get("ts", [])
            modo = cambios.get("modo", "ampliar")
            n = len(ts)
            ipi_store.actualizar_info(sensor_id, {"trabajo_pendiente": "calc_importacion"})
            if modo == "regenerar":
                ipi_calc.regenerar_calc(sensor_id)
            else:
                ipi_calc.ampliar_calc(sensor_id, ts)
            ipi_store.actualizar_info(sensor_id, {"trabajo_pendiente": None})
            duracion = (datetime.datetime.now() - t_ini).total_seconds()
            with _lock:
                _trabajo["fase"] = "ok"
                _trabajo["fin"] = datetime.datetime.now().isoformat(timespec="seconds")
                _trabajo["duracion_s"] = round(duracion, 1)
                _trabajo["mensaje"] = f"Cálculo tras importación: {n} campaña(s) ({modo})"
        else:
            ipi_store.actualizar_info(sensor_id, {**cambios, "trabajo_pendiente": tipo})
            if "longitud_m" in cambios:
                ipi_store.actualizar_longitud(sensor_id, cambios["longitud_m"])
            if tipo == "renormalizar":
                _rn.renormalizar(sensor_id)
            else:
                ipi_calc.regenerar_calc(sensor_id)
            ipi_store.actualizar_info(sensor_id, {"trabajo_pendiente": None})
            duracion = (datetime.datetime.now() - t_ini).total_seconds()
            with _lock:
                _trabajo["fase"] = "ok"
                _trabajo["fin"] = datetime.datetime.now().isoformat(timespec="seconds")
                _trabajo["duracion_s"] = round(duracion, 1)
    except Exception as e:
        logger.exception("ipi_trabajos: error sensor=%s tipo=%s", sensor_id, tipo)
        duracion = (datetime.datetime.now() - t_ini).total_seconds()
        with _lock:
            _trabajo["fase"] = "error"
            _trabajo["fin"] = datetime.datetime.now().isoformat(timespec="seconds")
            _trabajo["duracion_s"] = round(duracion, 1)
            _trabajo["mensaje"] = str(e)
