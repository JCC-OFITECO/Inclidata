"""Tests de utils/lotes_programador.py: tareas semanales y revisión de turnos."""
from datetime import datetime

import pytest

from utils import lotes
from utils import lotes_programador as prog

# 2026-12-14 es lunes (weekday 0)
LUNES_0755 = datetime(2026, 12, 14, 7, 55)
LUNES_0803 = datetime(2026, 12, 14, 8, 3)
LUNES_0830 = datetime(2026, 12, 14, 8, 30)
MARTES_0900 = datetime(2026, 12, 15, 9, 0)


@pytest.fixture
def entorno(tmp_path, monkeypatch):
    """Aísla los archivos y sustituye el lanzamiento real por un doble."""
    monkeypatch.setattr(prog, "ARCHIVO_TAREAS", tmp_path / "tareas.json")
    monkeypatch.setattr(lotes, "ARCHIVO_HISTORIAL", tmp_path / "historial.json")
    estado = {"lanzados": [], "responde": True, "en_curso": False}

    def _lanzar(ids, **opciones):
        if estado["responde"]:
            estado["lanzados"].append((list(ids), opciones))
        return estado["responde"]

    monkeypatch.setattr(lotes, "lanzar", _lanzar)
    monkeypatch.setattr(lotes, "en_curso", lambda: estado["en_curso"])
    return estado


def _tarea(ahora=LUNES_0755, **cambios):
    datos = {"nombre": "Semanal", "informes": ["a", "b"], "dias": ["0", "2"], "hora": "8:00"}
    datos.update(cambios)
    return prog.nueva_tarea(datos["nombre"], datos["informes"], datos["dias"], datos["hora"],
                            datos.get("destinatarios"), ahora=ahora)


def test_nueva_tarea_normaliza_y_valida(entorno):
    tarea = _tarea(destinatarios="a@x.com, b@y.es")
    # desde que una tarea admite varias horas, se guardan en la lista "horas" (antes, "hora")
    assert tarea["dias"] == [0, 2] and tarea["horas"] == ["08:00"] and tarea["activa"] is True
    assert tarea["destinatarios"] == ["a@x.com", "b@y.es"]
    # el último turno pasado (miércoles anterior) queda marcado: no cuenta como perdido
    assert tarea["ultimo_turno"] == "2026-12-09T08:00"
    for cambios in ({"nombre": " "}, {"informes": []}, {"dias": []}, {"dias": ["9"]},
                    {"hora": "25:00"}, {"hora": "ocho"}, {"destinatarios": "mala"}):
        with pytest.raises(lotes.LoteError):
            _tarea(**cambios)


def test_turnos_debido_y_proximo():
    tarea = {"dias": [0, 2], "hora": "08:00"}
    assert prog.turno_debido(tarea, LUNES_0755) == datetime(2026, 12, 9, 8, 0)
    assert prog.turno_debido(tarea, LUNES_0803) == datetime(2026, 12, 14, 8, 0)
    assert prog.proximo_turno(tarea, LUNES_0755) == datetime(2026, 12, 14, 8, 0)
    assert prog.proximo_turno(tarea, LUNES_0803) == datetime(2026, 12, 16, 8, 0)
    assert prog.turno_debido({"dias": [], "hora": "08:00"}, LUNES_0803) is None
    assert prog.turno_debido({"dias": [0], "hora": "mal"}, LUNES_0803) is None


def test_revisar_lanza_una_sola_vez_por_turno(entorno):
    prog.anadir_tarea(_tarea(destinatarios="a@x.com"))
    prog.revisar(LUNES_0755)
    assert entorno["lanzados"] == []
    prog.revisar(LUNES_0803)
    prog.revisar(datetime(2026, 12, 14, 8, 4))
    assert len(entorno["lanzados"]) == 1
    ids, opciones = entorno["lanzados"][0]
    assert ids == ["a", "b"]
    # "unir" se añadió al permitir entregar el lote en un único PDF; el resto no cambia
    assert opciones == {"origen": "programada", "tarea": "Semanal", "entrega": "correo",
                        "destinatarios": ["a@x.com"], "unir": False, "nombre_archivo": None}
    assert prog.cargar_tareas()[0]["ultimo_turno"] == "2026-12-14T08:00"


def test_tarea_sin_correo_solo_guarda(entorno):
    prog.anadir_tarea(_tarea())
    prog.revisar(LUNES_0803)
    assert entorno["lanzados"][0][1]["entrega"] == "carpeta"


def test_turno_pasado_de_tolerancia_se_anota_como_no_realizado(entorno):
    prog.anadir_tarea(_tarea())
    prog.revisar(LUNES_0830)
    assert entorno["lanzados"] == []
    historial = lotes.cargar_historial()
    assert len(historial) == 1 and historial[0]["nota"].startswith("No realizada")
    assert historial[0]["inicio"] == "2026-12-14T08:00:00" and historial[0]["tarea"] == "Semanal"
    prog.revisar(MARTES_0900)
    assert len(lotes.cargar_historial()) == 1


def test_si_hay_otro_lote_se_reintenta_dentro_de_la_tolerancia(entorno):
    prog.anadir_tarea(_tarea())
    entorno["responde"], entorno["en_curso"] = False, True
    prog.revisar(LUNES_0803)
    assert prog.cargar_tareas()[0]["ultimo_turno"] == "2026-12-09T08:00"
    entorno["responde"], entorno["en_curso"] = True, False
    prog.revisar(datetime(2026, 12, 14, 8, 6))
    assert len(entorno["lanzados"]) == 1 and lotes.cargar_historial() == []


