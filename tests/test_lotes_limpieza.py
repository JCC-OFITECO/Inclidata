"""Tests de utils/lotes_limpieza.py: limpieza de la carpeta de informes."""
import os
from datetime import datetime, timedelta

import pytest

from utils import lotes
from utils import lotes_limpieza as limpieza

AHORA = datetime(2026, 12, 13, 12, 0)


@pytest.fixture
def carpeta(tmp_path, monkeypatch):
    informes = tmp_path / "informes"
    informes.mkdir()
    monkeypatch.setattr(lotes, "SALIDA_POR_DEFECTO", informes)
    monkeypatch.setattr(limpieza, "ARCHIVO_CONFIG", tmp_path / "lotes" / "config.json")
    monkeypatch.setattr(lotes, "_trabajo", None)
    return informes


def _archivo(ruta, dias_atras, tamano=10):
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_bytes(b"x" * tamano)
    momento = (AHORA - timedelta(days=dias_atras)).timestamp()
    os.utime(ruta, (momento, momento))
    return ruta


def test_config_por_defecto_y_validacion(carpeta):
    assert limpieza.cargar_config() == {"activa": True, "dias": 30, "tope_gb": 2.0, "ultima": None}
    guardada = limpieza.guardar_config(False, "15", "0.5")
    assert (guardada["activa"], guardada["dias"], guardada["tope_gb"]) == (False, 15, 0.5)
    assert limpieza.cargar_config()["dias"] == 15
    for dias, tope in ((0, 1), ("x", 1), (5, 0), (5, None)):
        with pytest.raises(lotes.LoteError):
            limpieza.guardar_config(True, dias, tope)


def test_borra_solo_lo_antiguo_y_solo_pdf_y_zip(carpeta):
    viejo = _archivo(carpeta / "viejo.pdf", 40)
    paquete = _archivo(carpeta / "_paquetes" / "viejo.zip", 31)
    unido = _archivo(carpeta / "_unidos" / "20261101_080000" / "Informe.pdf", 42)
    reciente = _archivo(carpeta / "reciente.pdf", 5)
    otro = _archivo(carpeta / "notas.txt", 400)
    resultado = limpieza.limpiar(AHORA)
    assert resultado["borrados"] == 3 and resultado["bytes"] == 30
    assert not viejo.exists() and not paquete.exists() and not unido.exists()
    assert not unido.parent.exists() and (carpeta / "_paquetes").exists()
    assert reciente.exists() and otro.exists()
    assert limpieza.cargar_config()["ultima"]["borrados"] == 3
    assert limpieza.ocupacion() == (1, 10)


def test_tope_de_tamano_borra_los_mas_antiguos(carpeta, monkeypatch):
    a = _archivo(carpeta / "a.pdf", 3, 400)
    b = _archivo(carpeta / "b.pdf", 2, 400)
    c = _archivo(carpeta / "c.pdf", 1, 400)
    limpieza.guardar_config(True, 30, 800 / 1024 ** 3)
    resultado = limpieza.limpiar(AHORA)
    assert resultado["borrados"] == 1 and not a.exists() and b.exists() and c.exists()


def test_no_toca_fuera_de_la_carpeta(carpeta, tmp_path):
    fuera = _archivo(tmp_path / "otra" / "viejo.pdf", 400)
    limpieza.limpiar(AHORA)
    assert fuera.exists()


def test_no_limpia_con_un_lote_en_curso(carpeta, monkeypatch):
    viejo = _archivo(carpeta / "viejo.pdf", 40)
    monkeypatch.setattr(lotes, "_trabajo", {"fase": "en curso", "resultados": []})
    with pytest.raises(lotes.LoteError):
        limpieza.limpiar(AHORA)
    assert limpieza.limpiar_si_toca(AHORA) is None and viejo.exists()


def test_automatica_una_vez_al_dia_y_respeta_desactivada(carpeta):
    _archivo(carpeta / "viejo.pdf", 40)
    assert limpieza.limpiar_si_toca(AHORA)["borrados"] == 1
    _archivo(carpeta / "otro_viejo.pdf", 40)
    assert limpieza.limpiar_si_toca(AHORA + timedelta(hours=3)) is None
    assert limpieza.limpiar_si_toca(AHORA + timedelta(days=1))["borrados"] == 1
    limpieza.guardar_config(False, 30, 2)
    _archivo(carpeta / "tercero.pdf", 40)
    assert limpieza.limpiar_si_toca(AHORA + timedelta(days=2)) is None
    assert (carpeta / "tercero.pdf").exists()
