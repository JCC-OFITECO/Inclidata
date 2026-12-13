"""
Limpieza de la carpeta de informes generados por Lotes, para que no llene el disco.

Dos reglas, configurables desde la página Lotes y guardadas en ``lotes/config.json``:

1. Antigüedad: se borran los archivos con más de ``dias`` días.
2. Tope de tamaño: si aun así la carpeta supera ``tope_gb``, se borran los más
   antiguos hasta quedar por debajo.

Solo actúa sobre la carpeta de salida por defecto (``informes/``, con su
subcarpeta de paquetes) y solo sobre archivos ``.pdf`` y ``.zip``. Las carpetas
de salida personalizadas de un informe no se tocan. El hilo del programador la
ejecuta una vez al día.

Sin imports de Dash.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime, timedelta
from pathlib import Path

from utils import lotes

logger = logging.getLogger(__name__)

ARCHIVO_CONFIG = lotes.LOTES_DIR / "config.json"
EXTENSIONES = (".pdf", ".zip")
POR_DEFECTO = {"activa": True, "dias": 30, "tope_gb": 2.0, "ultima": None}

_lock = threading.Lock()


def cargar_config(archivo: Path | None = None) -> dict:
    """Configuración de limpieza, completada con los valores por defecto."""
    archivo = archivo or ARCHIVO_CONFIG
    config = dict(POR_DEFECTO)
    if archivo.is_file():
        try:
            datos = json.loads(archivo.read_text(encoding="utf-8"))
            if isinstance(datos, dict):
                config.update({k: datos[k] for k in POR_DEFECTO if k in datos})
        except (OSError, json.JSONDecodeError) as exc:
            logger.error("No se pudo leer %s: %s", archivo, exc)
    return config


def _escribir(config: dict, archivo: Path | None = None) -> None:
    archivo = archivo or ARCHIVO_CONFIG
    archivo.parent.mkdir(parents=True, exist_ok=True)
    temporal = archivo.with_suffix(".tmp")
    temporal.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporal, archivo)


def guardar_config(activa: bool, dias, tope_gb, archivo: Path | None = None) -> dict:
    """Valida y guarda la configuración. Devuelve la configuración resultante."""
    try:
        dias = int(dias)
        tope_gb = float(tope_gb)
    except (TypeError, ValueError) as exc:
        raise lotes.LoteError("Los días y el tope deben ser números.") from exc
    if dias < 1:
        raise lotes.LoteError("Los días de conservación deben ser 1 o más.")
    if tope_gb <= 0:
        raise lotes.LoteError("El tope de tamaño debe ser mayor que cero.")
    with _lock:
        config = cargar_config(archivo)
        config.update({"activa": bool(activa), "dias": dias, "tope_gb": tope_gb})
        _escribir(config, archivo)
        return config


def _archivos(carpeta: Path) -> list[tuple[Path, float, int]]:
    """Archivos que gestiona la limpieza: ``(ruta, fecha de modificación, bytes)``."""
    encontrados = []
    if not carpeta.is_dir():
        return encontrados
    for ruta in carpeta.rglob("*"):
        try:
            if ruta.is_symlink() or not ruta.is_file() or ruta.suffix.lower() not in EXTENSIONES:
                continue
            datos = ruta.stat()
            encontrados.append((ruta, datos.st_mtime, datos.st_size))
        except OSError:
            continue
    return encontrados


def ocupacion(carpeta: Path | None = None) -> tuple[int, int]:
    """Número de archivos y bytes que ocupan los informes generados."""
    archivos = _archivos(carpeta or lotes.SALIDA_POR_DEFECTO)
    return len(archivos), sum(tam for _, _, tam in archivos)


def limpiar(ahora: datetime | None = None, carpeta: Path | None = None,
            archivo: Path | None = None) -> dict:
    """Aplica las dos reglas y devuelve ``{"borrados", "bytes", "cuando"}``.

    Se puede llamar a mano aunque la limpieza automática esté desactivada. No se
    ejecuta mientras hay un lote generándose.
    """
    ahora = ahora or datetime.now()
    carpeta = carpeta or lotes.SALIDA_POR_DEFECTO
    resultado = {"borrados": 0, "bytes": 0, "cuando": ahora.isoformat(timespec="seconds")}
    if lotes.en_curso():
        raise lotes.LoteError("Hay un lote generándose. Espera a que termine para limpiar.")
    with _lock:
        config = cargar_config(archivo)
        limite = (ahora - timedelta(days=int(config["dias"]))).timestamp()
        tope = float(config["tope_gb"]) * 1024 ** 3
        archivos = sorted(_archivos(carpeta), key=lambda a: a[1])  # del más antiguo al más reciente
        total = sum(tam for _, _, tam in archivos)
        for ruta, modificado, tam in archivos:
            if modificado >= limite and total <= tope:
                break  # el resto es más reciente y ya se cumple el tope
            try:
                ruta.unlink()
            except OSError as exc:
                logger.warning("Limpieza: no se pudo borrar %s: %s", ruta, exc)
                continue
            total -= tam
            resultado["borrados"] += 1
            resultado["bytes"] += tam
            if ruta.parent.parent.name == lotes.UNIDOS_DIR.name:  # carpeta de una ejecución: se quita si queda vacía
                try:
                    ruta.parent.rmdir()
                except OSError:
                    pass
        config["ultima"] = resultado
        _escribir(config, archivo)
    if resultado["borrados"]:
        logger.info("Limpieza de informes: %d archivo(s), %.1f MB",
                    resultado["borrados"], resultado["bytes"] / 1024 ** 2)
    return resultado


def limpiar_si_toca(ahora: datetime | None = None) -> dict | None:
    """Limpieza automática: una vez al día, si está activada y no hay un lote en curso."""
    ahora = ahora or datetime.now()
    config = cargar_config()
    if not config.get("activa"):
        return None
    ultima = (config.get("ultima") or {}).get("cuando") or ""
    if ultima[:10] == ahora.date().isoformat() or lotes.en_curso():
        return None
    return limpiar(ahora)
