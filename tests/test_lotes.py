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
    monkeypatch.setattr(lotes, "ARCHIVO_HISTORIAL", tmp_path / "lotes" / "historial.json")
    monkeypatch.setattr(lotes, "PAQUETES_DIR", tmp_path / "informes" / "_paquetes")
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


def test_validar_destinatarios():
    assert lotes.validar_destinatarios("a@x.com; b@y.es,  c@z.org") == ["a@x.com", "b@y.es", "c@z.org"]
    assert lotes.validar_destinatarios(None) == [] and lotes.validar_destinatarios(["a@x.com", " "]) == ["a@x.com"]
    with pytest.raises(lotes.LoteError):
        lotes.validar_destinatarios("a@x.com, sin-arroba")


def _pdfs(tmp_path, tamanos):
    rutas = []
    for i, tam in enumerate(tamanos):
        ruta = tmp_path / f"informe_{i}.pdf"
        ruta.write_bytes(b"x" * tam)
        rutas.append(ruta)
    return rutas


def test_empaquetar_un_zip_o_el_pdf_suelto(entorno, tmp_path):
    import zipfile
    uno = _pdfs(tmp_path, [10])
    assert lotes.empaquetar(uno, "lote") == uno
    assert lotes.empaquetar([tmp_path / "no_existe.pdf"], "lote") == []
    varios = _pdfs(tmp_path, [10, 20, 30])
    paquetes = lotes.empaquetar(varios, "lote")
    assert [p.name for p in paquetes] == ["lote.zip"]
    assert sorted(zipfile.ZipFile(paquetes[0]).namelist()) == ["informe_0.pdf", "informe_1.pdf", "informe_2.pdf"]


def test_empaquetar_reparte_segun_el_limite(entorno, tmp_path):
    import zipfile
    paquetes = lotes.empaquetar(_pdfs(tmp_path, [40, 40, 40, 150, 40]), "lote", limite_bytes=100)
    assert [p.name for p in paquetes] == ["lote_parte1.zip", "informe_2.pdf", "informe_3.pdf", "informe_4.pdf"]
    assert zipfile.ZipFile(paquetes[0]).namelist() == ["informe_0.pdf", "informe_1.pdf"]


def test_lote_con_descarga_prepara_paquete_y_anota_historial(entorno):
    a = lotes.nuevo_informe("S1.json", "P1")
    b = lotes.nuevo_informe("obra/S2.json", "ROTA")
    c = lotes.nuevo_informe("obra/S2.json", "P2")
    for informe in (a, b, c):
        lotes.anadir_informe(informe)
    assert lotes.lanzar([a["id"], b["id"], c["id"]], entrega="descarga") is True
    _esperar_fin()
    estado = lotes.estado()
    assert estado["descarga"].endswith(".zip") and estado["correo"] is None
    historial = lotes.cargar_historial()
    assert len(historial) == 1
    registro = historial[0]
    assert registro["id"] == estado["id"] and registro["origen"] == "manual" and registro["entrega"] == "descarga"
    assert registro["total"] == 3 and registro["correctos"] == 2 and len(registro["archivos"]) == 2
    assert registro["fallos"] == [{"informe": "obra/S2.json · ROTA", "detalle": "plantilla rota"}]
    assert lotes.paquete_de_ejecucion(registro["id"]).name == f"lote_{registro['id']}.zip"
    assert lotes.paquete_de_ejecucion("no-existe") is None


def test_lote_por_correo_envia_un_pdf_por_mensaje(entorno, monkeypatch):
    from utils import mailer
    enviado = {}

    def _falso_envio(destinatarios, asunto, cuerpo, partes, ruta_aviso=""):
        enviado.update(destinatarios=destinatarios, asunto=asunto, cuerpo=cuerpo, partes=partes)
        return len(partes), len(partes)

    monkeypatch.setattr(mailer, "smtp_configurado", lambda: True)
    monkeypatch.setattr(mailer, "enviar_lote", _falso_envio)
    a = lotes.nuevo_informe("S1.json", "P1")
    b = lotes.nuevo_informe("S1.json", "ROTA")
    lotes.anadir_informe(a)
    lotes.anadir_informe(b)
    assert lotes.lanzar([a["id"], b["id"]], entrega="correo", destinatarios=["a@x.com"],
                        origen="programada", tarea="Semanal")
    _esperar_fin()
    assert enviado["destinatarios"] == ["a@x.com"] and len(enviado["partes"]) == 1
    assert enviado["asunto"].startswith("IncliData: Semanal (")
    assert "Informes generados: 1 de 2" in enviado["cuerpo"] and "plantilla rota" in enviado["cuerpo"]
    registro = lotes.cargar_historial()[0]
    assert registro["correo"].startswith("Correo enviado a a@x.com") and registro["tarea"] == "Semanal"


def test_correo_sin_configurar_no_rompe_el_lote(entorno, monkeypatch):
    from utils import mailer
    monkeypatch.setattr(mailer, "smtp_configurado", lambda: False)
    a = lotes.nuevo_informe("S1.json", "P1")
    lotes.anadir_informe(a)
    assert lotes.lanzar([a["id"]], entrega="correo", destinatarios=["a@x.com"])
    _esperar_fin()
    assert lotes.estado()["correo"].startswith("Correo no enviado")
    assert lotes.cargar_historial()[0]["correctos"] == 1


def test_correo_con_muchos_informes_agrupa_en_zip(entorno, tmp_path, monkeypatch):
    from utils import mailer
    recibido = {}
    monkeypatch.setattr(mailer, "smtp_configurado", lambda: True)
    monkeypatch.setattr(mailer, "enviar_lote",
                        lambda d, a, c, partes, ruta_aviso="": (recibido.update(partes=partes), (1, 1))[1])
    pdfs = _pdfs(tmp_path, [10] * (mailer.MAX_PARTES + 1))
    trabajo = {"destinatarios": ["a@x.com"], "tarea": None, "total": len(pdfs),
               "resultados": [{"ok": True, "detalle": str(p), "informe": p.name} for p in pdfs]}
    assert lotes.enviar_por_correo(trabajo).startswith("Correo enviado")
    assert len(recibido["partes"]) == 1 and recibido["partes"][0].endswith(".zip")


def test_lanzar_rechaza_entrega_desconocida(entorno):
    with pytest.raises(lotes.LoteError):
        lotes.lanzar(["x"], entrega="paloma")


def test_historial_conserva_solo_los_mas_recientes(entorno, monkeypatch):
    monkeypatch.setattr(lotes, "MAX_HISTORIAL", 3)
    for i in range(5):
        lotes.anotar_ejecucion({"id": str(i)})
    assert [e["id"] for e in lotes.cargar_historial()] == ["4", "3", "2"]
