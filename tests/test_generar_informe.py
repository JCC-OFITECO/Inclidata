"""Tests de utils/generar_informe.py: generación de informes sin la pantalla de Graficar."""
import json
from datetime import datetime

import pytest

from utils import generar_informe as gi


def _sensor(tmp_path, nombre="IN-TEST", con_nom=True):
    datos = {
        "info": {"nom_sensor": nombre} if con_nom else {},
        "umbrales": {},
        "2024-03-01T10:00:00": {"campaign_info": {"active": True}, "calc": [{"index": 1}]},
        "2024-01-15T08:30:00": {"campaign_info": {"active": True}, "calc": [{"index": 1}]},
        "2024-02-01T09:00:00": {"campaign_info": {"active": False}, "calc": [{"index": 1}]},
        "2024-04-01T09:00:00": {"campaign_info": {"active": True}},
    }
    ruta = tmp_path / "archivo_sensor.json"
    ruta.write_text(json.dumps(datos), encoding="utf-8")
    return ruta


def _plantilla():
    return {
        "configuracion": {"nombre_plantilla": "Mi_plantilla"},
        "paginas": {"1": {"elementos": {
            "g1": {"tipo": "grafico", "configuracion": {"parametros": {
                "eje": "$CURRENT", "orden": "$CURRENT", "total_camp": "$CURRENT",
                "desconocido": "$CURRENT", "fijo": 7}}},
            "t1": {"tipo": "texto", "configuracion": {"parametros": {"eje": "$CURRENT"}}},
        }}},
    }


@pytest.fixture
def entorno(tmp_path, monkeypatch):
    """Aísla json_inclis y sustituye plantilla y motor por dobles."""
    monkeypatch.setattr(gi, "JSON_INCLIS_DIR", tmp_path / "json_inclis")
    llamadas = {}
    monkeypatch.setattr(gi, "cargar_plantilla", lambda nombre: _plantilla())

    def _render(plantilla, context):
        llamadas["plantilla"] = plantilla
        llamadas["context"] = context
        return b"%PDF-falso"

    monkeypatch.setattr(gi, "renderizar_pdf", _render)
    return llamadas


def test_valores_current_orden_es_booleano():
    valores = gi.valores_current(**{k: v for k, v in gi.VALORES_POR_DEFECTO.items() if k != "ultimas_camp"})
    assert valores["orden"] is False and valores["orden_ascendente"] is False
    assert "ultimas_camp" not in valores and "fecha_seleccionada" not in valores


def test_sustituir_current_solo_graficos_y_tablas_y_claves_conocidas():
    plantilla = gi.sustituir_current(_plantilla(), {"eje": "depth", "orden": True, "total_camp": 12})
    params = plantilla["paginas"]["1"]["elementos"]["g1"]["configuracion"]["parametros"]
    assert params == {"eje": "depth", "orden": True, "total_camp": 12, "desconocido": "$CURRENT", "fijo": 7}
    assert plantilla["paginas"]["1"]["elementos"]["t1"]["configuracion"]["parametros"]["eje"] == "$CURRENT"


def test_construir_contexto_respeta_contrato():
    ctx = gi.construir_contexto("S1", "a", "b", "2024-03-01T10:00:00", 5)
    assert ctx == {"sensor": "S1", "sensores": ["S1"], "fecha_inicial": "a", "fecha_final": "b",
                   "fecha_seleccionada": "2024-03-01T10:00:00", "ultimas_camp": 5, "data": {}}
    assert gi.construir_contexto("S1", "a", "b", "c", 5, {"img": "logo.png"})["imagenes_dinamicas"] == {"img": "logo.png"}


def test_nombre_archivo_informe():
    momento = datetime(2026, 12, 13, 9, 5, 7)
    assert gi.nombre_archivo_informe(_plantilla(), momento) == "Mi_plantilla_20261213_090507.pdf"
    assert gi.nombre_archivo_informe({}, momento) == "informe_20261213_090507.pdf"


