"""
Layout de la pagina IPI. Separado de los callbacks (ver pages/ipi.py).

Contrato del store ipi-tubo (dcc.Store, storage_type='memory'):

    {
      "sensor_id":    str,         # identificador del sensor
      "info":         dict,        # espejo de la tabla info de meta.db
      "segmentos":    list[dict],  # espejo de la tabla segments de meta.db
      "rango_fechas": [str, str],  # [ts_min, ts_max] ISO 8601
      "biaxial":      bool,        # True si el sensor tiene eje B
      "ts_referencias": list[str]  # ts con referencia=1 y activa=1; [] si no hay
    }

Contrato del store ipi-campanas-pendientes (dcc.Store, storage_type='memory'):
Diff de cambios sin guardar sobre la tabla de campañas. Se vacía al guardar o descartar.
Se resetea a dict vacío al cambiar de sensor.

    {
      "activa":    {ts_str: bool, ...},  # map ts -> nuevo valor activa
      "referencia": {ts_str: bool, ...} # map ts -> nuevo valor referencia (no exclusiva)
    }

Contrato del store ipi-fecha-perfil (dcc.Store, storage_type='memory'):
Estado canonico del timestamp de la campana que se esta perfilando.
El DatePicker del perfil y el clic en la tabla de campanas escriben aqui.
El callback de pintado lo lee para disparar el calculo del nivel calc.

    str  # timestamp ISO 8601 de la campana seleccionada para ver el perfil

Regla no negociable: ninguna lectura entra jamas en el store. Si un callback
necesita datos de lectura, consulta ipi_store en servidor y devuelve solo la
figura resultante. El store transporta unicamente metadatos.

Estructura del layout (R1):
  - Cabecera (dmc.Paper): selector de sensor, chips resumen y botón "Nuevo sensor"
  - dmc.Accordion ipi-acc-superior (múltiple, cerrado por defecto):
      · "config"   → Configuración del sensor (campos ipi-config-*)
      · "campanas" → Campañas + importador
  - dmc.Card (perfil a fecha, ancho completo): DatePicker, hora, 4 gráficos
  - dmc.Accordion ipi-acc-evolucion:
      · "evolucion" → Evolución temporal (contenido del antiguo Drawer)
  - dmc.Modal ipi-alta-modal: Stepper 3 pasos (identidad, geometría, constructor)
  - dmc.Modal ipi-import-modal: previsualización de importación (sin cambios)
"""

import dash_mantine_components as dmc
from dash import dcc, html
from dash_ag_grid import AgGrid
from dash_iconify import DashIconify

from utils import ipi_store


def _campos_config(prefijo: str, editable: set[str]) -> dict:
    """
    Genera los campos comunes de configuración del sensor.
    editable: conjunto de nombres de campo que NO deben estar disabled.
    Devuelve dict {campo: componente_dmc} para uso selectivo en el layout.
    IDs generados: {prefijo}-nombre, {prefijo}-disposicion, {prefijo}-biaxial,
    {prefijo}-longitud, {prefijo}-sentido, {prefijo}-signo-a, {prefijo}-signo-b,
    {prefijo}-formula, {prefijo}-factor, {prefijo}-arrastre, {prefijo}-politica.
    """
    def _dis(campo: str) -> bool:
        return campo not in editable

    return {
        "nombre": dmc.TextInput(
            id=f"{prefijo}-nombre",
            label="Nombre del sensor",
            mb="sm",
            disabled=_dis("nombre"),
        ),
        "disposicion": dmc.Select(
            id=f"{prefijo}-disposicion",
            label="Disposición",
            data=["horizontal", "vertical"],
            mb="sm",
            disabled=_dis("disposicion"),
        ),
        "biaxial": dmc.Switch(
            id=f"{prefijo}-biaxial",
            label="Biaxial",
            mb="sm",
            disabled=_dis("biaxial"),
        ),
        "longitud": dmc.NumberInput(
            id=f"{prefijo}-longitud",
            label="Longitud de segmento (m)",
            value=3.0,
            allowDecimal=True,
            step=0.1,
            min=0.01,
            mb="sm",
            disabled=_dis("longitud"),
        ),
        "sentido": dmc.Select(
            id=f"{prefijo}-sentido",
            label="Sentido de cálculo",
            data=["inicio-fin", "fin-inicio"],
            mb="sm",
            disabled=_dis("sentido"),
        ),
        "signo": html.Div(
            [
                dmc.Group(
                    [
                        html.Div([
                            dmc.Text("Signo eje A", size="sm", fw=500,
                                     style={"marginBottom": "4px"}),
                            dmc.SegmentedControl(
                                id=f"{prefijo}-signo-a",
                                data=["+1", "-1"],
                                value="-1",
                                disabled=_dis("signo"),
                            ),
                        ]),
                        html.Div([
                            dmc.Text("Signo eje B", size="sm", fw=500,
                                     style={"marginBottom": "4px"}),
                            dmc.SegmentedControl(
                                id=f"{prefijo}-signo-b",
                                data=["+1", "-1"],
                                value="-1",
                                disabled=True,
                            ),
                        ]),
                    ],
                    gap="md",
                ),
            ],
            style={"marginBottom": "0.5rem"},
        ),
        "formula": dmc.Select(
            id=f"{prefijo}-formula",
            label="Fórmula",
            data=["seno_grados", "seno_directo", "digits_lineal", "mm_directo", "mm_por_m"],
            mb="sm",
            disabled=_dis("formula"),
        ),
        "factor": dmc.NumberInput(
            id=f"{prefijo}-factor",
            label="Factor de calibración",
            allowDecimal=True,
            mb="sm",
            disabled=_dis("factor"),
            style={"display": "none"},
        ),
        "arrastre": dmc.NumberInput(
            id=f"{prefijo}-arrastre",
            label="Arrastre máx. (horas)",
            value=24.0,
            allowDecimal=True,
            step=1.0,
            min=0.01,
            mb="sm",
            disabled=_dis("arrastre"),
        ),
        "politica": dmc.Select(
            id=f"{prefijo}-politica",
            label="Relleno de huecos sin histórico",
            description=(
                "Para segmentos sin dato tras el arrastre; los extremos de la "
                "cadena siempre van en recto"
            ),
            data=[
                {"value": "interpolar", "label": "Interpolar entre vecinos"},
                {"value": "recto", "label": "Recto (incremento 0)"},
            ],
            value="interpolar",
            mb="sm",
            disabled=_dis("politica"),
        ),
        "contorno": html.Div([
            dmc.Switch(
                id=f"{prefijo}-contorno-activo",
                label="Aplicar al importar",
                mb="xs",
                disabled=_dis("contorno"),
            ),
            dmc.Group([
                dmc.NumberInput(
                    id=f"{prefijo}-contorno-a0",
                    label="Eje A · nodo 0 (mm)",
                    value=0.0,
                    allowDecimal=True,
                    step=0.1,
                    style={"width": "130px"},
                    disabled=_dis("contorno"),
                ),
                dmc.NumberInput(
                    id=f"{prefijo}-contorno-aN",
                    label="Eje A · nodo N (mm)",
                    value=0.0,
                    allowDecimal=True,
                    step=0.1,
                    style={"width": "130px"},
                    disabled=_dis("contorno"),
                ),
            ], gap="sm", mb="xs"),
            dmc.Group([
                dmc.NumberInput(
                    id=f"{prefijo}-contorno-b0",
                    label="Eje B · nodo 0 (mm)",
                    value=0.0,
                    allowDecimal=True,
                    step=0.1,
                    style={"width": "130px"},
                    disabled=True,
                ),
                dmc.NumberInput(
                    id=f"{prefijo}-contorno-bN",
                    label="Eje B · nodo N (mm)",
                    value=0.0,
                    allowDecimal=True,
                    step=0.1,
                    style={"width": "130px"},
                    disabled=True,
                ),
            ], gap="sm"),
        ]),
    }


