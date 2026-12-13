"""
Layout de la página Lotes (impresión por lotes). Los callbacks están en pages/lotes.py.

Todos los ids llevan prefijo ``lotes-``. La lista de informes vive en disco
(``utils/lotes.py``); la página no guarda estado propio en stores.
"""
import dash_mantine_components as dmc
from dash import dcc, html
from dash_ag_grid import AgGrid
from dash_iconify import DashIconify

from utils import lotes, lotes_limpieza, lotes_programador, mailer
from utils.generar_informe import listar_plantillas

TEXTO_PROGRAMAR = "Programar los informes marcados"
TEXTO_GUARDAR = "Guardar cambios de la tarea"
_OPCIONES_TABLA = {"rowSelection": "multiple", "suppressRowClickSelection": True}
_COLUMNA = {"flex": 1, "minWidth": 90, "resizable": True, "sortable": True}


def _fecha(iso: str | None) -> str:
    return (iso or "").replace("T", " ")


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


def filas_tareas(tareas: list[dict]) -> list[dict]:
    """Convierte las tareas programadas en filas para su tabla."""
    from datetime import datetime
    ahora = datetime.now()
    filas = []
    for tarea in tareas:
        proximo = lotes_programador.proximo_turno(tarea, ahora) if tarea.get("activa", True) else None
        filas.append({
            "id": tarea["id"],
            "nombre": tarea.get("nombre", ""),
            "informes": len(tarea.get("informes") or []),
            "dias": ", ".join(lotes_programador.DIAS[d][:3] for d in tarea.get("dias") or []),
            "hora": ", ".join(lotes_programador.horas_de(tarea)),
            "correo": ", ".join(tarea.get("destinatarios") or []),
            "archivos": (tarea.get("nombre_archivo") or "Un único PDF") if tarea.get("unir") else "Separados",
            "estado": "Activa" if tarea.get("activa", True) else "En pausa",
            "proximo": proximo.strftime("%d/%m/%Y %H:%M") if proximo else "",
        })
    return filas


def filas_historial(ejecuciones: list[dict]) -> list[dict]:
    """Convierte el historial en filas para su tabla (las 200 ejecuciones más recientes)."""
    filas = []
    for ejecucion in ejecuciones[:200]:
        fallos = ejecucion.get("fallos") or []
        if ejecucion.get("nota"):
            resultado = ejecucion["nota"]
        else:
            resultado = f"{ejecucion.get('correctos', 0)} de {ejecucion.get('total', 0)} generados"
            if fallos:
                resultado += ". Fallos: " + "; ".join(f"{f['informe']} ({f['detalle']})" for f in fallos)
        filas.append({
            "id": ejecucion.get("id"),
            "inicio": _fecha(ejecucion.get("inicio")),
            "origen": "Programada" if ejecucion.get("origen") == "programada" else "Manual",
            "tarea": ejecucion.get("tarea") or "",
            "resultado": resultado,
            "correo": ejecucion.get("correo") or "",
        })
    return filas


def aviso_correo():
    """Aviso visible cuando el correo no está configurado en el servidor."""
    if mailer.smtp_configurado():
        return []
    return dmc.Alert(
        "El envío por correo no está configurado en este equipo (faltan los datos SMTP en el archivo .env). "
        "Hasta entonces los informes se generan, pero no se envían.",
        color="orange", radius="md")


def texto_ocupacion() -> str:
    """Frase con lo que ocupan los informes guardados y el resultado de la última limpieza."""
    numero, total = lotes_limpieza.ocupacion()
    texto = f"Ahora hay {numero} archivo(s) guardados, {total / 1024 ** 2:.1f} MB."
    ultima = lotes_limpieza.cargar_config().get("ultima")
    if ultima:
        texto += (f" Última limpieza: {_fecha(ultima.get('cuando'))}, {ultima.get('borrados', 0)} archivo(s) "
                  f"borrados ({ultima.get('bytes', 0) / 1024 ** 2:.1f} MB).")
    return texto


