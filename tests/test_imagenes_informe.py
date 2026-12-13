"""Tests de utils/imagenes_informe.py (imágenes dinámicas elegidas al imprimir)."""
import pytest

from utils import imagenes_informe as ii

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


def _img(elem_id, modo="dinamica", nombre=None):
    elem = {"id": elem_id, "tipo": "imagen", "imagen_config": {"modo": modo},
            "geometria": {"x": 1, "y": 1, "ancho": 3, "alto": 2}}
    if nombre:
        elem["metadata"] = {"nombre": nombre}
    return elem


@pytest.fixture
def plantilla():
    return {
        "engine": "html",
        "configuracion": {"nombre_plantilla": "demo", "engine": "html", "num_paginas": 2},
        "paginas": {
            "1": {"elementos": {"a": _img("a", nombre="LOGO_CLIENTE"), "t": {"id": "t", "tipo": "texto"}}},
            "2": {"elementos": {"b": _img("b"), "e": _img("e", modo="estatica")}},
        },
        "secciones": {"s1": {"encabezado": {"elementos": {"c": _img("c", nombre="LOGO_PIE")}}}},
    }


@pytest.fixture
def carpeta(tmp_path):
    d = tmp_path / "images"
    d.mkdir()
    (d / "logo_b.png").write_bytes(PNG)
    (d / "Logo_A.JPG").write_bytes(PNG)
    (d / "notas.txt").write_text("x", encoding="utf-8")
    (d / ".gitkeep").write_text("", encoding="utf-8")
    return d


def test_huecos_dinamicos(plantilla):
    assert ii.huecos_dinamicos(plantilla) == [
        {"id": "a", "nombre": "LOGO_CLIENTE", "ubicacion": "Página 1"},
        {"id": "b", "nombre": "b", "ubicacion": "Página 2"},
        {"id": "c", "nombre": "LOGO_PIE", "ubicacion": "Encabezado o pie"},
    ]
    assert ii.huecos_dinamicos(None) == [] and ii.huecos_dinamicos({"paginas": {}}) == []


def test_listar_imagenes(carpeta, tmp_path):
    assert ii.listar_imagenes(carpeta) == ["Logo_A.JPG", "logo_b.png"]
    assert ii.listar_imagenes(tmp_path / "no_existe") == []


def test_contexto_imagenes_solo_archivos_existentes(carpeta):
    ids = [{"type": "x", "elemento": "a"}, {"type": "x", "elemento": "b"},
           {"type": "x", "elemento": "c"}, {"type": "x", "elemento": "d"}]
    valores = ["logo_b.png", None, "../secreto.png", "no_esta.png"]
    assert ii.contexto_imagenes(ids, valores, carpeta) == {"a": "logo_b.png"}
    assert ii.contexto_imagenes(None, None, carpeta) == {}


def test_seleccion_inicial():
    memoria = {"demo": {"a": "logo_b.png", "b": "borrada.png"}}
    disponibles = ["logo_b.png"]
    assert ii.seleccion_inicial("a", "demo", memoria, disponibles) == "logo_b.png"
    assert ii.seleccion_inicial("b", "demo", memoria, disponibles) is None
    assert ii.seleccion_inicial("a", "otra", memoria, disponibles) is None
    assert ii.seleccion_inicial("a", "demo", None, disponibles) is None


def test_motor_pinta_la_imagen_elegida(plantilla, carpeta, monkeypatch):
    """El contexto que construye Graficar hace que el motor real incluya la imagen."""
    import engines.html_engine as motor
    from utils.report_engine import generate_preview_html_from_state

    monkeypatch.setattr(motor, "_IMAGES_DIR", carpeta)
    contexto = {"sensor": "s", "sensores": ["s"], "data": {}}
    assert "<img" not in generate_preview_html_from_state(plantilla, dict(contexto))
    contexto["imagenes_dinamicas"] = ii.contexto_imagenes(
        [{"type": "x", "elemento": "a"}], ["logo_b.png"], carpeta
    )
    html = generate_preview_html_from_state(plantilla, contexto)
    assert html.count("<img") == 1 and "logo_b.png" in html


def test_carpeta_coincide_con_la_del_motor():
    import engines.html_engine as motor

    assert ii.IMAGES_DIR == motor._IMAGES_DIR