def layout():
    """Pagina principal IPI: cabecera + acordeones + perfil + evolucion + modales."""
    sensores = ipi_store.listar_sensores()
    sensor_inicial = sensores[0] if sensores else None

    campos_alta = _campos_config(
        "ipi-alta",
        {"nombre", "disposicion", "biaxial", "longitud", "sentido",
         "signo", "formula", "factor", "arrastre", "politica"},
    )
    campos_config = _campos_config(
        "ipi-config",
        {"nombre", "signo", "formula", "factor", "longitud", "sentido", "arrastre",
         "politica", "contorno"},
    )

    return html.Div([
        # ── Stores ──────────────────────────────────────────────────────────
        dcc.Store(id="ipi-tubo", storage_type="memory"),
        dcc.Store(id="ipi-alta-nodos-store", storage_type="memory"),
        dcc.Store(id="ipi-alta-sigap-ok", storage_type="memory"),
        dcc.Store(id="ipi-campanas-pendientes", storage_type="memory"),
        dcc.Store(id="ipi-fecha-perfil", storage_type="memory"),
        dcc.Store(id="ipi-evolucion-t0"),
        dcc.Store(id="ipi-evolucion-server-ms"),
        dcc.Store(id="ipi-evolucion-zoom-rango"),
        dcc.Store(id="ipi-sigap-params", storage_type="memory"),
        dcc.Store(id="ipi-sigap-confirm-pending", storage_type="memory"),
        dcc.Store(id="ipi-import-dat-meta", storage_type="memory"),
        dcc.Store(id="ipi-import-dat-contorno-pending", storage_type="memory"),
        dcc.Interval(id="ipi-trabajo-intervalo", interval=1000, disabled=True, n_intervals=0),

        html.Div(style={"height": "1.5rem"}),

        # ── Cabecera ─────────────────────────────────────────────────────────
        dmc.Paper(
            mb="md",
            p="sm",
            withBorder=True,
            radius="md",
            children=dmc.Group(
                [
                    DashIconify(
                        icon="lucide:activity",
                        width=18,
                        style={"color": "var(--id-primary)"},
                    ),
                    dmc.Text(
                        "Sensor IPI",
                        fw=600,
                        size="sm",
                        style={"color": "var(--id-text-primary)"},
                    ),
                    dmc.Select(
                        id="ipi-selector-sensor",
                        data=sensores,
                        value=sensor_inicial,
                        style={"minWidth": "200px"},
                    ),
                    html.Div(
                        id="ipi-sensor-label",
                        children=dmc.Text("sin sensor", size="sm", c="dimmed"),
                        style={"flex": "1"},
                    ),
                    dmc.Button(
                        "Nuevo sensor",
                        id="ipi-alta-abrir",
                        variant="light",
                        className="id-btn",
                        leftSection=DashIconify(icon="lucide:plus", width=14),
                        size="compact-sm",
                    ),
                    dmc.Button(
                        "Conexiones",
                        id="ipi-conex-abrir",
                        variant="light",
                        className="id-btn",
                        leftSection=DashIconify(icon="lucide:database", width=14),
                        size="compact-sm",
                    ),
                ],
                align="center",
                gap="sm",
            ),
        ),

        # ── Banner de trabajo en segundo plano ───────────────────────────────
        html.Div(id="ipi-trabajo-banner"),

        # ── Acordeón superior: Configuración + Campañas ──────────────────────
        dmc.Accordion(
            id="ipi-acc-superior",
            multiple=True,
            mb="md",
            children=[
                # ── Item: Configuración del sensor ───────────────────────────
                dmc.AccordionItem(
                    value="config",
                    children=[
                        dmc.AccordionControl(
                            "Configuración del sensor",
                            icon=DashIconify(icon="lucide:settings", width=16),
                        ),
                        dmc.AccordionPanel(
                            html.Div([
                                dmc.Grid([
                                    dmc.GridCol(span=4, children=[
                                        campos_config["nombre"],
                                        campos_config["disposicion"],
                                        campos_config["biaxial"],
                                        campos_config["longitud"],
                                    ]),
                                    dmc.GridCol(span=4, children=[
                                        campos_config["sentido"],
                                        campos_config["signo"],
                                        campos_config["formula"],
                                        campos_config["factor"],
                                        campos_config["arrastre"],
                                        campos_config["politica"],
                                    ]),
                                    dmc.GridCol(span=4, children=[
                                        dmc.Button(
                                            "Guardar configuración",
                                            id="ipi-config-guardar",
                                            className="id-btn",
                                            leftSection=DashIconify(
                                                icon="lucide:save", width=14
                                            ),
                                            disabled=True,
                                            mb="sm",
                                        ),
                                        html.Div(id="ipi-config-resultado"),
                                    ]),
                                ]),
                                dmc.Divider(
                                    label=dmc.Text(
                                        "Condiciones de contorno por defecto",
                                        size="sm", fw=500,
                                    ),
                                    my="sm",
                                ),
                                campos_config["contorno"],
                            ])
                        ),
                    ],
                ),
                # ── Item: Campañas ──────────────────────────────────────────
                dmc.AccordionItem(
                    value="campanas",
                    children=[
                        dmc.AccordionControl(
                            "Campañas",
                            icon=DashIconify(icon="lucide:calendar", width=16),
                        ),
                        dmc.AccordionPanel(
                            html.Div([
                                # Importador (trasladado desde la columna derecha)
                                dmc.Group(
                                    [
                                        dcc.Upload(
                                            id="ipi-dat-uploader",
                                            accept=".dat,.csv",
                                            multiple=False,
                                            style={"cursor": "pointer"},
                                            children=dmc.Button(
                                                "Importar .dat",
                                                leftSection=DashIconify(
                                                    icon="lucide:upload"
                                                ),
                                                variant="light",
                                                size="compact-sm",
                                            ),
                                        ),
                                        dmc.Button(
                                            "Importar desde SIGAP",
                                            id="ipi-sigap-importar",
                                            leftSection=DashIconify(
                                                icon="lucide:database", width=14
                                            ),
                                            variant="light",
                                            size="compact-sm",
                                            style={"display": "none"},
                                        ),
                                    ],
                                    mb="sm",
                                ),
                                html.Div(
                                    id="ipi-import-resultado",
                                    style={"marginBottom": "0.5rem"},
                                ),
                                dmc.Grid([
                                    dmc.GridCol(span=8, children=[
                                        dmc.Group(
                                            [
                                                dmc.DatePickerInput(
                                                    id="ipi-campanas-rango",
                                                    type="range",
                                                    label="Rango de fechas",
                                                    placeholder="Seleccionar rango",
                                                    clearable=True,
                                                    style={"minWidth": "300px"},
                                                ),
                                                dmc.Button(
                                                    "Aplicar rango",
                                                    id="ipi-campanas-aplicar",
                                                    className="id-btn",
                                                    leftSection=DashIconify(
                                                        icon="lucide:filter", width=14
                                                    ),
                                                    style={"alignSelf": "flex-end"},
                                                ),
                                                dmc.Button(
                                                    "Marcar válidas",
                                                    id="ipi-campanas-todas-validas",
                                                    variant="outline",
                                                    className="id-btn id-btn-outline",
                                                    disabled=True,
                                                    style={"alignSelf": "flex-end"},
                                                ),
                                                dmc.Button(
                                                    "Marcar descartadas",
                                                    id="ipi-campanas-todas-descartadas",
                                                    variant="outline",
                                                    className="id-btn id-btn-outline",
                                                    disabled=True,
                                                    style={"alignSelf": "flex-end"},
                                                ),
                                            ],
                                            align="flex-end",
                                            mb="sm",
                                        ),
                                        html.Div(
                                            id="ipi-campanas-aviso",
                                            style={"marginBottom": "0.5rem"},
                                        ),
                                        AgGrid(
                                            id="ipi-campanas-grid",
                                            className="ag-theme-quartz",
                                            style={"height": "400px", "width": "100%"},
                                            rowData=[],
                                            columnSize="responsiveSizeToFit",
                                            dashGridOptions={
                                                "rowSelection": "multiple",
                                                "suppressRowClickSelection": True,
                                            },
                                            defaultColDef={
                                                "flex": 1,
                                                "minWidth": 80,
                                                "resizable": True,
                                                "wrapHeaderText": True,
                                            },
                                            columnDefs=[
                                                {
                                                    "headerName": "Fecha (clic para ver perfil)",
                                                    "field": "ts",
                                                    "editable": False,
                                                    "checkboxSelection": True,
                                                    "headerCheckboxSelection": True,
                                                    "minWidth": 160,
                                                },
                                                {
                                                    "headerName": "Importado",
                                                    "field": "importado_en",
                                                    "editable": False,
                                                },
                                                {
                                                    "headerName": "Completa",
                                                    "field": "completa",
                                                    "editable": False,
                                                },
                                                {
                                                    "headerName": "Activa",
                                                    "field": "activa",
                                                    "editable": {"function": "!params.data.referencia"},
                                                    "cellRenderer": "agCheckboxCellRenderer",
                                                },
                                                {
                                                    "headerName": "Referencia",
                                                    "field": "referencia",
                                                    "editable": True,
                                                    "cellRenderer": "agCheckboxCellRenderer",
                                                },
                                                {
                                                    "headerName": "Contorno A",
                                                    "field": "contorno_a",
                                                    "editable": False,
                                                    "minWidth": 100,
                                                },
                                                {
                                                    "headerName": "δ máx A (mm)",
                                                    "field": "delta_max_a",
                                                    "editable": False,
                                                    "minWidth": 90,
                                                },
                                                {
                                                    "headerName": "Contorno B",
                                                    "field": "contorno_b",
                                                    "editable": False,
                                                    "minWidth": 100,
                                                },
                                                {
                                                    "headerName": "δ máx B (mm)",
                                                    "field": "delta_max_b",
                                                    "editable": False,
                                                    "minWidth": 90,
                                                },
                                            ],
                                        ),
                                    ]),
                                    dmc.GridCol(span=4, children=[
                                        html.Div(
                                            id="ipi-campanas-log",
                                            className="id-card",
                                            style={
                                                "height": "400px",
                                                "overflowY": "auto",
                                                "padding": "0.75rem",
                                                "fontSize": "0.875rem",
                                            },
                                        ),
                                        dmc.Group(
                                            [
                                                dmc.Button(
                                                    "Guardar cambios",
                                                    id="ipi-campanas-guardar",
                                                    className="id-btn",
                                                    leftSection=DashIconify(
                                                        icon="lucide:save", width=14
                                                    ),
                                                    disabled=True,
                                                ),
                                                dmc.Button(
                                                    "Descartar cambios",
                                                    id="ipi-campanas-descartar",
                                                    variant="outline",
                                                    className="id-btn id-btn-outline",
                                                    disabled=True,
                                                ),
                                            ],
                                            mt="sm",
                                        ),
                                        dmc.Group(
                                            [
                                                dmc.Button(
                                                    "Aplicar contorno…",
                                                    id="ipi-campanas-aplicar-contorno",
                                                    variant="light",
                                                    className="id-btn",
                                                    leftSection=DashIconify(
                                                        icon="lucide:layers", width=14
                                                    ),
                                                    size="compact-sm",
                                                    disabled=True,
                                                ),
                                                dmc.Button(
                                                    "Quitar contorno",
                                                    id="ipi-campanas-quitar-contorno",
                                                    variant="outline",
                                                    color="red",
                                                    className="id-btn id-btn-outline",
                                                    leftSection=DashIconify(
                                                        icon="lucide:x", width=14
                                                    ),
                                                    size="compact-sm",
                                                    disabled=True,
                                                ),
                                                dmc.Button(
                                                    "Eliminar seleccionadas",
                                                    id="ipi-campanas-eliminar",
                                                    variant="outline",
                                                    color="red",
                                                    className="id-btn id-btn-outline",
                                                    leftSection=DashIconify(
                                                        icon="lucide:trash-2", width=14
                                                    ),
                                                    size="compact-sm",
                                                    disabled=True,
                                                ),
                                            ],
                                            mt="xs",
                                        ),
                                    ]),
                                ]),
                            ])
                        ),
                    ],
                ),
            ],
        ),

        # ── Perfil a fecha (ancho completo) ──────────────────────────────────
        dmc.Card(
            shadow="sm",
            radius="xl",
            className="id-card",
            mb="md",
            children=html.Div(
                id="ipi-perfil-placeholder",
                children=[
                    dmc.Group(
                        [
                            dmc.DatePickerInput(
                                id="ipi-perfil-fecha",
                                type="default",
                                label="Fecha del perfil",
                                clearable=False,
                                style={"minWidth": "180px"},
                            ),
                            dmc.Select(
                                id="ipi-perfil-hora",
                                label="Hora",
                                data=[],
                                searchable=True,
                                style={"minWidth": "160px"},
                                nothingFoundMessage="Sin campañas en ese día",
                            ),
                            dmc.Switch(
                                id="ipi-perfil-sin-corregir",
                                label="Mostrar sin corregir",
                                style={"display": "none", "alignSelf": "flex-end",
                                       "marginBottom": "4px"},
                            ),
                        ],
                        align="flex-end",
                        mb="sm",
                    ),
                    html.Div(
                        id="ipi-perfil-avisos",
                        style={"marginBottom": "0.5rem"},
                    ),
                    dmc.Tabs(
                        value="desp",
                        children=[
                            dmc.TabsList([
                                dmc.TabsTab(
                                    "Desplazamiento",
                                    value="desp",
                                    leftSection=DashIconify(
                                        icon="lucide:ruler", width=14
                                    ),
                                ),
                                dmc.TabsTab(
                                    "Incremental",
                                    value="incr_dev",
                                    leftSection=DashIconify(
                                        icon="lucide:activity", width=14
                                    ),
                                ),
                            ]),
                            dmc.TabsPanel(
                                value="desp",
                                children=dmc.Grid([
                                    dmc.GridCol(span=6, children=[
                                        dcc.Graph(
                                            id="ipi-graf-desp-a",
                                            config={"responsive": True},
                                            style={"height": "500px"},
                                        ),
                                        dmc.Text(
                                            "Eje A — Desplazamiento",
                                            size="xs",
                                            c="dimmed",
                                            ta="center",
                                        ),
                                    ]),
                                    dmc.GridCol(
                                        id="ipi-col-b-desp",
                                        span=6,
                                        children=[
                                            dcc.Graph(
                                                id="ipi-graf-desp-b",
                                                config={"responsive": True},
                                                style={"height": "500px"},
                                            ),
                                            dmc.Text(
                                                "Eje B — Desplazamiento",
                                                size="xs",
                                                c="dimmed",
                                                ta="center",
                                            ),
                                        ],
                                    ),
                                ]),
                            ),
                            dmc.TabsPanel(
                                value="incr_dev",
                                children=dmc.Grid([
                                    dmc.GridCol(span=6, children=[
                                        dcc.Graph(
                                            id="ipi-graf-incr-a",
                                            config={"responsive": True},
                                            style={"height": "500px"},
                                        ),
                                        dmc.Text(
                                            "Eje A — Incremental por segmento",
                                            size="xs",
                                            c="dimmed",
                                            ta="center",
                                        ),
                                    ]),
                                    dmc.GridCol(
                                        id="ipi-col-b-incr",
                                        span=6,
                                        children=[
                                            dcc.Graph(
                                                id="ipi-graf-incr-b",
                                                config={"responsive": True},
                                                style={"height": "500px"},
                                            ),
                                            dmc.Text(
                                                "Eje B — Incremental por segmento",
                                                size="xs",
                                                c="dimmed",
                                                ta="center",
                                            ),
                                        ],
                                    ),
                                ]),
                            ),
                        ],
                    ),
                ],
            ),
        ),

        # ── Acordeón de evolución temporal ───────────────────────────────────
        dmc.Accordion(
            id="ipi-acc-evolucion",
            mb="md",
            children=[
                dmc.AccordionItem(
                    value="evolucion",
                    children=[
                        dmc.AccordionControl(
                            "Evolución temporal",
                            icon=DashIconify(icon="lucide:line-chart", width=16),
                        ),
                        dmc.AccordionPanel(
                            dmc.Grid(
                                [
                                    dmc.GridCol(
                                        span=3,
                                        children=[
                                            dmc.MultiSelect(
                                                id="ipi-evolucion-nodos",
                                                label="Nodos",
                                                data=[],
                                                value=[],
                                                searchable=True,
                                                clearable=True,
                                                hidePickedOptions=True,
                                                placeholder="Seleccionar nodos…",
                                                nothingFoundMessage="Sin segmentos disponibles",
                                                maxValues=50,
                                                mb="xs",
                                            ),
                                            dmc.Button(
                                                "Todos",
                                                id="ipi-evolucion-todos",
                                                variant="subtle",
                                                size="xs",
                                                leftSection=DashIconify(
                                                    icon="lucide:check-check", width=12
                                                ),
                                                mb="sm",
                                            ),
                                            dmc.DatePickerInput(
                                                id="ipi-evolucion-rango",
                                                type="range",
                                                label="Rango de fechas",
                                                clearable=True,
                                                mb="sm",
                                            ),
                                            dmc.Button(
                                                "Calcular",
                                                id="ipi-evolucion-calcular",
                                                className="id-btn",
                                                leftSection=DashIconify(
                                                    icon="lucide:play", width=14
                                                ),
                                                fullWidth=True,
                                                mb="sm",
                                            ),
                                            html.Div(id="ipi-evolucion-aviso"),
                                            html.Div(
                                                id="ipi-evolucion-info",
                                                style={"marginTop": "0.5rem"},
                                            ),
                                            html.Div(
                                                id="ipi-evolucion-cronometro",
                                                style={"marginTop": "0.25rem"},
                                            ),
                                        ],
                                    ),
                                    dmc.GridCol(
                                        span=9,
                                        children=[
                                            dcc.Graph(
                                                id="ipi-evolucion-graf-a",
                                                config={"responsive": True},
                                                style={"height": "380px"},
                                            ),
                                            html.Div(
                                                id="ipi-evolucion-col-b",
                                                children=dcc.Graph(
                                                    id="ipi-evolucion-graf-b",
                                                    config={"responsive": True},
                                                    style={"height": "380px"},
                                                ),
                                            ),
                                        ],
                                    ),
                                ],
                                gutter="md",
                            )
                        ),
                    ],
                ),
            ],
        ),

        # ── Modal de alta de sensor ──────────────────────────────────────────
        dmc.Modal(
            id="ipi-alta-modal",
            opened=False,
            centered=True,
            size="lg",
            title=dmc.Group([
                DashIconify(
                    icon="lucide:plus-circle",
                    width=18,
                    style={"color": "var(--id-primary)"},
                ),
                dmc.Text(
                    "Nuevo sensor",
                    fw=600,
                    size="sm",
                    style={"color": "var(--id-text-primary)"},
                ),
            ]),
            withCloseButton=True,
            children=[
                dmc.Stepper(
                    id="ipi-alta-stepper",
                    active=0,
                    size="sm",
                    mb="md",
                    children=[
                        # ── Paso 1: Identidad ────────────────────────────────
                        dmc.StepperStep(
                            label="Identidad",
                            description="Nombre del sensor",
                            children=[
                                html.Div(style={"height": "0.5rem"}),
                                campos_alta["nombre"],
                            ],
                        ),
                        # ── Paso 2: Geometría y cálculo ──────────────────────
                        dmc.StepperStep(
                            label="Geometría",
                            description="Parámetros de cálculo",
                            children=[
                                html.Div(style={"height": "0.5rem"}),
                                campos_alta["disposicion"],
                                campos_alta["biaxial"],
                                campos_alta["longitud"],
                                campos_alta["sentido"],
                                campos_alta["signo"],
                                campos_alta["formula"],
                                campos_alta["factor"],
                                campos_alta["arrastre"],
                                campos_alta["politica"],
                            ],
                        ),
                        # ── Paso 3: Constructor ──────────────────────────────
                        dmc.StepperStep(
                            label="Constructor",
                            description="Importador y segmentos",
                            children=[
                                html.Div(style={"height": "0.5rem"}),
                                dmc.Select(
                                    id="ipi-alta-constructor",
                                    label="Constructor",
                                    data=["TiltBeam_Worldsensing", "SIGAP (query)"],
                                    value="TiltBeam_Worldsensing",
                                    mb="sm",
                                ),
                                # ── Campos .dat (TiltBeam_Worldsensing) ──────────
                                html.Div(
                                    id="ipi-alta-dat-campos",
                                    children=[
                                        dmc.Select(
                                            id="ipi-alta-canal",
                                            label="Canal",
                                            data=["yAxis-deg", "xAxis-deg", "zAxis-deg"],
                                            value="yAxis-deg",
                                            mb="sm",
                                        ),
                                        dmc.NumberInput(
                                            id="ipi-alta-umbral",
                                            label="Mín. sensores por campaña",
                                            value=60,
                                            allowDecimal=False,
                                            min=1,
                                            mb="sm",
                                        ),
                                        dmc.TextInput(
                                            id="ipi-alta-descartar",
                                            label="Descartar antes de (ISO, opcional)",
                                            placeholder="2026-01-01T00:00:00",
                                            mb="sm",
                                        ),
                                        dmc.Group(
                                            [
                                                dcc.Upload(
                                                    id="ipi-alta-nodos-uploader",
                                                    accept=".xlsx",
                                                    multiple=False,
                                                    style={"cursor": "pointer"},
                                                    children=dmc.Button(
                                                        "Cargar segmentos (.xlsx)",
                                                        leftSection=DashIconify(
                                                            icon="lucide:upload"
                                                        ),
                                                        variant="light",
                                                        size="compact-sm",
                                                    ),
                                                ),
                                                dmc.Button(
                                                    "Descargar plantilla",
                                                    id="ipi-alta-descargar-plantilla",
                                                    variant="outline",
                                                    className="id-btn id-btn-outline",
                                                    leftSection=DashIconify(
                                                        icon="lucide:file-spreadsheet"
                                                    ),
                                                    size="compact-sm",
                                                ),
                                                dcc.Download(id="ipi-alta-download"),
                                            ],
                                            mb="sm",
                                        ),
                                        html.Div(
                                            id="ipi-alta-resumen-nodos",
                                            style={"marginBottom": "0.5rem"},
                                        ),
                                    ],
                                ),
                                # ── Campos SIGAP ──────────────────────────────────
                                html.Div(
                                    id="ipi-alta-sigap-campos",
                                    style={"display": "none"},
                                    children=[
                                        dmc.Select(
                                            id="ipi-alta-sigap-conexion",
                                            label="Conexión",
                                            data=[],
                                            mb="sm",
                                        ),
                                        dmc.Textarea(
                                            id="ipi-alta-sigap-sensores",
                                            label="Sensores (NOM_SENSOR, uno por línea o separados por coma)",
                                            placeholder="ELN-BYP-01\nELN-BYP-02",
                                            minRows=3,
                                            mb="sm",
                                        ),
                                        dmc.Button(
                                            "Verificar sensores",
                                            id="ipi-alta-sigap-verificar",
                                            variant="light",
                                            size="compact-sm",
                                            leftSection=DashIconify(
                                                icon="lucide:search", width=14
                                            ),
                                            mb="sm",
                                        ),
                                        html.Div(
                                            id="ipi-alta-sigap-resultado",
                                            style={"marginBottom": "0.5rem"},
                                        ),
                                    ],
                                ),
                                dmc.Button(
                                    "Crear sensor",
                                    id="ipi-alta-crear",
                                    className="id-btn",
                                    disabled=True,
                                    fullWidth=True,
                                    mb="sm",
                                ),
                                html.Div(id="ipi-alta-resultado"),
                            ],
                        ),
                    ],
                ),
                dmc.Group(
                    [
                        dmc.Button(
                            "Anterior",
                            id="ipi-alta-anterior",
                            variant="outline",
                            className="id-btn id-btn-outline",
                            leftSection=DashIconify(
                                icon="lucide:chevron-left", width=14
                            ),
                        ),
                        dmc.Button(
                            "Siguiente",
                            id="ipi-alta-siguiente",
                            className="id-btn",
                            rightSection=DashIconify(
                                icon="lucide:chevron-right", width=14
                            ),
                        ),
                    ],
                    justify="space-between",
                    mt="md",
                ),
            ],
        ),

        # ── Modal de confirmación de cambio de configuración ─────────────────
        dmc.Modal(
            id="ipi-config-confirmar-modal",
            opened=False,
            centered=True,
            size="md",
            title="Confirmar cambio de configuración",
            children=[
                html.Div(id="ipi-config-confirmar-resumen"),
                dmc.Divider(my="sm"),
                dmc.Group(
                    [
                        dmc.Button(
                            "Confirmar",
                            id="ipi-config-confirmar-si",
                            color="orange",
                            className="id-btn",
                        ),
                        dmc.Button(
                            "Cancelar",
                            id="ipi-config-confirmar-no",
                            variant="outline",
                            className="id-btn id-btn-outline",
                        ),
                    ],
                    mt="md",
                ),
            ],
        ),

        # ── Modal de previsualización de importación ─────────────────────────
        dmc.Modal(
            id="ipi-import-modal",
            opened=False,
            centered=True,
            size="lg",
            title="Previsualización de importación",
            children=[
                html.Div(id="ipi-import-resumen"),
                dmc.Divider(my="sm"),
                dmc.Text(
                    "Al importar",
                    size="sm",
                    fw=600,
                    mb="xs",
                    style={"color": "var(--id-text-primary)"},
                ),
                dmc.Checkbox(
                    id="ipi-import-marcar-validas",
                    label="Marcar las campañas importadas como válidas",
                    checked=True,
                    mb="sm",
                ),
                dmc.Select(
                    id="ipi-import-referencia",
                    label="Campaña de referencia",
                    data=[
                        {"value": "no-cambiar",    "label": "No cambiar referencias"},
                        {"value": "primera",        "label": "Primera campaña, solo si no hay referencias"},
                        {"value": "añadir-primera", "label": "Añadir la primera campaña como nueva referencia"},
                        {"value": "quitar-todas",   "label": "Quitar todas las referencias"},
                    ],
                    value="no-cambiar",
                    mb="xs",
                ),
                html.Div(id="ipi-import-ref-info", style={"marginBottom": "var(--mantine-spacing-sm)"}),
                dmc.Divider(
                    label=dmc.Text("Condiciones de contorno", size="sm", fw=500),
                    my="sm",
                ),
                dmc.Switch(
                    id="ipi-import-dat-contorno-activo",
                    label="Aplicar al importar",
                    mb="xs",
                ),
                dmc.Group([
                    dmc.NumberInput(
                        id="ipi-import-dat-contorno-a0",
                        label="Eje A · nodo 0 (mm)",
                        value=0.0,
                        allowDecimal=True,
                        step=0.1,
                        style={"width": "130px"},
                    ),
                    dmc.NumberInput(
                        id="ipi-import-dat-contorno-aN",
                        label="Eje A · nodo N (mm)",
                        value=0.0,
                        allowDecimal=True,
                        step=0.1,
                        style={"width": "130px"},
                    ),
                ], gap="sm", mb="xs"),
                dmc.Group([
                    dmc.NumberInput(
                        id="ipi-import-dat-contorno-b0",
                        label="Eje B · nodo 0 (mm)",
                        value=0.0,
                        allowDecimal=True,
                        step=0.1,
                        style={"width": "130px"},
                        disabled=True,
                    ),
                    dmc.NumberInput(
                        id="ipi-import-dat-contorno-bN",
                        label="Eje B · nodo N (mm)",
                        value=0.0,
                        allowDecimal=True,
                        step=0.1,
                        style={"width": "130px"},
                        disabled=True,
                    ),
                ], gap="sm", mb="xs"),
                html.Div(id="ipi-import-dat-contorno-aviso", style={"marginBottom": "0.5rem"}),
                dmc.Group(
                    [
                        dmc.Button(
                            "Importar",
                            id="ipi-import-confirmar",
                            color="green",
                            className="id-btn",
                        ),
                        dmc.Button(
                            "Cancelar",
                            id="ipi-import-cancelar",
                            variant="outline",
                            className="id-btn id-btn-outline",
                        ),
                    ],
                    mt="md",
                ),
            ],
        ),

        # ── Modal de conexiones a base de datos ──────────────────────────────
        dmc.Modal(
            id="ipi-conex-modal",
            opened=False,
            centered=True,
            size="md",
            title="Conexiones a base de datos",
            children=[
                dmc.Select(
                    id="ipi-conex-select",
                    label="Conexión",
                    data=[{"value": "__nueva__", "label": "— Nueva conexión —"}],
                    value="__nueva__",
                    mb="sm",
                ),
                dmc.TextInput(
                    id="ipi-conex-nombre",
                    label="Nombre",
                    placeholder="ej. SIGAP-produccion",
                    mb="sm",
                ),
                dmc.Select(
                    id="ipi-conex-type",
                    label="Tipo",
                    data=[
                        {"value": "mysql",   "label": "MySQL"},
                        {"value": "mariadb", "label": "MariaDB"},
                    ],
                    value="mysql",
                    mb="sm",
                ),
                dmc.TextInput(
                    id="ipi-conex-host",
                    label="Host",
                    placeholder="localhost",
                    mb="sm",
                ),
                dmc.NumberInput(
                    id="ipi-conex-port",
                    label="Puerto",
                    value=3306,
                    min=1,
                    max=65535,
                    step=1,
                    mb="sm",
                ),
                dmc.TextInput(
                    id="ipi-conex-user",
                    label="Usuario",
                    placeholder="root",
                    mb="sm",
                ),
                dmc.PasswordInput(
                    id="ipi-conex-password",
                    label="Contraseña",
                    placeholder="sin cambios al editar",
                    mb="sm",
                ),
                dmc.TextInput(
                    id="ipi-conex-database",
                    label="Base de datos",
                    placeholder="sigap",
                    mb="sm",
                ),
                html.Div(id="ipi-conex-msg", style={"margin": "0.5rem 0"}),
                dmc.Group(
                    [
                        dmc.Button(
                            "Probar",
                            id="ipi-conex-probar",
                            variant="light",
                            className="id-btn",
                            leftSection=DashIconify(icon="lucide:plug", width=14),
                            size="compact-sm",
                        ),
                        dmc.Button(
                            "Guardar",
                            id="ipi-conex-guardar",
                            color="green",
                            className="id-btn",
                            leftSection=DashIconify(icon="lucide:save", width=14),
                            size="compact-sm",
                        ),
                        dmc.Button(
                            "Eliminar",
                            id="ipi-conex-eliminar",
                            color="red",
                            variant="outline",
                            className="id-btn id-btn-outline",
                            leftSection=DashIconify(icon="lucide:trash-2", width=14),
                            size="compact-sm",
                            disabled=True,
                        ),
                    ],
                    mt="sm",
                ),
            ],
        ),

        # ── Modal de contorno por campaña ────────────────────────────────────
        dmc.Modal(
            id="ipi-contorno-campana-modal",
            opened=False,
            centered=True,
            size="md",
            title=dmc.Group([
                DashIconify(
                    icon="lucide:layers",
                    width=18,
                    style={"color": "var(--id-primary)"},
                ),
                dmc.Text(
                    "Condiciones de contorno",
                    fw=600,
                    size="sm",
                    style={"color": "var(--id-text-primary)"},
                ),
            ]),
            withCloseButton=True,
            children=[
                html.Div(
                    id="ipi-contorno-campana-aviso",
                    style={"marginBottom": "0.5rem"},
                ),
                dmc.Switch(
                    id="ipi-contorno-campana-activo",
                    label="Aplicar condición de contorno",
                    checked=True,
                    mb="xs",
                ),
                dmc.Group([
                    dmc.NumberInput(
                        id="ipi-contorno-campana-a0",
                        label="Eje A · nodo 0 (mm)",
                        value=0.0,
                        allowDecimal=True,
                        step=0.1,
                        style={"width": "130px"},
                    ),
                    dmc.NumberInput(
                        id="ipi-contorno-campana-aN",
                        label="Eje A · nodo N (mm)",
                        value=0.0,
                        allowDecimal=True,
                        step=0.1,
                        style={"width": "130px"},
                    ),
                ], gap="sm", mb="xs"),
                dmc.Group([
                    dmc.NumberInput(
                        id="ipi-contorno-campana-b0",
                        label="Eje B · nodo 0 (mm)",
                        value=0.0,
                        allowDecimal=True,
                        step=0.1,
                        style={"width": "130px"},
                        disabled=True,
                    ),
                    dmc.NumberInput(
                        id="ipi-contorno-campana-bN",
                        label="Eje B · nodo N (mm)",
                        value=0.0,
                        allowDecimal=True,
                        step=0.1,
                        style={"width": "130px"},
                        disabled=True,
                    ),
                ], gap="sm", mb="xs"),
                dmc.Group(
                    [
                        dmc.Button(
                            "Aplicar",
                            id="ipi-contorno-campana-confirmar",
                            color="green",
                            className="id-btn",
                        ),
                        dmc.Button(
                            "Cancelar",
                            id="ipi-contorno-campana-cancelar",
                            variant="outline",
                            className="id-btn id-btn-outline",
                        ),
                    ],
                    mt="md",
                ),
            ],
        ),

        # ── Modal confirmación de eliminación de campañas ────────────────────
        dmc.Modal(
            id="ipi-campanas-eliminar-modal",
            opened=False,
            centered=True,
            size="sm",
            title=dmc.Group([
                DashIconify(
                    icon="lucide:trash-2",
                    width=18,
                    style={"color": "var(--mantine-color-red-6)"},
                ),
                dmc.Text(
                    "Eliminar campañas",
                    fw=600,
                    size="sm",
                    style={"color": "var(--id-text-primary)"},
                ),
            ]),
            withCloseButton=True,
            children=[
                html.Div(id="ipi-campanas-eliminar-resumen", style={"marginBottom": "0.75rem"}),
                dmc.Alert(
                    "Esta acción es irreversible: se eliminarán los datos de Parquet "
                    "y los registros de SQLite. El calc se regenerará sin estas campañas.",
                    color="red",
                    variant="light",
                    mb="md",
                ),
                dmc.Group(
                    [
                        dmc.Button(
                            "Eliminar definitivamente",
                            id="ipi-campanas-eliminar-confirmar",
                            color="red",
                            className="id-btn",
                            leftSection=DashIconify(icon="lucide:trash-2", width=14),
                        ),
                        dmc.Button(
                            "Cancelar",
                            id="ipi-campanas-eliminar-cancelar",
                            variant="outline",
                            className="id-btn id-btn-outline",
                        ),
                    ],
                    mt="sm",
                ),
            ],
        ),

        # ── Modal importación SIGAP ──────────────────────────────────────────
        dmc.Modal(
            id="ipi-sigap-modal",
            opened=False,
            centered=True,
            size="xl",
            title="Importar desde SIGAP",
            children=[
                dmc.Grid([
                    dmc.GridCol(span=3, children=[
                        dmc.DatePickerInput(
                            id="ipi-sigap-desde-fecha",
                            label="Desde (fecha)",
                            type="default",
                            clearable=True,
                        ),
                    ]),
                    dmc.GridCol(span=3, children=[
                        dmc.TextInput(
                            id="ipi-sigap-desde-hora",
                            label="Hora inicio",
                            placeholder="HH:MM",
                            style={"width": "120px"},
                        ),
                    ]),
                    dmc.GridCol(span=3, children=[
                        dmc.DatePickerInput(
                            id="ipi-sigap-hasta-fecha",
                            label="Hasta (fecha)",
                            type="default",
                            clearable=True,
                        ),
                    ]),
                    dmc.GridCol(span=3, children=[
                        dmc.TextInput(
                            id="ipi-sigap-hasta-hora",
                            label="Hora fin",
                            placeholder="HH:MM",
                            style={"width": "120px"},
                        ),
                    ]),
                ], mb="sm"),
                dmc.Group([
                    dmc.NumberInput(
                        id="ipi-sigap-umbral",
                        label="Mín. nodos para premarcar",
                        min=1,
                        step=1,
                        style={"width": "220px"},
                    ),
                    dmc.Button(
                        "Consultar",
                        id="ipi-sigap-consultar",
                        leftSection=DashIconify(icon="lucide:search", width=14),
                        className="id-btn",
                        style={"alignSelf": "flex-end"},
                    ),
                ], mb="sm"),
                html.Div(id="ipi-sigap-resumen", style={"marginBottom": "0.5rem"}),
                AgGrid(
                    id="ipi-sigap-grid",
                    columnDefs=[
                        {
                            "field": "fecha",
                            "headerName": "Fecha / hora",
                            "checkboxSelection": True,
                            "headerCheckboxSelection": True,
                            "flex": 2,
                        },
                        {"field": "nodos",    "headerName": "Nodos (n/N)", "flex": 1},
                        {"field": "estado",   "headerName": "Estado",      "flex": 1},
                        {"field": "guardados","headerName": "Guardados (SIGAP)", "flex": 1},
                    ],
                    rowData=[],
                    dashGridOptions={
                        "rowSelection": "multiple",
                        "suppressRowClickSelection": True,
                    },
                    style={"height": "280px"},
                    className="ag-theme-alpine",
                ),
                dmc.Group([
                    dmc.Button(
                        "Marcar nuevas",
                        id="ipi-sigap-sel-nuevas",
                        variant="subtle",
                        size="compact-sm",
                        leftSection=DashIconify(icon="lucide:check-square", width=14),
                    ),
                    dmc.Button(
                        "Ninguna",
                        id="ipi-sigap-sel-ninguna",
                        variant="subtle",
                        size="compact-sm",
                        leftSection=DashIconify(icon="lucide:square", width=14),
                    ),
                ], mt="xs", mb="sm"),
                dmc.Group([
                    dmc.Checkbox(
                        id="ipi-sigap-marcar-validas",
                        label="Marcar como válidas",
                        checked=True,
                    ),
                    dmc.Select(
                        id="ipi-sigap-referencia",
                        label="Referencia",
                        data=[
                            {"value": "no-cambiar",    "label": "No cambiar"},
                            {"value": "primera",        "label": "Primera campaña, solo si no hay refs"},
                            {"value": "añadir-primera", "label": "Añadir primera campaña como ref"},
                            {"value": "quitar-todas",   "label": "Quitar todas las referencias"},
                        ],
                        value="primera",
                        style={"width": "260px"},
                    ),
                ], mt="sm", mb="xs"),
                html.Div(id="ipi-sigap-ref-info", style={"marginBottom": "var(--mantine-spacing-sm)"}),
                dmc.Divider(
                    label=dmc.Text("Condiciones de contorno", size="sm", fw=500),
                    my="sm",
                ),
                dmc.Switch(
                    id="ipi-sigap-contorno-activo",
                    label="Aplicar al importar",
                    mb="xs",
                ),
                dmc.Group([
                    dmc.NumberInput(
                        id="ipi-sigap-contorno-a0",
                        label="Eje A · nodo 0 (mm)",
                        value=0.0,
                        allowDecimal=True,
                        step=0.1,
                        style={"width": "130px"},
                    ),
                    dmc.NumberInput(
                        id="ipi-sigap-contorno-aN",
                        label="Eje A · nodo N (mm)",
                        value=0.0,
                        allowDecimal=True,
                        step=0.1,
                        style={"width": "130px"},
                    ),
                ], gap="sm", mb="xs"),
                dmc.Group([
                    dmc.NumberInput(
                        id="ipi-sigap-contorno-b0",
                        label="Eje B · nodo 0 (mm)",
                        value=0.0,
                        allowDecimal=True,
                        step=0.1,
                        style={"width": "130px"},
                        disabled=True,
                    ),
                    dmc.NumberInput(
                        id="ipi-sigap-contorno-bN",
                        label="Eje B · nodo N (mm)",
                        value=0.0,
                        allowDecimal=True,
                        step=0.1,
                        style={"width": "130px"},
                        disabled=True,
                    ),
                ], gap="sm", mb="xs"),
                html.Div(id="ipi-sigap-aviso", style={"marginBottom": "0.5rem"}),
                dmc.Button(
                    "Confirmar",
                    id="ipi-sigap-confirmar",
                    color="green",
                    className="id-btn",
                    leftSection=DashIconify(icon="lucide:check", width=14),
                ),
            ],
        ),
    ])