def _tarjeta_limpieza():
    config = lotes_limpieza.cargar_config()
    return dmc.Card([
        dmc.Text("Limpieza de informes guardados", fw=600),
        dmc.Text(
            "Los PDF y paquetes de la carpeta informes/ se borran solos una vez al día cuando superan la "
            "antigüedad indicada. Si aun así la carpeta pasa del tope de tamaño, se borran los más antiguos "
            "hasta volver a estar por debajo. Las carpetas de salida personalizadas no se tocan.",
            size="sm", style={"color": "var(--id-text-muted)"}, mt=4, mb="sm"),
        dmc.Grid([
            dmc.GridCol(dmc.Switch(id="lotes-limpieza-activa", label="Limpieza automática diaria",
                                   checked=bool(config["activa"])), span=3),
            dmc.GridCol(dmc.NumberInput(id="lotes-limpieza-dias", label="Conservar durante (días)",
                                        value=config["dias"], min=1, allowDecimal=False), span=3),
            dmc.GridCol(dmc.NumberInput(id="lotes-limpieza-tope", label="Tope de tamaño (GB)",
                                        value=config["tope_gb"], min=0.1, step=0.5, decimalScale=1), span=3),
        ], gutter="md", align="flex-end"),
        dmc.Group([
            dmc.Button("Guardar configuración", id="lotes-limpieza-guardar",
                       leftSection=DashIconify(icon="lucide:save", width=16)),
            dmc.Button("Limpiar ahora", id="lotes-limpieza-ahora", variant="outline",
                       leftSection=DashIconify(icon="lucide:eraser", width=16)),
        ], mt="md", gap="xs"),
        dmc.Text(texto_ocupacion(), id="lotes-limpieza-estado", size="sm", mt="sm",
                 style={"color": "var(--id-text-muted)"}),
        html.Div(id="lotes-limpieza-aviso", style={"marginTop": "0.5rem"}),
    ], shadow="sm", radius="xl", className="id-card")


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
                style={"height": "300px", "width": "100%"},
                rowData=filas_tabla(lotes.cargar_informes()),
                getRowId="params.data.id",
                columnSize="responsiveSizeToFit",
                dashGridOptions={**_OPCIONES_TABLA,
                                 "localeText": {"noRowsToShow": "Todavía no hay informes. Añade el primero arriba."}},
                defaultColDef=_COLUMNA,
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
            dmc.Grid([
                dmc.GridCol([
                    dmc.Text("Al generar", size="sm", fw=500, mb=4),
                    dmc.SegmentedControl(
                        id="lotes-entrega", value="descarga",
                        data=[{"label": "Descargar al terminar", "value": "descarga"},
                              {"label": "Enviar por correo", "value": "correo"},
                              {"label": "Solo guardar en el servidor", "value": "carpeta"}],
                    ),
                ], span=5),
                dmc.GridCol([
                    dmc.Text("Archivos", size="sm", fw=500, mb=4),
                    dmc.SegmentedControl(
                        id="lotes-unir", value="separados",
                        data=[{"label": "Un PDF por informe", "value": "separados"},
                              {"label": "Todo en un único PDF", "value": "unido"}],
                    ),
                ], span=3),
                dmc.GridCol(dmc.TextInput(
                    id="lotes-destinatarios", label="Destinatarios (si se envía por correo)",
                    placeholder="nombre@empresa.com, otra@empresa.com",
                ), span=4),
                dmc.GridCol(dmc.TextInput(
                    id="lotes-nombre-unido", label="Nombre del PDF único (opcional)",
                    placeholder="Informe_inclinometros_{fecha}",
                    description="Solo se usa con \"Todo en un único PDF\". {fecha} se sustituye por la fecha del día.",
                ), span=5),
            ], gutter="md", mt="md", align="flex-end"),
            html.Div(id="lotes-progreso", style={"marginTop": "0.75rem"}),
            dcc.Download(id="lotes-descarga"),
            dcc.Store(id="lotes-descargado"),
        ], shadow="sm", radius="xl", className="id-card", mb="md"),

        dmc.Card([
            dmc.Text("Programación", fw=600),
            dmc.Text(
                "Una tarea genera cada semana, los días y a la hora que indiques, los informes que tengas marcados "
                "en la tabla de arriba. Funciona mientras IncliData esté arrancado; si a esa hora estaba parado, "
                "la ejecución queda anotada en el historial como no realizada.",
                size="sm", style={"color": "var(--id-text-muted)"}, mt=4, mb="sm"),
            html.Div(aviso_correo(), style={"marginBottom": "0.75rem"}),
            dmc.Grid([
                dmc.GridCol(dmc.TextInput(id="lotes-tarea-nombre", label="Nombre de la tarea",
                                          placeholder="Informe semanal"), span=3),
                dmc.GridCol(dmc.MultiSelect(
                    id="lotes-tarea-dias", label="Días",
                    data=[{"value": str(i), "label": dia} for i, dia in enumerate(lotes_programador.DIAS)],
                    placeholder="Elige los días",
                ), span=3),
                dmc.GridCol(dmc.TextInput(
                    id="lotes-tarea-horas", label="Horas (varias, separadas por comas)", value="08:00",
                    placeholder="08:00, 14:00",
                ), span=3),
                dmc.GridCol(dmc.TextInput(
                    id="lotes-tarea-destinatarios", label="Enviar por correo a (opcional)",
                    placeholder="nombre@empresa.com",
                ), span=3),
            ], gutter="md"),
            dmc.Grid([
                dmc.GridCol(dmc.Switch(id="lotes-tarea-unir", label="Entregar todos los informes en un único PDF",
                                       checked=False), span=4),
                dmc.GridCol(dmc.TextInput(
                    id="lotes-tarea-nombre-unido", label="Nombre del PDF único (opcional)",
                    placeholder="Informe_semanal_{fecha}",
                ), span=4),
            ], gutter="md", mt="sm", align="flex-end"),
            dcc.Store(id="lotes-tarea-editando"),
            dmc.Group([
                dmc.Button(TEXTO_PROGRAMAR, id="lotes-tarea-anadir",
                           leftSection=DashIconify(icon="lucide:calendar-plus", width=16)),
                dmc.Button("Cancelar edición", id="lotes-tarea-cancelar", variant="subtle",
                           style={"display": "none"}),
                dmc.Button("Editar tarea marcada", id="lotes-tarea-editar", variant="outline",
                           leftSection=DashIconify(icon="lucide:pencil", width=16)),
                dmc.Button("Pausar o reanudar", id="lotes-tarea-pausar", variant="outline",
                           leftSection=DashIconify(icon="lucide:pause", width=16)),
                dmc.Button("Eliminar tareas", id="lotes-tarea-eliminar", variant="outline", color="red",
                           leftSection=DashIconify(icon="lucide:trash-2", width=16)),
            ], mt="md", gap="xs"),
            html.Div(id="lotes-tarea-aviso", style={"marginTop": "0.75rem"}),
            AgGrid(
                id="lotes-tareas",
                className="ag-theme-quartz",
                style={"height": "220px", "width": "100%", "marginTop": "0.75rem"},
                rowData=filas_tareas(lotes_programador.cargar_tareas()),
                getRowId="params.data.id",
                columnSize="responsiveSizeToFit",
                dashGridOptions={**_OPCIONES_TABLA, "localeText": {"noRowsToShow": "No hay tareas programadas."}},
                defaultColDef=_COLUMNA,
                columnDefs=[
                    {"headerName": "Tarea", "field": "nombre", "checkboxSelection": True,
                     "headerCheckboxSelection": True, "minWidth": 200},
                    {"headerName": "Informes", "field": "informes", "maxWidth": 110},
                    {"headerName": "Días", "field": "dias"},
                    {"headerName": "Horas", "field": "hora", "tooltipField": "hora"},
                    {"headerName": "Correo", "field": "correo", "tooltipField": "correo"},
                    {"headerName": "Archivos", "field": "archivos", "maxWidth": 140},
                    {"headerName": "Estado", "field": "estado", "maxWidth": 120},
                    {"headerName": "Próxima ejecución", "field": "proximo", "minWidth": 160},
                ],
            ),
        ], shadow="sm", radius="xl", className="id-card", mb="md"),

        dmc.Card([
            dmc.Group([
                dmc.Text("Historial", fw=600),
                dmc.Group([
                    dmc.Button("Actualizar", id="lotes-historial-actualizar", variant="outline",
                               leftSection=DashIconify(icon="lucide:refresh-cw", width=16)),
                    dmc.Button("Descargar los informes de la ejecución marcada", id="lotes-historial-descargar",
                               variant="outline", leftSection=DashIconify(icon="lucide:download", width=16)),
                ], gap="xs"),
            ], justify="space-between", mb="sm"),
            html.Div(id="lotes-historial-aviso", style={"marginBottom": "0.5rem"}),
            AgGrid(
                id="lotes-historial",
                className="ag-theme-quartz",
                style={"height": "300px", "width": "100%"},
                rowData=filas_historial(lotes.cargar_historial()),
                getRowId="params.data.id",
                columnSize="responsiveSizeToFit",
                dashGridOptions={"rowSelection": "single",
                                 "localeText": {"noRowsToShow": "Todavía no se ha generado ningún lote."}},
                defaultColDef=_COLUMNA,
                columnDefs=[
                    {"headerName": "Cuándo", "field": "inicio", "checkboxSelection": True, "minWidth": 190},
                    {"headerName": "Origen", "field": "origen", "maxWidth": 130},
                    {"headerName": "Tarea", "field": "tarea"},
                    {"headerName": "Resultado", "field": "resultado", "minWidth": 280, "tooltipField": "resultado"},
                    {"headerName": "Correo", "field": "correo", "minWidth": 200, "tooltipField": "correo"},
                ],
            ),
            dcc.Download(id="lotes-historial-descarga"),
        ], shadow="sm", radius="xl", className="id-card", mb="md"),

        _tarjeta_limpieza(),
    ])