def test_informes_desaparecidos_se_anota(entorno):
    prog.anadir_tarea(_tarea())
    entorno["responde"] = False
    prog.revisar(LUNES_0803)
    assert "ya no están" in lotes.cargar_historial()[0]["nota"]
    assert prog.cargar_tareas()[0]["ultimo_turno"] == "2026-12-14T08:00"


def test_pausar_reanudar_y_eliminar(entorno):
    tarea = _tarea()
    prog.anadir_tarea(tarea)
    assert prog.cambiar_activa([tarea["id"]], ahora=LUNES_0755)[0]["activa"] is False
    prog.revisar(LUNES_0803)
    assert entorno["lanzados"] == []
    # al reanudar el martes, el turno del lunes no se da por perdido
    reanudada = prog.cambiar_activa([tarea["id"]], ahora=MARTES_0900)[0]
    assert reanudada["activa"] is True and reanudada["ultimo_turno"] == "2026-12-14T08:00"
    prog.revisar(MARTES_0900)
    assert entorno["lanzados"] == [] and lotes.cargar_historial() == []
    assert prog.eliminar_tareas([tarea["id"]]) == []


def test_iniciar_es_idempotente(entorno, monkeypatch):
    monkeypatch.setattr(prog, "_hilo", None)
    monkeypatch.setattr(prog, "INTERVALO_S", 3600)
    assert prog.iniciar() is True
    assert prog.iniciar() is False


def test_tarea_con_unir_lo_pasa_al_lanzar(entorno):
    prog.anadir_tarea(prog.nueva_tarea("U", ["a"], [0], "08:00", ahora=LUNES_0755, unir=True))
    prog.revisar(LUNES_0803)
    assert entorno["lanzados"][0][1]["unir"] is True


def test_actualizar_tarea(entorno):
    tarea = _tarea(destinatarios="a@x.com")
    prog.anadir_tarea(tarea)
    # sin informes marcados conserva los que tenía; el turno ya pasado con el horario nuevo no se pierde
    cambiada = prog.actualizar_tarea(tarea["id"], "Nueva", None, ["0"], "07:00", "b@y.es", True,
                                     ahora=LUNES_0755)[0]
    assert cambiada["nombre"] == "Nueva" and cambiada["informes"] == ["a", "b"]
    assert cambiada["dias"] == [0] and cambiada["horas"] == ["07:00"] and cambiada["unir"] is True
    assert cambiada["destinatarios"] == ["b@y.es"] and cambiada["id"] == tarea["id"]
    assert cambiada["ultimo_turno"] == "2026-12-14T07:00"
    prog.revisar(LUNES_0755)
    assert entorno["lanzados"] == [] and lotes.cargar_historial() == []
    assert prog.actualizar_tarea(tarea["id"], "Nueva", ["z"], [0], "07:00")[0]["informes"] == ["z"]
    with pytest.raises(lotes.LoteError):
        prog.actualizar_tarea(tarea["id"], "", None, [0], "07:00")
    with pytest.raises(lotes.LoteError):
        prog.actualizar_tarea("no-existe", "X", None, [0], "07:00")


def test_varias_horas_al_dia(entorno):
    tarea = prog.nueva_tarea("Dos", ["a"], [0], "14:30, 8:00; 08:00", ahora=LUNES_0755)
    assert tarea["horas"] == ["08:00", "14:30"]
    assert prog.proximo_turno(tarea, LUNES_0755) == datetime(2026, 12, 14, 8, 0)
    assert prog.proximo_turno(tarea, LUNES_0803) == datetime(2026, 12, 14, 14, 30)
    assert prog.turno_debido(tarea, datetime(2026, 12, 14, 14, 31)) == datetime(2026, 12, 14, 14, 30)
    prog.anadir_tarea(tarea)
    prog.revisar(LUNES_0803)
    prog.revisar(datetime(2026, 12, 14, 12, 0))
    prog.revisar(datetime(2026, 12, 14, 14, 31))
    prog.revisar(datetime(2026, 12, 14, 14, 33))
    assert len(entorno["lanzados"]) == 2 and lotes.cargar_historial() == []
    for mala in ("", "8", "24:00", "08:00, tarde"):
        with pytest.raises(lotes.LoteError):
            prog.normalizar_horas(mala)
    assert prog.normalizar_horas(["9:05", "09:05"]) == ["09:05"]


def test_tarea_antigua_con_una_sola_hora_sigue_funcionando(entorno):
    antigua = {"id": "v1", "nombre": "Vieja", "informes": ["a"], "dias": [0], "hora": "08:00",
               "destinatarios": [], "activa": True, "ultimo_turno": "2026-12-07T08:00"}
    prog.guardar_tareas([antigua])
    assert prog.horas_de(antigua) == ["08:00"]
    prog.revisar(LUNES_0803)
    assert len(entorno["lanzados"]) == 1
    editada = prog.actualizar_tarea("v1", "Vieja", None, [0], "08:00, 16:00")[0]
    assert editada["horas"] == ["08:00", "16:00"] and "hora" not in editada


def test_tarea_con_nombre_de_archivo(entorno):
    prog.anadir_tarea(prog.nueva_tarea("N", ["a"], [0], "08:00", ahora=LUNES_0755, unir=True,
                                       nombre_archivo=" Informe {fecha} "))
    prog.revisar(LUNES_0803)
    assert entorno["lanzados"][0][1]["nombre_archivo"] == "Informe {fecha}"
