"""Tests de utils/lotes.py: lista de informes y generación por lotes."""
import time
from datetime import datetime

import pytest

from utils import lotes


@pytest.fixture
def entorno(tmp_path, monkeypatch):
    """Aísla carpetas y sustituye la generación real por un doble."""
    data = tmp_path / "data"
    (data / "obra").mkdir(parents=True)
    (data / "S1.json").write_text("{}", encoding="utf-8")
    (data / "obra" / "S2.json").write_text("{}", encoding="utf-8")
    (data / "notas.txt").write_text("x", encoding="utf-8")
    monkeypatch.setattr(lotes, "DATA_DIR", data)
    monkeypatch.setattr(lotes, "_RAIZ", tmp_path)
    monkeypatch.setattr(lotes, "ARCHIVO_INFORMES", tmp_path / "lotes" / "informes.json")
    monkeypatch.setattr(lotes, "SALIDA_POR_DEFECTO", tmp_path / "informes")
    monkeypatch.setattr(lotes, "_trabajo", None)
    llamadas = []

    def _falso(ruta, plantilla, **opciones):
        llamadas.append((ruta, plantilla, opciones))
        if plantilla == "ROTA":
            raise RuntimeError("plantilla rota")
        return b"%PDF-falso", "x.pdf"

    import utils.generar_informe as gi
    monkeypatch.setattr(gi, "generar_informe", _falso)
    return llamadas


def _esperar_fin():
    for _ in range(200):
        if not lotes.en_curso():
            return
        time.sleep(0.02)
    raise AssertionError("el lote no terminó")


def test_listar_sensores_solo_json_y_recursivo(entorno):
    assert lotes.listar_sensores() == ["obra/S2.json", "S1.json"]


def test_ruta_sensor_no_sale_de_data(entorno):
    assert lotes.ruta_sensor("obra/S2.json").name == "S2.json"
    for mala in ("../fuera.json", "", "   "):
        with pytest.raises(lotes.LoteError):
            lotes.ruta_sensor(mala)


def test_nuevo_informe_valida_y_pone_valores_por_defecto(entorno):
    informe = lotes.nuevo_informe("S1.json", "P1", imagenes={"a": "logo.png", "b": None})
    assert informe["ultimas_camp"] == 30 and informe["imagenes"] == {"a": "logo.png"}
    assert informe["carpeta_salida"] == "" and informe["ultimo"] is None and informe["id"]
    assert lotes.nuevo_informe("S1.json", "P1", ultimas_camp="7")["ultimas_camp"] == 7
    for kwargs in ({"plantilla": ""}, {"plantilla": "P1", "ultimas_camp": 0},
                   {"plantilla": "P1", "ultimas_camp": "abc"}):
        plantilla = kwargs.pop("plantilla")
        with pytest.raises(lotes.LoteError):
            lotes.nuevo_informe("S1.json", plantilla, **kwargs)
    with pytest.raises(lotes.LoteError):
        lotes.nuevo_informe("../x.json", "P1")


def test_anadir_eliminar_y_persistencia(entorno):
    assert lotes.cargar_informes() == []
    a = lotes.nuevo_informe("S1.json", "P1")
    b = lotes.nuevo_informe("obra/S2.json", "P2")
    lotes.anadir_informe(a)
    lotes.anadir_informe(b)
    assert [i["id"] for i in lotes.cargar_informes()] == [a["id"], b["id"]]
    assert [i["id"] for i in lotes.eliminar_informes([a["id"]])] == [b["id"]]
    assert [i["id"] for i in lotes.cargar_informes()] == [b["id"]]


def test_cargar_informes_tolera_archivo_corrupto(entorno):
    lotes.ARCHIVO_INFORMES.parent.mkdir(parents=True)
    lotes.ARCHIVO_INFORMES.write_text("{no json", encoding="utf-8")
    assert lotes.cargar_informes() == []


def test_carpeta_de_salida_y_nombre_pdf(entorno, tmp_path):
    informe = lotes.nuevo_informe("obra/S2.json", "Mi plantilla")
    assert lotes.carpeta_de_salida(informe) == tmp_path / "informes"
    informe["carpeta_salida"] = "salida/cliente"
    assert lotes.carpeta_de_salida(informe) == tmp_path / "salida" / "cliente"
    informe["carpeta_salida"] = str(tmp_path / "abs")
    assert lotes.carpeta_de_salida(informe) == tmp_path / "abs"
    assert lotes.nombre_pdf(informe, datetime(2026, 12, 13, 9, 5, 7)) == "S2_Mi_plantilla_20261213_090507.pdf"


def test_generar_uno_escribe_el_pdf_con_las_opciones(entorno, tmp_path):
    informe = lotes.nuevo_informe("S1.json", "P1", ultimas_camp=5, imagenes={"a": "logo.png"})
    destino = lotes.generar_uno(informe)
    assert destino.parent == tmp_path / "informes" and destino.read_bytes() == b"%PDF-falso"
    ruta, plantilla, opciones = entorno[0]
    assert ruta.name == "S1.json" and plantilla == "P1"
    assert opciones == {"ultimas_camp": 5, "imagenes": {"a": "logo.png"}}


def test_lote_sigue_tras_un_fallo_y_anota_resultados(entorno):
    bueno = lotes.nuevo_informe("S1.json", "P1")
    roto = lotes.nuevo_informe("S1.json", "ROTA")
    otro = lotes.nuevo_informe("obra/S2.json", "P2")
    for informe in (bueno, roto, otro):
        lotes.anadir_informe(informe)
    assert lotes.lanzar([bueno["id"], roto["id"], otro["id"]]) is True
    _esperar_fin()
    estado = lotes.estado()
    assert estado["fase"] == "terminado" and estado["hechos"] == 3 and estado["total"] == 3
    assert [r["ok"] for r in estado["resultados"]] == [True, False, True]
    guardados = {i["id"]: i["ultimo"] for i in lotes.cargar_informes()}
    assert guardados[bueno["id"]]["ok"] is True and guardados[bueno["id"]]["detalle"].endswith(".pdf")
    assert guardados[roto["id"]] == {**guardados[roto["id"]], "ok": False, "detalle": "plantilla rota"}


def test_lanzar_rechaza_ids_desconocidos_y_lote_simultaneo(entorno, monkeypatch):
    assert lotes.lanzar(["no-existe"]) is False
    informe = lotes.nuevo_informe("S1.json", "P1")
    lotes.anadir_informe(informe)
    monkeypatch.setattr(lotes, "_trabajo", {"fase": "en curso", "resultados": []})
    assert lotes.lanzar([informe["id"]]) is False
