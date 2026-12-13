"""Imágenes dinámicas de los informes: huecos de imagen que se eligen al imprimir.

En las plantillas de Maketator un elemento ``imagen`` con ``imagen_config.modo ==
"dinamica"`` no lleva la imagen dentro: el motor pinta el archivo de la carpeta
``images/`` cuyo nombre reciba en ``context["imagenes_dinamicas"][id_elemento]``.
Este módulo da a Graficar lo necesario para ofrecer esa elección y pasarla al motor.
No modifica plantillas ni toca el motor.
"""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

# Misma carpeta que usa el motor (engines/html_engine.py: _IMAGES_DIR).
IMAGES_DIR = Path(__file__).resolve().parent.parent / "images"
EXTENSIONES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")


def huecos_dinamicos(plantilla: dict | None) -> list[dict]:
    """Devuelve los elementos de imagen en modo dinámico de una plantilla.

    Recorre páginas y secciones (encabezados y pies). Cada hueco es
    ``{"id": ..., "nombre": ..., "ubicacion": ...}``; no se repiten ids.
    """
    huecos: list[dict] = []
    vistos: set[str] = set()

    def _recorrer(nodo, ubicacion: str) -> None:
        if isinstance(nodo, dict):
            if nodo.get("tipo") == "imagen" and (nodo.get("imagen_config") or {}).get("modo") == "dinamica":
                elem_id = nodo.get("id")
                if isinstance(elem_id, str) and elem_id and elem_id not in vistos:
                    vistos.add(elem_id)
                    nombre = (nodo.get("metadata") or {}).get("nombre") or elem_id
                    huecos.append({"id": elem_id, "nombre": str(nombre), "ubicacion": ubicacion})
            for valor in nodo.values():
                _recorrer(valor, ubicacion)
        elif isinstance(nodo, list):
            for valor in nodo:
                _recorrer(valor, ubicacion)

    plantilla = plantilla or {}
    paginas = plantilla.get("paginas")
    if isinstance(paginas, dict):
        for num, pagina in paginas.items():
            _recorrer(pagina, f"Página {num}")
    elif isinstance(paginas, list):
        for i, pagina in enumerate(paginas, start=1):
            _recorrer(pagina, f"Página {i}")
    _recorrer(plantilla.get("secciones"), "Encabezado o pie")
    return huecos


def listar_imagenes(carpeta: Path | None = None) -> list[str]:
    """Nombres de archivo de imagen disponibles en ``images/``, ordenados."""
    carpeta = carpeta or IMAGES_DIR
    if not carpeta.is_dir():
        return []
    return sorted(
        (p.name for p in carpeta.iterdir() if p.is_file() and p.suffix.lower() in EXTENSIONES),
        key=str.lower,
    )


def contexto_imagenes(ids: list | None, valores: list | None, carpeta: Path | None = None) -> dict[str, str]:
    """Construye ``context["imagenes_dinamicas"]`` a partir de los selectores del diálogo.

    Args:
        ids: ids de componente de los selectores (dicts con la clave ``"elemento"``).
        valores: valor elegido en cada selector, en el mismo orden.

    Solo incluye elecciones que sean un nombre de archivo simple existente en ``images/``.
    """
    carpeta = carpeta or IMAGES_DIR
    disponibles = set(listar_imagenes(carpeta))
    resultado: dict[str, str] = {}
    for comp_id, valor in zip(ids or [], valores or []):
        elem_id = comp_id.get("elemento") if isinstance(comp_id, dict) else None
        if not elem_id or not isinstance(valor, str) or not valor:
            continue
        if valor in disponibles:
            resultado[str(elem_id)] = valor
        else:
            logger.warning("Imagen elegida no disponible en images/: %r", valor)
    return resultado


def seleccion_inicial(hueco_id: str, nombre_plantilla: str | None, memoria: dict | None,
                      disponibles: list[str]) -> str | None:
    """Última imagen elegida para ese hueco en esa plantilla, si sigue existiendo."""
    recordada = ((memoria or {}).get(nombre_plantilla or "") or {}).get(hueco_id)
    return recordada if recordada in disponibles else None
