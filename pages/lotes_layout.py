"""
Layout de la página Lotes (impresión por lotes). Los callbacks están en pages/lotes.py.

Todos los ids llevan prefijo ``lotes-``. La lista de informes vive en disco
(``utils/lotes.py``); la página no guarda estado propio en stores.
"""
import dash_mantine_components as dmc
from dash import dcc, html
from dash_ag_grid import AgGrid
from dash_iconify import DashIconify

from utils import lotes
from utils.generar_informe import listar_plantillas


def filas_tabla(informes: list[dict]) -> list[dict]:
    """Convierte los informes guardados en filas para la tabla."""
    filas = []
    for informe in informes:
        ultimo = informe.get("ultimo") or {}
        if not ultimo:
            resultado = ""
        elif ultimo.get("ok"):
            resultado = f"Generado el {ultimo.get('cuando', '').replace('T', ' ')}"
        else:
            resultado = f"Error el {ultimo.get('cuando', '').replace('T', ' ')}: {ultimo.get('detalle', '')}"
        filas.append({
            "id": informe["id"],
            "sensor": informe.get("sensor", ""),
            "plantilla": informe.get("plantilla", ""),
            "ultimas_camp": informe.get("ultimas_camp"),
            "imagenes": ", ".join(sorted(set((informe.get("imagenes") or {}).values()))),
            "carpeta_salida": informe.get("carpeta_salida") or "informes",
            "resultado": resultado,
        })
    return filas


def layout():
    """Página Lotes: alta de informes, tabla y generación."""
    sensores = lotes.listar_sensores()
    return html.Div([
        dcc.Interval(id="lotes-intervalo", interval=1500, disabled=not lotes.en_curso()),

        dmc.Card([
            dmc.Group([
                DashIconify(icon="lucide:layers", width=18, style={"color": "var(--id-primary)"}),
                dmc.Text("Lotes de informes", fw=600, size="lg"),
            ], gap="xs"),
            dmc.Text(
                "Define una vez qué informes quieres (sensor, plantilla y logos) y genéralos todos de golpe. "
                "Cada informe se imprime con la última campaña activa del sensor.",
                size="sm", style={"color": "var(--id-text-muted)"}, mt=4),
        ], shadow="sm", radius="xl", className="id-card", mb="md"),

        dmc.Card([
            dmc.Text("Nuevo informe", fw=600, mb="sm"),
            dmc.Grid([
                dmc.GridCol(dmc.Select(
                    id="lotes-sensor", label="Sensor (archivo en data/)", data=sensores,
                    searchable=True, placeholder="Elige un sensor" if sensores else "No hay archivos .json en data/",
                    nothingFoundMessage="Sin coincidencias", allowDeselect=False,
                ), span=4),
                dmc.GridCol(dmc.Select(
                    id="lotes-plantilla", label="Plantilla", data=listar_plantillas(),
                    searchable=True, placeholder="Elige una plantilla",
                    nothingFoundMessage="Sin coincidencias", allowDeselect=False,
                ), span=4),
                dmc.GridCol(dmc.NumberInput(
                    id="lotes-ultimas", label="Últimas campañas", value=lotes.ULTIMAS_CAMP_POR_DEFECTO,
                    min=1, allowDecimal=False,
                ), span=2),
                dmc.GridCol(dmc.TextInput(
                    id="lotes-carpeta", label="Carpeta de salida", placeholder="informes (por defecto)",
                ), span=2),
            ], gutter="md"),
            html.Div(id="lotes-imagenes", style={"marginTop": "0.75rem"}),
            dmc.Group([
                dmc.Button("Añadir a la lista", id="lotes-anadir",
                           leftSection=DashIconify(icon="lucide:plus", width=16)),
            ], mt="md"),
            html.Div(id="lotes-aviso-alta", style={"marginTop": "0.75rem"}),
        ], shadow="sm", radius="xl", className="id-card", mb="md"),

        dmc.Card([
            dmc.Group([
                dmc.Text("Informes definidos", fw=600),
                dmc.Group([
                    dmc.Button("Generar seleccionados", id="lotes-generar",
                               leftSection=DashIconify(icon="lucide:printer", width=16)),
                    dmc.Button("Eliminar seleccionados", id="lotes-eliminar", variant="outline", color="red",
                               leftSection=DashIconify(icon="lucide:trash-2", width=16)),
                ], gap="xs"),
            ], justify="space-between", mb="sm"),
            AgGrid(
                id="lotes-tabla",
                className="ag-theme-quartz",
                style={"height": "360px", "width": "100%"},
                rowData=filas_tabla(lotes.cargar_informes()),
                getRowId="params.data.id",
                columnSize="responsiveSizeToFit",
                dashGridOptions={"rowSelection": "multiple", "suppressRowClickSelection": True,
                                 "localeText": {"noRowsToShow": "Todavía no hay informes. Añade el primero arriba."}},
                defaultColDef={"flex": 1, "minWidth": 90, "resizable": True, "sortable": True},
                columnDefs=[
                    {"headerName": "Sensor", "field": "sensor", "checkboxSelection": True,
                     "headerCheckboxSelection": True, "minWidth": 220},
                    {"headerName": "Plantilla", "field": "plantilla", "minWidth": 200},
                    {"headerName": "Últimas", "field": "ultimas_camp", "maxWidth": 100},
                    {"headerName": "Logos", "field": "imagenes"},
                    {"headerName": "Carpeta de salida", "field": "carpeta_salida"},
                    {"headerName": "Último resultado", "field": "resultado", "minWidth": 260,
                     "tooltipField": "resultado"},
                ],
            ),
            html.Div(id="lotes-progreso", style={"marginTop": "0.75rem"}),
        ], shadow="sm", radius="xl", className="id-card"),
    ])
