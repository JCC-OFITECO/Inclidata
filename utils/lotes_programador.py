"""
Programador de lotes: tareas semanales que lanzan la generación de informes.

Una tarea es un nombre, una selección de informes de la lista de Lotes, unos
días de la semana y una hora local. Las tareas se guardan en
``lotes/tareas.json`` (no versionado).

Un hilo de la propia aplicación revisa cada 30 segundos si toca alguna. Solo
funciona con IncliData arrancado: si a la hora prevista la aplicación estaba
parada u ocupada con otro lote durante más de ``TOLERANCIA_MIN`` minutos, la
ejecución no se recupera y queda anotada en el historial como no realizada.

Sin imports de Dash.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from utils import lotes

logger = logging.getLogger(__name__)

ARCHIVO_TAREAS = lotes.LOTES_DIR / "tareas.json"
TOLERANCIA_MIN = 10
INTERVALO_S = 30
DIAS = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]

_lock = threading.Lock()
_hilo: threading.Thread | None = None


# ── Tareas guardadas ──────────────────────────────────────────────────────────

def cargar_tareas(archivo: Path | None = None) -> list[dict]:
    """Lee las tareas programadas. Devuelve ``[]`` si no hay archivo o no se puede leer."""
    archivo = archivo or ARCHIVO_TAREAS
    if not archivo.is_file():
        return []
    try:
        datos = json.loads(archivo.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.error("No se pudo leer %s: %s", archivo, exc)
        return []
    tareas = datos.get("tareas") if isinstance(datos, dict) else None
    return [t for t in tareas if isinstance(t, dict) and t.get("id")] if isinstance(tareas, list) else []


def guardar_tareas(tareas: list[dict], archivo: Path | None = None) -> None:
    """Escribe la lista completa de tareas (escritura a temporal y sustitución)."""
    archivo = archivo or ARCHIVO_TAREAS
    archivo.parent.mkdir(parents=True, exist_ok=True)
    temporal = archivo.with_suffix(".tmp")
    temporal.write_text(json.dumps({"version": 1, "tareas": tareas}, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    os.replace(temporal, archivo)


def _validar(nombre: str, informes: list[str], dias: list, hora: str, destinatarios) -> dict:
    """Valida y normaliza los datos comunes de una tarea."""
    if not isinstance(nombre, str) or not nombre.strip():
        raise lotes.LoteError("Pon un nombre a la tarea.")
    informes = [i for i in (informes or []) if i]
    if not informes:
        raise lotes.LoteError("Marca en la tabla los informes que debe generar la tarea.")
    try:
        dias = sorted({int(d) for d in (dias or [])})
    except (TypeError, ValueError) as exc:
        raise lotes.LoteError("Días de la semana no válidos.") from exc
    if not dias or any(d < 0 or d > 6 for d in dias):
        raise lotes.LoteError("Elige al menos un día de la semana.")
    coincide = re.fullmatch(r"(\d{1,2}):(\d{2})(?::\d{2})?", (hora or "").strip())
    if not coincide or int(coincide.group(1)) > 23 or int(coincide.group(2)) > 59:
        raise lotes.LoteError("La hora debe tener la forma HH:MM.")
    return {
        "nombre": nombre.strip(),
        "informes": informes,
        "dias": dias,
        "hora": f"{int(coincide.group(1)):02d}:{coincide.group(2)}",
        "destinatarios": lotes.validar_destinatarios(destinatarios),
    }


def _marcar_turno_actual(tarea: dict, ahora: datetime) -> None:
    """Da por atendido el último turno ya pasado, para que no cuente como perdido."""
    turno = turno_debido(tarea, ahora)
    tarea["ultimo_turno"] = turno.isoformat(timespec="minutes") if turno else None


def nueva_tarea(nombre: str, informes: list[str], dias: list, hora: str,
                destinatarios=None, ahora: datetime | None = None, unir: bool = False) -> dict:
    """Valida los datos y devuelve una tarea nueva, sin guardarla."""
    ahora = ahora or datetime.now()
    tarea = {
        "id": uuid.uuid4().hex[:10],
        **_validar(nombre, informes, dias, hora, destinatarios),
        "unir": bool(unir),
        "activa": True,
        "creada_en": ahora.isoformat(timespec="seconds"),
        "ultimo_turno": None,
    }
    _marcar_turno_actual(tarea, ahora)
    return tarea


def actualizar_tarea(tarea_id: str, nombre: str, informes: list[str] | None, dias: list, hora: str,
                     destinatarios=None, unir: bool = False, archivo: Path | None = None,
                     ahora: datetime | None = None) -> list[dict]:
    """Cambia los datos de una tarea existente y devuelve la lista resultante.

    Si ``informes`` viene vacío se conservan los que ya tenía. Al cambiar el
    horario, los turnos anteriores al cambio no cuentan como perdidos.
    """
    with _lock:
        tareas = cargar_tareas(archivo)
        tarea = next((t for t in tareas if t["id"] == tarea_id), None)
        if tarea is None:
            raise lotes.LoteError("La tarea que estabas editando ya no existe.")
        tarea.update(_validar(nombre, informes or tarea.get("informes"), dias, hora, destinatarios))
        tarea["unir"] = bool(unir)
        _marcar_turno_actual(tarea, ahora or datetime.now())
        guardar_tareas(tareas, archivo)
        return tareas


def anadir_tarea(tarea: dict, archivo: Path | None = None) -> list[dict]:
    """Añade una tarea y devuelve la lista resultante."""
    with _lock:
        tareas = cargar_tareas(archivo)
        tareas.append(tarea)
        guardar_tareas(tareas, archivo)
        return tareas


def eliminar_tareas(ids: list[str], archivo: Path | None = None) -> list[dict]:
    """Quita las tareas indicadas y devuelve la lista resultante."""
    quitar = set(ids or [])
    with _lock:
        tareas = [t for t in cargar_tareas(archivo) if t["id"] not in quitar]
        guardar_tareas(tareas, archivo)
        return tareas


def cambiar_activa(ids: list[str], archivo: Path | None = None, ahora: datetime | None = None) -> list[dict]:
    """Pausa las tareas activas indicadas y reanuda las pausadas. Devuelve la lista resultante."""
    cambiar = set(ids or [])
    with _lock:
        tareas = cargar_tareas(archivo)
        for tarea in tareas:
            if tarea["id"] in cambiar:
                tarea["activa"] = not tarea.get("activa", True)
                if tarea["activa"]:  # al reanudar, lo ocurrido durante la pausa no cuenta como perdido
                    _marcar_turno_actual(tarea, ahora or datetime.now())
        guardar_tareas(tareas, archivo)
        return tareas


# ── Cálculo de turnos ─────────────────────────────────────────────────────────

def turno_debido(tarea: dict, ahora: datetime) -> datetime | None:
    """Turno más reciente de la tarea que ya ha llegado (hora local), o None."""
    try:
        horas, minutos = (int(x) for x in tarea["hora"].split(":")[:2])
    except (KeyError, ValueError, AttributeError):
        return None
    dias = set(tarea.get("dias") or [])
    for atras in range(8):
        dia = ahora - timedelta(days=atras)
        turno = dia.replace(hour=horas, minute=minutos, second=0, microsecond=0)
        if dia.weekday() in dias and turno <= ahora:
            return turno
    return None


def proximo_turno(tarea: dict, ahora: datetime) -> datetime | None:
    """Siguiente turno futuro de la tarea, o None si no tiene días u hora válidos."""
    try:
        horas, minutos = (int(x) for x in tarea["hora"].split(":")[:2])
    except (KeyError, ValueError, AttributeError):
        return None
    dias = set(tarea.get("dias") or [])
    for adelante in range(8):
        dia = ahora + timedelta(days=adelante)
        turno = dia.replace(hour=horas, minute=minutos, second=0, microsecond=0)
        if dia.weekday() in dias and turno > ahora:
            return turno
    return None


# ── Revisión periódica ────────────────────────────────────────────────────────

def revisar(ahora: datetime | None = None, archivo: Path | None = None) -> None:
    """Lanza las tareas cuyo turno ha llegado y anota como no realizadas las que se pasaron."""
    ahora = ahora or datetime.now()
    with _lock:
        tareas = cargar_tareas(archivo)
        cambios = False
        for tarea in tareas:
            if not tarea.get("activa", True):
                continue
            turno = turno_debido(tarea, ahora)
            if turno is None:
                continue
            marca = turno.isoformat(timespec="minutes")
            if marca == tarea.get("ultimo_turno"):
                continue
            total = len(tarea.get("informes") or [])
            if ahora - turno > timedelta(minutes=TOLERANCIA_MIN):
                lotes.anotar_no_realizada(
                    tarea["nombre"], total,
                    "a la hora prevista la aplicación estaba parada u ocupada con otro lote.", turno)
                logger.warning("Programador: turno perdido de '%s' (%s)", tarea["nombre"], marca)
            else:
                destinatarios = tarea.get("destinatarios") or []
                lanzado = lotes.lanzar(
                    tarea.get("informes") or [], origen="programada", tarea=tarea["nombre"],
                    entrega="correo" if destinatarios else "carpeta", destinatarios=destinatarios,
                    unir=bool(tarea.get("unir")))
                if not lanzado:
                    if lotes.en_curso():
                        continue  # hay otro lote; se reintenta en la siguiente revisión
                    lotes.anotar_no_realizada(
                        tarea["nombre"], total, "sus informes ya no están en la lista.", turno)
                else:
                    logger.info("Programador: lanzada '%s' (%s)", tarea["nombre"], marca)
            tarea["ultimo_turno"] = marca
            cambios = True
        if cambios:
            guardar_tareas(tareas, archivo)


def _bucle(parar: threading.Event) -> None:
    while not parar.wait(INTERVALO_S):
        try:
            revisar()
        except Exception:
            logger.exception("Programador: fallo en la revisión de tareas")


def iniciar() -> bool:
    """Arranca el hilo del programador. Devuelve False si ya estaba en marcha."""
    global _hilo
    if _hilo is not None and _hilo.is_alive():
        return False
    _hilo = threading.Thread(target=_bucle, args=(threading.Event(),), daemon=True, name="lotes-programador")
    _hilo.start()
    logger.info("Programador de lotes en marcha (revisión cada %d s)", INTERVALO_S)
    return True
