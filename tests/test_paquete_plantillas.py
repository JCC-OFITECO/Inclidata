"""Tests del importador de paquetes de plantillas (utils/paquete_plantillas.py)."""
import json
import zipfile
from pathlib import Path

import pytest

from utils import paquete_plantillas as pp

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


def _plantilla(nombre="demo", script="html/grafico_x.py", funcion="mi_funcion", imagen="assets/logo.png"):
    return {
        "engine": "html",
        "configuracion": {"nombre_plantilla": nombre, "engine": "html"},
        "paginas": {
            "1": {
                "elementos": {
                    "g1": {"tipo": "grafico", "configuracion": {"script": script}},
                    "t1": {"tipo": "tabla", "cuadricula": {"columnas": [{"origen": {"funcion": funcion}}]}},
                    "i1": {"tipo": "imagen", "imagen": {"ruta_nueva": imagen}, "contenido": {"src": ""}},
                    "i2": {"tipo": "imagen", "contenido": {"src": "data:image/png;base64,AAAA"}},
                }
            }
        },
    }


@pytest.fixture
def entorno(tmp_path):
    """Instalación mínima: carpetas de plantillas, gráficos y funciones de tabla."""
    plantillas = tmp_path / "biblioteca_plantillas" / "html"
    graficos = tmp_path / "biblioteca_graficos"
    funciones = tmp_path / "biblioteca_tablas" / "funciones"
    (graficos / "html").mkdir(parents=True)
    funciones.mkdir(parents=True)
    plantillas.mkdir(parents=True)
    (graficos / "html" / "grafico_x.py").write_text("# script", encoding="utf-8")
    (funciones / "mi_funcion.py").write_text("# funcion", encoding="utf-8")
    return {"plantillas_dir": plantillas, "graficos_dir": graficos, "funciones_dir": funciones}


@pytest.fixture
def carpeta_origen(tmp_path):
    """Carpeta de plantilla tal como vive en Maketator, con una imagen en assets/."""
    carpeta = tmp_path / "origen" / "demo"
    (carpeta / "assets").mkdir(parents=True)
    (carpeta / "demo.json").write_text(json.dumps(_plantilla()), encoding="utf-8")
    (carpeta / "assets" / "logo.png").write_bytes(PNG)
    return carpeta