def test_campanas_activas_ordenadas_y_filtradas(tmp_path):
    datos = json.loads(_sensor(tmp_path).read_text(encoding="utf-8"))
    assert gi.campanas_activas(datos) == ["2024-01-15T08:30:00", "2024-03-01T10:00:00"]


def test_registrar_sensor_copia_literal_y_usa_nom_sensor(tmp_path, entorno):
    ruta = _sensor(tmp_path)
    sensor_id, _ = gi.registrar_sensor(ruta)
    assert sensor_id == "IN-TEST"
    assert (gi.JSON_INCLIS_DIR / "IN-TEST.json").read_text(encoding="utf-8") == ruta.read_text(encoding="utf-8")
    assert gi.sensor_disponible("IN-TEST") and not gi.sensor_disponible("OTRO") and not gi.sensor_disponible(None)


def test_registrar_sensor_sin_nom_usa_nombre_de_archivo(tmp_path, entorno):
    sensor_id, _ = gi.registrar_sensor(_sensor(tmp_path, con_nom=False))
    assert sensor_id == "archivo_sensor"


def test_registrar_sensor_rechaza_archivos_malos(tmp_path, entorno):
    with pytest.raises(gi.InformeError):
        gi.registrar_sensor(tmp_path / "no_existe.json")
    malo = tmp_path / "malo.json"
    malo.write_text("{no es json", encoding="utf-8")
    with pytest.raises(gi.InformeError):
        gi.registrar_sensor(malo)
    malo.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(gi.InformeError):
        gi.registrar_sensor(malo)


def test_generar_informe_valores_por_defecto(tmp_path, entorno):
    pdf, nombre = gi.generar_informe(_sensor(tmp_path), "Mi_plantilla")
    assert pdf == b"%PDF-falso" and nombre.startswith("Mi_plantilla_")
    assert entorno["context"] == {
        "sensor": "IN-TEST", "sensores": ["IN-TEST"],
        "fecha_inicial": "2024-01-15T08:30:00", "fecha_final": "2024-03-01T10:00:00",
        "fecha_seleccionada": "2024-03-01T10:00:00", "ultimas_camp": 30, "data": {}}
    params = entorno["plantilla"]["paginas"]["1"]["elementos"]["g1"]["configuracion"]["parametros"]
    assert params["eje"] == "depth" and params["orden"] is False and params["total_camp"] == 30


def test_generar_informe_con_opciones(tmp_path, entorno):
    gi.generar_informe(_sensor(tmp_path), "Mi_plantilla", fecha_seleccionada="2024-01-15T08:30:00",
                       ultimas_camp=4, valores={"orden": "ascendente", "total_camp": 8})
    assert entorno["context"]["fecha_seleccionada"] == "2024-01-15T08:30:00"
    assert entorno["context"]["ultimas_camp"] == 4
    params = entorno["plantilla"]["paginas"]["1"]["elementos"]["g1"]["configuracion"]["parametros"]
    assert params["orden"] is True and params["total_camp"] == 8


def test_generar_informe_rechaza_fecha_que_no_es_campana(tmp_path, entorno):
    with pytest.raises(gi.InformeError):
        gi.generar_informe(_sensor(tmp_path), "Mi_plantilla", fecha_seleccionada="2024-02-01T09:00:00")
    assert "context" not in entorno


def test_generar_informe_rechaza_imagen_inexistente(tmp_path, entorno):
    with pytest.raises(gi.InformeError):
        gi.generar_informe(_sensor(tmp_path), "Mi_plantilla", imagenes={"img1": "no_existe_xyz.png"})


def test_consola_devuelve_error_legible(tmp_path, entorno, capsys):
    codigo = gi._main([str(tmp_path / "no_existe.json"), "Mi_plantilla", str(tmp_path / "s.pdf")])
    assert codigo == 1 and "ERROR" in capsys.readouterr().err


def test_consola_escribe_el_pdf(tmp_path, entorno):
    salida = tmp_path / "sub" / "s.pdf"
    assert gi._main([str(_sensor(tmp_path)), "Mi_plantilla", str(salida)]) == 0
    assert salida.read_bytes() == b"%PDF-falso"