def _zip_a_mano(ruta, archivos, manifest=None):
    """Escribe un zip con ``archivos`` y un manifiesto coherente salvo que se pase otro."""
    if manifest is None:
        manifest = {
            "formato": pp.FORMATO, "version_formato": pp.VERSION_FORMATO, "nombre": "demo", "engine": "html",
            "archivos": [{"ruta": r, "sha256": pp._sha256(d), "bytes": len(d)} for r, d in archivos.items()],
        }
    with zipfile.ZipFile(ruta, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        for r, d in archivos.items():
            zf.writestr(r, d)
    return ruta


def test_crear_e_importar_ida_y_vuelta(tmp_path, entorno, carpeta_origen):
    paquete = tmp_path / "demo.zip"
    manifest = pp.crear_paquete(carpeta_origen, paquete, origen={"aplicacion": "maketator_web"})
    assert manifest["scripts"] == {"graficos": ["html/grafico_x.py"], "tablas": ["mi_funcion"]}
    assert [a["ruta"] for a in manifest["archivos"]] == ["plantilla/assets/logo.png", "plantilla/demo.json"]

    informe = pp.inspeccionar_paquete(paquete, **entorno)
    assert informe.instalable and not informe.avisos and not informe.ya_existe

    pp.importar_paquete(paquete, **entorno)
    destino = entorno["plantillas_dir"] / "demo"
    # El JSON llega byte a byte y la imagen queda donde la plantilla la espera
    assert (destino / "demo.json").read_bytes() == (carpeta_origen / "demo.json").read_bytes()
    assert (destino / "assets" / "logo.png").read_bytes() == PNG
    # No quedan carpetas temporales
    assert [p.name for p in entorno["plantillas_dir"].iterdir()] == ["demo"]


def test_no_sobrescribe_sin_permiso(tmp_path, entorno, carpeta_origen):
    paquete = tmp_path / "demo.zip"
    pp.crear_paquete(carpeta_origen, paquete)
    pp.importar_paquete(paquete, **entorno)
    (entorno["plantillas_dir"] / "demo" / "local.txt").write_text("x", encoding="utf-8")
    with pytest.raises(pp.PaqueteInvalido, match="ya existe"):
        pp.importar_paquete(paquete, **entorno)
    assert (entorno["plantillas_dir"] / "demo" / "local.txt").exists()
    pp.importar_paquete(paquete, sobrescribir=True, **entorno)
    assert not (entorno["plantillas_dir"] / "demo" / "local.txt").exists()


def test_script_faltante_impide_importar(tmp_path, entorno, carpeta_origen):
    (entorno["funciones_dir"] / "mi_funcion.py").unlink()
    paquete = tmp_path / "demo.zip"
    pp.crear_paquete(carpeta_origen, paquete)
    informe = pp.inspeccionar_paquete(paquete, **entorno)
    assert informe.scripts_faltantes == ["tabla: mi_funcion"] and not informe.instalable
    with pytest.raises(pp.PaqueteInvalido, match="re-trasplantar"):
        pp.importar_paquete(paquete, **entorno)
    assert not (entorno["plantillas_dir"] / "demo").exists()


def test_imagen_ausente_es_aviso_no_error(tmp_path, entorno, carpeta_origen):
    (carpeta_origen / "assets" / "logo.png").unlink()
    paquete = tmp_path / "demo.zip"
    pp.crear_paquete(carpeta_origen, paquete)
    informe = pp.inspeccionar_paquete(paquete, **entorno)
    assert informe.imagenes_faltantes == ["assets/logo.png"] and informe.instalable and informe.avisos


def test_crear_recoge_imagen_de_carpeta_externa(tmp_path, entorno, carpeta_origen):
    (carpeta_origen / "assets" / "logo.png").unlink()
    externas = tmp_path / "images"
    externas.mkdir()
    (externas / "logo.png").write_bytes(PNG)
    paquete = tmp_path / "demo.zip"
    pp.crear_paquete(carpeta_origen, paquete, carpetas_imagenes=[externas])
    informe = pp.inspeccionar_paquete(paquete, **entorno)
    assert not informe.imagenes_faltantes and "plantilla/assets/logo.png" in informe.archivos


def test_suma_alterada(tmp_path, entorno, carpeta_origen):
    paquete = tmp_path / "demo.zip"
    manifest = pp.crear_paquete(carpeta_origen, paquete)
    alterado = tmp_path / "alterado.zip"
    with zipfile.ZipFile(alterado, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        zf.writestr("plantilla/demo.json", json.dumps(_plantilla(script="html/otro.py")))
        zf.writestr("plantilla/assets/logo.png", PNG)
    informe = pp.inspeccionar_paquete(alterado, **entorno)
    assert any("SHA-256" in e for e in informe.errores)
    with pytest.raises(pp.PaqueteInvalido):
        pp.importar_paquete(alterado, **entorno)


@pytest.mark.parametrize("ruta", ["../fuera.json", "/abs.json", "plantilla/../../x.json", "plantilla\\x.json", "C:/x.json"])
def test_rutas_peligrosas_rechazadas(tmp_path, entorno, ruta):
    archivos = {"plantilla/demo.json": json.dumps(_plantilla()).encode(), ruta: b"{}"}
    paquete = _zip_a_mano(tmp_path / "malo.zip", archivos)
    informe = pp.inspeccionar_paquete(paquete, **entorno)
    assert any("no permitida" in e for e in informe.errores)
    with pytest.raises(pp.PaqueteInvalido):
        pp.importar_paquete(paquete, **entorno)
    assert not list(tmp_path.glob("fuera.json")) and not (entorno["plantillas_dir"] / "demo").exists()


def test_codigo_no_viaja_en_el_paquete(tmp_path, entorno):
    archivos = {
        "plantilla/demo.json": json.dumps(_plantilla()).encode(),
        "plantilla/assets/logo.png": PNG,
        "plantilla/assets/script.py": b"print('x')",
    }
    informe = pp.inspeccionar_paquete(_zip_a_mano(tmp_path / "p.zip", archivos), **entorno)
    assert any("no admitido" in e and "script.py" in e for e in informe.errores)


@pytest.mark.parametrize(
    "cambio, texto",
    [
        ({"formato": "otro"}, "Formato de paquete desconocido"),
        ({"version_formato": 2}, "Versión de formato no admitida"),
        ({"engine": "dinamico"}, "solo usa el motor html"),
        ({"nombre": "../demo"}, "Nombre de plantilla no válido"),
    ],
)
def test_manifiesto_invalido(tmp_path, entorno, cambio, texto):
    archivos = {"plantilla/demo.json": json.dumps(_plantilla()).encode(), "plantilla/assets/logo.png": PNG}
    manifest = {
        "formato": pp.FORMATO, "version_formato": pp.VERSION_FORMATO, "nombre": "demo", "engine": "html",
        "archivos": [{"ruta": r, "sha256": pp._sha256(d), "bytes": len(d)} for r, d in archivos.items()],
        **cambio,
    }
    informe = pp.inspeccionar_paquete(_zip_a_mano(tmp_path / "p.zip", archivos, manifest), **entorno)
    assert any(texto in e for e in informe.errores), informe.errores


def test_no_es_zip_y_sin_manifiesto(tmp_path, entorno):
    falso = tmp_path / "falso.zip"
    falso.write_text("no soy un zip", encoding="utf-8")
    assert any("zip legible" in e for e in pp.inspeccionar_paquete(falso, **entorno).errores)
    vacio = tmp_path / "vacio.zip"
    with zipfile.ZipFile(vacio, "w") as zf:
        zf.writestr("plantilla/demo.json", "{}")
    assert any("manifest.json" in e for e in pp.inspeccionar_paquete(vacio, **entorno).errores)


def test_referencias_de_plantilla_ignora_incrustadas_y_otros_usos():
    plantilla = _plantilla()
    # 'funcion' y 'script' fuera de origen/configuracion no son referencias a scripts
    plantilla["paginas"]["1"]["elementos"]["x"] = {"tipo": "texto", "funcion": "no_es_script", "script": "tampoco"}
    refs = pp.referencias_de_plantilla(plantilla)
    assert refs == {"graficos": ["html/grafico_x.py"], "tablas": ["mi_funcion"], "imagenes": ["assets/logo.png"]}


def test_absolutizar_imagenes(carpeta_origen):
    plantilla = _plantilla()
    elementos = plantilla["paginas"]["1"]["elementos"]
    elementos["i3"] = {"tipo": "imagen", "contenido": {"src": "assets/logo.png"}}
    elementos["i4"] = {"tipo": "imagen", "imagen": {"ruta_nueva": "assets/no_existe.png"}}
    elementos["i5"] = {"tipo": "imagen", "imagen": {"ruta_nueva": "../demo/assets/logo.png"}}
    assert pp.absolutizar_imagenes(plantilla, carpeta_origen) == 2
    esperado = str((carpeta_origen / "assets" / "logo.png").resolve())
    assert elementos["i1"]["imagen"]["ruta_nueva"] == esperado and Path(esperado).is_absolute()
    assert elementos["i3"]["contenido"]["src"] == esperado
    # Incrustadas, inexistentes y rutas con '..' quedan como estaban
    assert elementos["i2"]["contenido"]["src"].startswith("data:")
    assert elementos["i4"]["imagen"]["ruta_nueva"] == "assets/no_existe.png"
    assert elementos["i5"]["imagen"]["ruta_nueva"] == "../demo/assets/logo.png"
    # Idempotente: una segunda pasada no cambia nada
    assert pp.absolutizar_imagenes(plantilla, carpeta_origen) == 0


def test_motor_pinta_imagen_absolutizada_desde_estado(carpeta_origen):
    """El render desde estado (el que usa Graficar) incluye la imagen tras absolutizar."""
    from utils.report_engine import generate_preview_html_from_state

    plantilla = {
        "engine": "html",
        "configuracion": {"nombre_plantilla": "demo", "engine": "html", "num_paginas": 1},
        "paginas": {"1": {"elementos": {"i1": {
            "id": "i1", "tipo": "imagen", "geometria": {"x": 1, "y": 1, "ancho": 3, "alto": 2},
            "imagen": {"ruta_nueva": "assets/logo.png"}, "contenido": {"src": ""},
        }}}},
    }
    contexto = {"sensor": "s", "sensores": ["s"], "data": {}}
    assert "<img" not in generate_preview_html_from_state(plantilla, contexto)
    pp.absolutizar_imagenes(plantilla, carpeta_origen)
    html = generate_preview_html_from_state(plantilla, contexto)
    assert "<img" in html and "logo.png" in html


def test_consola(tmp_path, carpeta_origen, capsys, monkeypatch, entorno):
    monkeypatch.setattr(pp, "PLANTILLAS_HTML_DIR", entorno["plantillas_dir"])
    monkeypatch.setattr(pp, "GRAFICOS_DIR", entorno["graficos_dir"])
    monkeypatch.setattr(pp, "TABLAS_FUNCIONES_DIR", entorno["funciones_dir"])
    paquete = tmp_path / "demo.zip"
    assert pp.main(["crear", str(carpeta_origen), str(paquete)]) == 0
    assert pp.main(["inspeccionar", str(paquete)]) == 0
    assert pp.main(["importar", str(paquete)]) == 0
    assert pp.main(["importar", str(paquete)]) == 1
    assert "ya existe" in capsys.readouterr().out
    assert (entorno["plantillas_dir"] / "demo" / "demo.json").is_file()


def test_plantillas_reales_del_repositorio_son_empaquetables(tmp_path):
    """Las plantillas html versionadas se empaquetan y sus scripts existen en esta instalación."""
    carpetas = sorted(p for p in pp.PLANTILLAS_HTML_DIR.iterdir() if (p / f"{p.name}.json").is_file())
    assert carpetas
    for carpeta in carpetas:
        paquete = tmp_path / f"{carpeta.name}.zip"
        pp.crear_paquete(carpeta, paquete)
        informe = pp.inspeccionar_paquete(paquete, plantillas_dir=tmp_path / "destino")
        assert not informe.errores, (carpeta.name, informe.errores)
        assert not informe.scripts_faltantes, (carpeta.name, informe.scripts_faltantes)
