"""Callbacks de la pagina IPI. Registro via register_callbacks(app)."""

import base64
import datetime
import io
import math
import logging
import time
import dash_mantine_components as dmc
import pandas as pd
from dash import Input, Output, State, dcc, html, no_update
from dash_iconify import DashIconify

from utils import (funciones_ipi, funciones_importar_ipi, funciones_importar_sigap,
                   ipi_calc, ipi_conexiones, ipi_store, ipi_trabajos)

logger = logging.getLogger(__name__)

# A cadencia horaria, un año son ~8.760 campañas; a 30 min son ~17.520.
# 500 filas es política de UI para mantener el navegador fluido.
_MAX_FILAS_TABLA = 500
_PENDIENTES_VACIOS = {"activa": {}, "referencia": {}, "contorno": {}}


def _filas_campanas(sensor_id: str, rango_val) -> list[dict]:
    """Recarga la tabla de campañas desde la BD para el rango dado."""
    desde, hasta = None, None
    if rango_val and len(rango_val) >= 2 and rango_val[0]:
        desde, hasta = rango_val[0], rango_val[1]
    return ipi_store.listar_campanas(sensor_id, desde, hasta, limite=_MAX_FILAS_TABLA)


def _aplicar_pendientes(filas: list[dict], pendientes: dict | None) -> list[dict]:
    """
    Aplica el diff de pendientes sobre las filas devueltas por listar_campanas.
    Permite recargar el rango sin perder los cambios sin guardar.
    """
    if not pendientes:
        return filas
    activa_diff: dict = pendientes.get("activa") or {}
    ref_diff: dict = pendientes.get("referencia") or {}
    contorno_diff: dict = pendientes.get("contorno") or {}
    resultado = []
    for f in filas:
        fila = dict(f)
        if fila["ts"] in activa_diff:
            fila["activa"] = activa_diff[fila["ts"]]
        if ref_diff:
            fila["referencia"] = ref_diff.get(fila["ts"], fila.get("referencia", False))
        if fila["ts"] in contorno_diff:
            val = contorno_diff[fila["ts"]]
            if val is None:
                fila["contorno_a"] = "—"
            else:
                pts_a = val.get("a", [])
                if len(pts_a) >= 2:
                    fila["contorno_a"] = f"{float(pts_a[0][1]):.2f} | {float(pts_a[1][1]):.2f}"
        resultado.append(fila)
    return resultado


def _alerta(texto: str, titulo: str, color: str, icono: str) -> dmc.Alert:
    return dmc.Alert(
        texto,
        title=titulo,
        color=color,
        icon=[DashIconify(icon=icono, width=18)],
    )


_N_TRAMOS_VISTA = 750  # puntos de reducción mín-máx por defecto


def _chips_sensor(sensor_id: str, info: dict, n_segs: int, ts_refs: list[str]):
    """Genera badges de resumen para ipi-sensor-label."""
    biaxial = bool(info.get("biaxial"))
    signo_base = info.get("signo", -1)
    sa = info.get("signo_a", signo_base)
    sb = info.get("signo_b", signo_base)
    _fmt = lambda v: f"+{v}" if v == 1 else str(v)
    signo_badge = f"A {_fmt(sa)} · B {_fmt(sb)}" if biaxial else f"A {_fmt(sa)}"
    badges = [
        dmc.Badge(sensor_id, color="blue", variant="light", size="sm"),
    ]
    disposicion = info.get("disposicion", "")
    if disposicion:
        badges.append(dmc.Badge(disposicion, color="gray", variant="outline", size="sm"))
    badges.append(dmc.Badge("biaxial" if biaxial else "uniaxial", color="gray", variant="outline", size="sm"))
    badges.append(dmc.Badge(f"{n_segs} seg.", color="gray", variant="outline", size="sm"))
    sentido = info.get("sentido_calculo", "")
    if sentido:
        badges.append(dmc.Badge(sentido, color="gray", variant="outline", size="sm"))
    badges.append(dmc.Badge(signo_badge, color="gray", variant="outline", size="sm"))
    constructor = info.get("constructor", "")
    if constructor:
        badges.append(dmc.Badge(constructor, color="gray", variant="outline", size="sm"))
    n_refs = len(ts_refs)
    if n_refs == 1:
        badges.append(dmc.Badge(f"ref: {ts_refs[0][:10]}", color="green", variant="light", size="sm"))
    elif n_refs > 1:
        badges.append(dmc.Badge(f"{n_refs} refs", color="green", variant="light", size="sm"))
    return dmc.Group(badges, gap="xs")


def _construir_figura_serie(desp_df, eje: str, titulo: str,
                             n_tramos: int = _N_TRAMOS_VISTA,
                             xaxis_range=None,
                             segmentos_meta: list | None = None,
                             sentido: str = "inicio-fin"):
    """
    Construye un go.Figure con una traza Scattergl por nodo.
    desp_df: DataFrame con índice de timestamps (str ISO 8601) y columnas = node (int, 0..N).
    NaN queda sin conectar para mostrar huecos F7 visualmente.

    x se pasa como ms desde epoch (float64) para activar bdata. Aplica reducir_minmax
    (≤ 2×n_tramos pts/nodo) antes de construir las trazas; si la vista ya es pequeña,
    los datos se pasan sin modificar.
    uirevision="1" preserva el estado de zoom del usuario entre actualizaciones.
    xaxis_range: si se pasa, fija el rango visible del eje x (formato nativo de Plotly).
    segmentos_meta/sentido: para etiquetar las trazas con nombre y distancia del nodo.
    """
    import numpy as np
    import plotly.graph_objects as go

    ts_ms = np.array(desp_df.index, dtype="datetime64[ms]").astype(np.float64)
    Y = desp_df.values  # (n_ts, n_nodes), float64

    trazas = funciones_ipi.reducir_minmax(ts_ms, Y, n_tramos)

    segs = segmentos_meta or []
    fig = go.Figure()
    for j, node in enumerate(desp_df.columns):
        x_t, y_t = trazas[j]
        nombre_traza = funciones_ipi.etiqueta_nodo(node, sentido, segs)
        fig.add_trace(go.Scattergl(
            x=x_t,
            y=y_t,
            name=nombre_traza,
            mode="lines",
            line={"width": 1},
            connectgaps=False,
        ))

    xaxis_cfg = {"type": "date", "title": "Fecha"}
    if xaxis_range is not None:
        xaxis_cfg["range"] = xaxis_range
        xaxis_cfg["autorange"] = False

    fig.update_layout(
        title=titulo,
        xaxis=xaxis_cfg,
        yaxis={"title": f"Desplazamiento Eje {eje} (mm)", "autorange": True},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        margin={"l": 55, "r": 20, "t": 45, "b": 50},
        legend={"orientation": "v", "x": 1.01, "xanchor": "left"},
        hovermode="x unified",
        uirevision="1",
    )
    return fig


def _fig_vacia():
    import plotly.graph_objects as go
    fig = go.Figure()
    fig.update_layout(
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        margin={"l": 55, "r": 20, "t": 45, "b": 50},
    )
    return fig


def _nan_a_none_lista(registros: list[dict]) -> list[dict]:
    for fila in registros:
        for k, v in fila.items():
            if v is None:
                continue
            try:
                if math.isnan(v):
                    fila[k] = None
            except (TypeError, ValueError):
                pass
    return registros


def _calcular_completa(filas: list[dict], sensor_id: str) -> list[dict]:
    """
    Añade la clave 'completa' a cada fila: 'Sí' si todos los segmentos reportaron,
    'Faltan N' si faltan N. Delega el conteo por ts a ipi_store.segmentos_reportados_por_campana.
    """
    if not filas:
        return filas

    info_s = ipi_store.info_sensor(sensor_id)
    num_nodos = int(info_s.get("num_nodos", 0))
    if num_nodos <= 0:
        return [{**f, "completa": "?"} for f in filas]

    ts_list = sorted({f["ts"] for f in filas})
    counts = ipi_store.segmentos_reportados_por_campana(sensor_id, ts_list)

    resultado = []
    for f in filas:
        n = int(counts.get(f["ts"], 0))
        if n >= num_nodos:
            completa = "Sí"
        else:
            faltan = num_nodos - n
            completa = f"Faltan {faltan}"
        resultado.append({**f, "completa": completa})
    return resultado


def _postprocesar_importacion(
    sensor_id: str,
    filas_raw: list[dict],
    config_norm: dict,
    marcar_validas: bool,
    opcion_referencia: str,
    fn_contorno=None,
) -> tuple[list[str], str]:
    """
    Normaliza filas crudas, las guarda, marca campañas, aplica opción de referencia
    y aplica contorno (si fn_contorno). El paso de calc queda pendiente: el caller
    debe lanzar ipi_trabajos con el modo devuelto.
    Devuelve (ts_importados, modo_calc) donde modo_calc es "regenerar" o "ampliar".
    Compartido entre import .dat e import SIGAP.
    """
    filas_norm = funciones_ipi.normalizar_filas(filas_raw, config_norm)
    ts_importados = sorted({f["ts"] for f in filas_norm})
    ipi_store.guardar_lecturas(sensor_id, filas_norm, config_aplicada=config_norm)
    ipi_store.marcar_campanas(sensor_id, ts_importados, activa=marcar_validas)
    refs_change = False
    if opcion_referencia == "primera" and ts_importados:
        refs_actuales = ipi_store.referencias(sensor_id)
        if not refs_actuales:
            ipi_store.aplicar_cambios_campanas(sensor_id, referencia={ts_importados[0]: True})
            refs_change = True
        else:
            logger.info("opcion 'primera': sensor ya tiene referencias; no se cambia")
    elif opcion_referencia == "añadir-primera" and ts_importados:
        res = ipi_store.aplicar_cambios_campanas(sensor_id, referencia={ts_importados[0]: True})
        refs_change = res["refs_puestas"] > 0
    elif opcion_referencia == "quitar-todas":
        refs_actuales = ipi_store.referencias(sensor_id)
        if refs_actuales:
            ipi_store.aplicar_cambios_campanas(
                sensor_id, referencia={ts: False for ts in refs_actuales}
            )
            refs_change = True
    if fn_contorno is not None:
        fn_contorno(ts_importados)
    return ts_importados, ("regenerar" if refs_change else "ampliar")


def register_callbacks(app):

    # ── a. Descarga de plantilla Excel ───────────────────────────────────────

    @app.callback(
        Output("ipi-alta-download", "data"),
        Input("ipi-alta-descargar-plantilla", "n_clicks"),
        prevent_initial_call=True,
    )
    def descargar_plantilla(n_clicks):
        filas = [
            {"segment": 0, "columna_dat": "184247-Til90-Tiltmeter-yAxis-deg", "cota_abs": None},
            {"segment": 1, "columna_dat": "184217-Til90-Tiltmeter-yAxis-deg", "cota_abs": None},
            {"segment": 2, "columna_dat": "184246-Til90-Tiltmeter-yAxis-deg", "cota_abs": None},
        ]
        df = pd.DataFrame(filas)
        output = io.BytesIO()
        with pd.ExcelWriter(output, engine="openpyxl") as writer:
            df.to_excel(writer, index=False, sheet_name="segments")
        return dcc.send_bytes(output.getvalue(), "plantilla_segments_ipi.xlsx")

    # ── b. Carga y validacion del Excel de nodos ─────────────────────────────

    @app.callback(
        Output("ipi-alta-nodos-store", "data"),
        Output("ipi-alta-resumen-nodos", "children"),
        Input("ipi-alta-nodos-uploader", "contents"),
        State("ipi-alta-nodos-uploader", "filename"),
        prevent_initial_call=True,
    )
    def cargar_excel_nodos(contents, filename):
        if contents is None:
            return no_update, no_update

        _content_type, content_string = contents.split(",")
        decoded = base64.b64decode(content_string)

        try:
            df = pd.read_excel(io.BytesIO(decoded))
        except Exception as e:
            return None, _alerta(f"Error al leer el archivo: {e}", "Error de lectura",
                                  "red", "lucide:x-circle")

        # Compatibilidad hacia atras: aceptar columna "nodo" como alias de "segment"
        if "nodo" in df.columns and "segment" not in df.columns:
            df = df.rename(columns={"nodo": "segment"})

        if "segment" not in df.columns or "columna_dat" not in df.columns:
            return None, _alerta(
                "Faltan columnas obligatorias: se requieren 'segment' (o 'nodo') y 'columna_dat'.",
                "Formato incorrecto", "red", "lucide:x-circle",
            )

        try:
            segments_vals = df["segment"].tolist()
            segments_int = [int(n) for n in segments_vals]
            if sorted(segments_int) != list(range(len(segments_int))):
                return None, _alerta(
                    "La columna 'segment' debe contener enteros únicos y consecutivos desde 0.",
                    "Segmentos inválidos", "red", "lucide:x-circle",
                )
        except (ValueError, TypeError) as e:
            return None, _alerta(
                f"La columna 'segment' debe contener valores enteros: {e}",
                "Segmentos inválidos", "red", "lucide:x-circle",
            )

        if "cota_abs" not in df.columns:
            df["cota_abs"] = None
        else:
            df["cota_abs"] = df["cota_abs"].where(df["cota_abs"].notna(), None)

        df = df.sort_values("segment").reset_index(drop=True)
        registros = df[["segment", "columna_dat", "cota_abs"]].to_dict(orient="records")
        registros = _nan_a_none_lista(registros)

        preview = df.head(5)
        filas_tabla = [
            [
                str(int(r["segment"])),
                str(r["columna_dat"]),
                str(r["cota_abs"]) if r["cota_abs"] is not None else "—",
            ]
            for r in preview.to_dict(orient="records")
        ]
        resumen = html.Div([
            dmc.Text(f"{len(df)} segmentos cargados.", size="sm", fw=600, mb="xs"),
            dmc.Table(
                data={"head": ["segment", "columna_dat", "cota_abs"], "body": filas_tabla},
                withTableBorder=True,
                withColumnBorders=True,
                fz="xs",
            ),
        ])

        return registros, resumen

    # ── b2. Visibilidad campos DAT vs SIGAP ───────────────────────────────────

    @app.callback(
        Output("ipi-alta-dat-campos", "style"),
        Output("ipi-alta-sigap-campos", "style"),
        Input("ipi-alta-constructor", "value"),
        prevent_initial_call=True,
    )
    def alternar_origen_alta(constructor):
        if constructor == "SIGAP (query)":
            return {"display": "none"}, {}
        return {}, {"display": "none"}

    # ── b3. Poblar selector de conexion SIGAP ─────────────────────────────────

    @app.callback(
        Output("ipi-alta-sigap-conexion", "data"),
        Output("ipi-alta-sigap-conexion", "value"),
        Input("ipi-alta-modal", "opened"),
        prevent_initial_call=True,
    )
    def poblar_conexiones_sigap(opened):
        if not opened:
            return no_update, no_update
        conexiones = ipi_conexiones.listar_conexiones()
        opciones = [c["nombre"] for c in conexiones]
        valor = opciones[0] if opciones else None
        return opciones, valor

    # ── b4. Verificar sensores SIGAP ──────────────────────────────────────────

    @app.callback(
        Output("ipi-alta-sigap-resultado", "children"),
        Output("ipi-alta-sigap-ok", "data"),
        Input("ipi-alta-sigap-verificar", "n_clicks"),
        State("ipi-alta-sigap-conexion", "value"),
        State("ipi-alta-sigap-sensores", "value"),
        prevent_initial_call=True,
    )
    def verificar_sigap(n_clicks, conexion, texto_sensores):
        if not n_clicks or not conexion or not texto_sensores:
            return no_update, no_update
        nombres = funciones_importar_sigap.parsear_lista_sensores(texto_sensores)
        if not nombres:
            return _alerta(
                "Introduce al menos un NOM_SENSOR.",
                "Sin sensores", "yellow", "lucide:alert-triangle",
            ), None

        try:
            resultados = funciones_importar_sigap.verificar_sensores(conexion, nombres)
        except Exception as exc:
            return _alerta(
                f"Error de conexión con '{conexion}': {exc}",
                "Error de conexión", "red", "lucide:x-circle",
            ), None

        todos_ok = all(r["error"] is None for r in resultados)

        def _rango(r: dict) -> str:
            if r["fecha_min"] is None:
                return ""
            return f"{r['fecha_min']} — {r['fecha_max']}"

        tabla = dmc.Table(
            data={
                "head": ["Sensor", "Estado", "Rango"],
                "body": [
                    [r["nombre"], r["error"] or "OK", _rango(r)]
                    for r in resultados
                ],
            },
            withTableBorder=True,
            withColumnBorders=True,
            fz="xs",
            striped=True,
        )
        if todos_ok:
            msg = _alerta(
                f"{len(nombres)} sensor(es) verificados correctamente.",
                "Verificación OK", "green", "lucide:check-circle",
            )
            nodos_data = [
                {"segment": i, "columna_dat": n, "cota_abs": None}
                for i, n in enumerate(nombres)
            ]
            return html.Div([msg, tabla]), nodos_data
        else:
            msg = _alerta(
                "Algunos sensores tienen errores. Corrígelos antes de continuar.",
                "Verificación fallida", "red", "lucide:x-circle",
            )
            return html.Div([msg, tabla]), None

    # ── b5. Invalidar verificacion SIGAP al cambiar datos ────────────────────

    @app.callback(
        Output("ipi-alta-sigap-ok", "data", allow_duplicate=True),
        Input("ipi-alta-sigap-sensores", "value"),
        Input("ipi-alta-sigap-conexion", "value"),
        prevent_initial_call=True,
    )
    def invalidar_sigap_ok(_sensores, _conexion):
        return None

    # ── c. Crear sensor ───────────────────────────────────────────────────────

    @app.callback(
        Output("ipi-alta-resultado", "children"),
        Output("ipi-selector-sensor", "data"),
        Output("ipi-selector-sensor", "value"),
        Output("ipi-alta-modal", "opened", allow_duplicate=True),
        Input("ipi-alta-crear", "n_clicks"),
        State("ipi-alta-nombre", "value"),
        State("ipi-alta-constructor", "value"),
        State("ipi-alta-longitud", "value"),
        State("ipi-alta-canal", "value"),
        State("ipi-alta-signo-a", "value"),
        State("ipi-alta-signo-b", "value"),
        State("ipi-alta-umbral", "value"),
        State("ipi-alta-descartar", "value"),
        State("ipi-alta-formula", "value"),
        State("ipi-alta-disposicion", "value"),
        State("ipi-alta-sentido", "value"),
        State("ipi-alta-biaxial", "checked"),
        State("ipi-alta-nodos-store", "data"),
        State("ipi-alta-factor", "value"),
        State("ipi-alta-arrastre", "value"),
        State("ipi-alta-politica", "value"),
        State("ipi-alta-sigap-ok", "data"),
        State("ipi-alta-sigap-conexion", "value"),
        prevent_initial_call=True,
    )
    def crear_sensor(n_clicks, nombre, constructor, longitud, canal, signo_a_str, signo_b_str,
                     umbral, descartar, formula, disposicion, sentido, biaxial,
                     nodos_data, factor, arrastre, politica, sigap_ok, sigap_conexion):
        es_sigap = constructor == "SIGAP (query)"
        if es_sigap:
            nodos_data = sigap_ok
        if not n_clicks or not nombre or not nodos_data:
            return no_update, no_update, no_update, no_update

        try:
            if nombre in ipi_store.listar_sensores():
                alerta = _alerta(
                    f"Ya existe un sensor con el nombre '{nombre}'.",
                    "Nombre duplicado", "red", "lucide:x-circle",
                )
                return alerta, no_update, no_update, no_update

            signo_a = int(signo_a_str)
            signo_b = int(signo_b_str) if biaxial else signo_a
            longitud_f = float(longitud)
            arrastre_f = float(arrastre) if arrastre is not None else 24.0
            politica_f = politica if politica in ("interpolar", "recto") else "interpolar"
            num_nodos = len(nodos_data)
            unidad_raw = funciones_ipi.UNIDAD_RAW.get(formula, "")

            if formula == "digits_lineal":
                if factor is None or float(factor) <= 0:
                    alerta = _alerta(
                        "La fórmula 'digits_lineal' requiere un factor de calibración > 0.",
                        "Factor requerido", "red", "lucide:x-circle",
                    )
                    return alerta, no_update, no_update, no_update
                factor_f = float(factor)
            else:
                factor_f = None

            ordenados = sorted(nodos_data, key=lambda r: r["segment"])
            columnas_orden = [r["columna_dat"] for r in ordenados]

            if es_sigap:
                config_importador = {
                    "origen": "sigap",
                    "conexion": sigap_conexion,
                    "sensores": columnas_orden,
                    "longitud_segmento_m": longitud_f,
                    "signo_a": signo_a,
                    "signo_b": signo_b,
                    "formula": formula,
                    "unidad_raw": unidad_raw,
                    "columnas_orden": columnas_orden,
                }
            else:
                umbral_i = int(umbral)
                descartar_val = descartar.strip() if descartar and descartar.strip() else None
                config_importador = {
                    "origen": "dat",
                    "canal": canal,
                    "longitud_segmento_m": longitud_f,
                    "signo_a": signo_a,
                    "signo_b": signo_b,
                    "min_sensores_campana": umbral_i,
                    "descartar_antes_de": descartar_val,
                    "formula": formula,
                    "unidad_raw": unidad_raw,
                    "columnas_orden": columnas_orden,
                }

            info = {
                "nom_sensor": nombre,
                "adquisicion": "automatica",
                "constructor": constructor,
                "biaxial": 1 if biaxial else 0,
                "num_nodos": num_nodos,
                "disposicion": disposicion,
                "sentido_calculo": sentido,
                "config_importador": config_importador,
                # Claves aplanadas: config_normalizacion() las busca en el nivel superior
                "formula": formula,
                "signo_a": signo_a,
                "signo_b": signo_b,
                "longitud_m": longitud_f,
                "factor_calibracion": factor_f,
                "unidad_raw": unidad_raw,
                "arrastre_max_horas": arrastre_f,
                "politica_relleno": politica_f,
            }

            segmentos = [
                {
                    "segment": r["segment"],
                    "depth": r["segment"] * longitud_f,
                    "cota_abs": r.get("cota_abs"),
                    "longitud": longitud_f,
                    "nombre": r["columna_dat"],
                }
                for r in ordenados
            ]

            ipi_store.crear_sensor(nombre, info, segmentos)

            sensores = ipi_store.listar_sensores()
            alerta = _alerta(
                f"Sensor '{nombre}' creado con {num_nodos} segmentos.",
                "Sensor creado", "green", "lucide:check-circle",
            )
            return alerta, sensores, nombre, False

        except Exception:
            logger.exception("Error al crear sensor '%s'", nombre)
            alerta = _alerta(
                "Error al crear el sensor. Consulte el log para más detalles.",
                "Error", "red", "lucide:x-circle",
            )
            return alerta, no_update, no_update, no_update

    # ── d. Seleccion de sensor → poblar ipi-tubo ─────────────────────────────
    # AVISO: este callback escribe ipi-tubo desde ipi-selector-sensor.value.
    # Por tanto, ningún otro callback disparado por ese mismo Input puede leer
    # ipi-tubo como State con garantías: Dash los ejecuta en paralelo y el
    # lector verá el valor del sensor ANTERIOR. Ir a la fuente (ipi_store).

    @app.callback(
        Output("ipi-tubo", "data"),
        Output("ipi-sensor-label", "children"),
        Output("ipi-config-resultado", "children", allow_duplicate=True),
        Output("ipi-trabajo-intervalo", "disabled", allow_duplicate=True),
        Input("ipi-selector-sensor", "value"),
        prevent_initial_call="initial_duplicate",
    )
    def seleccionar_sensor(sensor_id):
        if not sensor_id:
            return None, dmc.Text("sin sensor", size="sm", c="dimmed"), None, no_update
        info = ipi_store.info_sensor(sensor_id)
        nodos = ipi_store.segmentos_sensor(sensor_id)
        # Prioridad: 1) segments.nombre (DB); 2) config_importador por origen; 3) sin nombre
        ci = info.get("config_importador") or {}
        origen = ci.get("origen", "dat")
        if origen == "sigap":
            nombres_fuente = ci.get("sensores") or ci.get("columnas_orden") or []
        else:
            nombres_fuente = ci.get("columnas_orden") or []
        for seg in nodos:
            if seg.get("nombre"):
                continue
            idx = seg["segment"]
            if idx < len(nombres_fuente):
                seg["nombre"] = nombres_fuente[idx]
        rango = ipi_store.rango_fechas(sensor_id)
        ts_referencias = ipi_store.referencias(sensor_id)
        datos = {
            "sensor_id": sensor_id,
            "info": info,
            "segmentos": nodos,
            "rango_fechas": list(rango),
            "biaxial": bool(info.get("biaxial")),
            "ts_referencias": ts_referencias,
        }
        aviso = None
        if info.get("trabajo_pendiente"):
            tipo_p = info["trabajo_pendiente"]
            aviso = _alerta(
                f"Un trabajo de '{tipo_p}' fue interrumpido. Vuelva a aplicar los cambios.",
                "Trabajo interrumpido", "orange", "lucide:alert-triangle",
            )

        # Si el calc no está vigente (p. ej. huella vencida tras un cambio de código)
        # y no hay trabajo en curso, lanza la regeneración en segundo plano y activa
        # el polling, en lugar de dejar que un callback posterior regenere síncrono.
        polling = no_update
        if (not ipi_trabajos.en_curso()
                and ts_referencias
                and ipi_store.timestamps_disponibles(sensor_id, solo_activas=True)
                and not ipi_calc.calc_vigente(sensor_id)):
            if ipi_trabajos.lanzar(sensor_id, "regenerar", {}):
                polling = False

        return datos, _chips_sensor(sensor_id, info, len(nodos), ts_referencias), aviso, polling

    # ── e. Habilitar boton Crear sensor ──────────────────────────────────────

    @app.callback(
        Output("ipi-alta-crear", "disabled"),
        Input("ipi-alta-nombre", "value"),
        Input("ipi-alta-nodos-store", "data"),
        Input("ipi-alta-sigap-ok", "data"),
        Input("ipi-alta-constructor", "value"),
        prevent_initial_call=True,
    )
    def habilitar_crear(nombre, nodos_data, sigap_ok, constructor):
        if not nombre:
            return True
        if constructor == "SIGAP (query)":
            return not bool(sigap_ok)
        return not bool(nodos_data)

    # ── f. Analisis del .dat → abrir modal con resumen ───────────────────────

    @app.callback(
        Output("ipi-import-modal", "opened"),
        Output("ipi-import-resumen", "children"),
        Output("ipi-import-resultado", "children"),
        Output("ipi-import-confirmar", "disabled"),
        Output("ipi-import-dat-meta", "data"),
        Output("ipi-import-dat-contorno-activo", "checked"),
        Output("ipi-import-dat-contorno-a0", "value"),
        Output("ipi-import-dat-contorno-aN", "label"),
        Output("ipi-import-dat-contorno-aN", "value"),
        Output("ipi-import-dat-contorno-b0", "value"),
        Output("ipi-import-dat-contorno-bN", "label"),
        Output("ipi-import-dat-contorno-bN", "value"),
        Output("ipi-import-dat-contorno-b0", "disabled"),
        Output("ipi-import-dat-contorno-bN", "disabled"),
        Input("ipi-dat-uploader", "contents"),
        State("ipi-dat-uploader", "filename"),
        State("ipi-tubo", "data"),
        prevent_initial_call=True,
    )
    def analizar_dat(contents, filename, tubo):
        _nu14 = (no_update,) * 14

        if contents is None:
            return _nu14

        if not tubo or not tubo.get("sensor_id"):
            return (False, no_update, _alerta(
                "Seleccione un sensor activo antes de importar un archivo.",
                "Sin sensor activo", "yellow", "lucide:alert-triangle",
            ), True) + (no_update,) * 10

        sensor_id = tubo["sensor_id"]

        try:
            _content_type, content_string = contents.split(",")
            decoded = base64.b64decode(content_string)

            info = ipi_store.info_sensor(sensor_id)
            config_importador = info.get("config_importador", {})

            resumen = funciones_importar_ipi.analizar_dat_worldsensing(decoded, config_importador)

            faltantes = resumen.get("sensores_faltantes", [])
            advertencias = resumen.get("advertencias", [])

            elementos = [
                dmc.Text(f"Archivo: {filename}", size="sm", fw=600, mb="xs"),
                dmc.Text(f"Campañas en el archivo: {resumen['num_campanas']}", size="sm"),
                dmc.Text(f"Campañas válidas (≥ umbral): {resumen['campanas_validas']}",
                         size="sm"),
                dmc.Text(f"Campañas descartadas: {resumen['campanas_descartadas']}", size="sm"),
            ]
            if resumen["rango_fechas"][0]:
                elementos.append(dmc.Text(
                    f"Rango: {resumen['rango_fechas'][0]} → {resumen['rango_fechas'][1]}",
                    size="sm",
                ))
            elementos.append(dmc.Text(
                f"Sensores encontrados: {len(resumen['sensores_encontrados'])} "
                f"/ {len(resumen['sensores_esperados'])}",
                size="sm", mb="xs",
            ))

            if faltantes:
                vista = faltantes[:5]
                sufijo = "…" if len(faltantes) > 5 else ""
                elementos.append(_alerta(
                    f"{', '.join(vista)}{sufijo}",
                    f"Sensores faltantes ({len(faltantes)})", "red", "lucide:x-circle",
                ))
            for adv in advertencias:
                elementos.append(_alerta(adv, "Aviso", "yellow", "lucide:alert-triangle"))

            # Precomprobación de contorno
            n_nodos = tubo.get("nodos", 1)
            ts_validos = resumen.get("ts_validos", [])
            ts_existentes = set(ipi_store.timestamps_disponibles(sensor_id))
            n_existentes = sum(1 for t in ts_validos if t in ts_existentes)
            ts_con_contorno = set(ipi_store.leer_contorno(sensor_id).keys())
            n_con_contorno = sum(
                1 for t in ts_validos if t in ts_existentes and t in ts_con_contorno
            )
            meta = {"n_existentes": n_existentes, "n_con_contorno": n_con_contorno}

            # Valores por defecto de contorno desde contorno_defecto del sensor
            cd = info.get("contorno_defecto") or {}
            cd_activo = bool(cd.get("activo", False))
            cd_a = cd.get("a", [])
            cd_a0 = float(cd_a[0][1]) if cd_a else 0.0
            cd_aN = float(cd_a[-1][1]) if len(cd_a) >= 2 else cd_a0
            cd_b = cd.get("b", [])
            cd_b0 = float(cd_b[0][1]) if cd_b else 0.0
            cd_bN = float(cd_b[-1][1]) if len(cd_b) >= 2 else cd_b0
            biaxial = bool(info.get("biaxial", False))
            b_dis = not biaxial
            label_aN = f"Eje A · nodo {n_nodos} (mm)"
            label_bN = f"Eje B · nodo {n_nodos} (mm)"

            return (True, html.Div(elementos), no_update, bool(faltantes),
                    meta, cd_activo, cd_a0, label_aN, cd_aN, cd_b0, label_bN, cd_bN,
                    b_dis, b_dis)

        except ValueError as e:
            return (True, html.Div([_alerta(
                str(e), "Error de formato", "red", "lucide:x-circle",
            )]), no_update, True) + (no_update,) * 10

        except Exception:
            logger.exception("Error al analizar archivo .dat")
            return (False, no_update, _alerta(
                "Error inesperado al analizar el archivo. Consulte el log.",
                "Error", "red", "lucide:x-circle",
            ), True) + (no_update,) * 10

    # ── f2. Aviso reactivo contorno DAT (switch ↔ meta store) ────────────────

    @app.callback(
        Output("ipi-import-dat-contorno-aviso", "children"),
        Input("ipi-import-dat-meta", "data"),
        Input("ipi-import-dat-contorno-activo", "checked"),
        prevent_initial_call=True,
    )
    def actualizar_aviso_dat(meta, activo):
        if not meta:
            return None
        n_exist = meta.get("n_existentes", 0)
        n_con = meta.get("n_con_contorno", 0)
        if activo and n_exist > 0:
            return _alerta(
                f"{n_exist} campaña(s) ya existen; su condición de contorno será sustituida "
                f"({n_con} la tenían).",
                "Contorno", "yellow", "lucide:alert-triangle",
            )
        if not activo and n_con > 0:
            return _alerta(
                f"Se eliminará la condición de contorno de {n_con} campaña(s) existentes.",
                "Contorno", "yellow", "lucide:alert-triangle",
            )
        return None

    # ── f2b. Aviso reactivo opción de referencia DAT ──────────────────────────

    @app.callback(
        Output("ipi-import-ref-info", "children"),
        Input("ipi-import-referencia", "value"),
        Input("ipi-import-dat-meta", "data"),
        State("ipi-tubo", "data"),
        prevent_initial_call=True,
    )
    def actualizar_ref_info_dat(opcion, _meta, tubo):
        ts_refs = (tubo or {}).get("ts_referencias") or []
        n_refs = len(ts_refs)
        if opcion == "primera":
            if n_refs:
                return dmc.Text(
                    f"El sensor ya tiene {n_refs} referencia(s); esta opción no las modificará.",
                    size="xs", c="dimmed",
                )
            return dmc.Text(
                "Se marcará la primera campaña importada como referencia.",
                size="xs", c="dimmed",
            )
        if opcion == "añadir-primera":
            return dmc.Text(
                "Se añadirá la primera campaña importada como referencia sin quitar las actuales.",
                size="xs", c="dimmed",
            )
        if opcion == "quitar-todas":
            if n_refs:
                return dmc.Text(
                    f"Se quitarán las {n_refs} referencia(s) actuales.",
                    size="xs", c="orange",
                )
            return dmc.Text("No hay referencias que quitar.", size="xs", c="dimmed")
        return None

    # ── g. Confirmar importacion ──────────────────────────────────────────────

    @app.callback(
        Output("ipi-import-modal", "opened", allow_duplicate=True),
        Output("ipi-import-resultado", "children", allow_duplicate=True),
        Output("ipi-tubo", "data", allow_duplicate=True),
        Output("ipi-import-dat-contorno-pending", "data"),
        Output("ipi-import-confirmar", "children"),
        Output("ipi-trabajo-intervalo", "disabled", allow_duplicate=True),
        Input("ipi-import-confirmar", "n_clicks"),
        State("ipi-dat-uploader", "contents"),
        State("ipi-tubo", "data"),
        State("ipi-import-marcar-validas", "checked"),
        State("ipi-import-referencia", "value"),
        State("ipi-import-dat-contorno-activo", "checked"),
        State("ipi-import-dat-contorno-a0", "value"),
        State("ipi-import-dat-contorno-aN", "value"),
        State("ipi-import-dat-contorno-b0", "value"),
        State("ipi-import-dat-contorno-bN", "value"),
        State("ipi-import-dat-meta", "data"),
        State("ipi-import-dat-contorno-pending", "data"),
        prevent_initial_call=True,
    )
    def confirmar_importacion(n_clicks, contents, tubo, marcar_validas, opcion_referencia,
                              cd_activo, cd_a0, cd_aN, cd_b0, cd_bN, meta, pending):
        if not n_clicks or not contents or not tubo:
            return no_update, no_update, no_update, no_update, no_update, no_update

        sensor_id = tubo.get("sensor_id")
        if not sensor_id:
            return (False, _alerta("Sin sensor activo.", "Error", "red", "lucide:x-circle"),
                    no_update, False, "Importar", no_update)
        if ipi_trabajos.en_curso(sensor_id):
            return (False, _alerta(
                "Hay un proceso de reconfiguración en curso. Espere a que termine.",
                "Ocupado", "yellow", "lucide:clock",
            ), no_update, False, "Importar", no_update)

        # Mecanismo de segundo clic si hay avisos de contorno
        n_exist = (meta or {}).get("n_existentes", 0)
        n_con = (meta or {}).get("n_con_contorno", 0)
        necesita_aviso = (cd_activo and n_exist > 0) or (not cd_activo and n_con > 0)
        if necesita_aviso and not pending:
            return no_update, no_update, no_update, True, "Confirmar sobrescritura", no_update

        try:
            _content_type, content_string = contents.split(",")
            decoded = base64.b64decode(content_string)

            info = ipi_store.info_sensor(sensor_id)
            config_importador = info.get("config_importador", {})

            # Config de normalizacion: longitud_segmento_m -> longitud_m
            _signo_imp = config_importador.get("signo", 1)
            config_norm = {
                "formula": config_importador.get("formula", "seno_grados"),
                "signo": _signo_imp,
                "signo_a": config_importador.get("signo_a", _signo_imp),
                "signo_b": config_importador.get("signo_b", _signo_imp),
                "longitud_m": config_importador.get("longitud_segmento_m", 1.0),
                "factor_calibracion": None,
                "unidad_raw": config_importador.get("unidad_raw", "deg"),
            }

            n_nodos = tubo.get("nodos", 1)
            biaxial = bool(info.get("biaxial", False))
            puntos_a = [(0, float(cd_a0 or 0)), (n_nodos, float(cd_aN or 0))]
            puntos_b = [(0, float(cd_b0 or 0)), (n_nodos, float(cd_bN or 0))] if biaxial else None

            def fn_contorno(ts_importados):
                if cd_activo:
                    for t in ts_importados:
                        ipi_store.sustituir_contorno(sensor_id, t, "a", puntos_a, origen="import")
                        if biaxial and puntos_b:
                            ipi_store.sustituir_contorno(sensor_id, t, "b", puntos_b, origen="import")
                elif n_con > 0:
                    ts_cc = set(ipi_store.leer_contorno(sensor_id).keys())
                    for t in ts_importados:
                        if t in ts_cc:
                            ipi_store.borrar_contorno(sensor_id, t)

            t0 = time.perf_counter()
            filas_raw = funciones_importar_ipi.parsear_dat_worldsensing(
                decoded, config_importador
            )
            ts_importados, modo_calc = _postprocesar_importacion(
                sensor_id, filas_raw, config_norm, bool(marcar_validas), opcion_referencia,
                fn_contorno=fn_contorno,
            )
            elapsed = time.perf_counter() - t0

            rango = ipi_store.rango_fechas(sensor_id)
            ts_refs_imp = ipi_store.referencias(sensor_id)
            tubo_actualizado = {
                **tubo,
                "rango_fechas": list(rango),
                "ts_referencias": ts_refs_imp,
            }

            ok = ipi_trabajos.lanzar(
                sensor_id, "calc_importacion", {"modo": modo_calc, "ts": ts_importados}
            )

            elementos = [_alerta(
                f"{len(ts_importados)} campaña(s) importadas en {elapsed:.1f} s; "
                "cálculo en segundo plano.",
                "Importación completada", "green", "lucide:check-circle",
            )]
            if not ok:
                elementos.append(_alerta(
                    "Lecturas importadas; el cálculo queda pendiente: pulse Regenerar.",
                    "Cálculo pendiente", "yellow", "lucide:clock",
                ))
            if not ts_refs_imp:
                elementos.append(_alerta(
                    "Sin campaña de referencia: el cálculo de desplazamientos no estará "
                    "disponible hasta que se fije una.",
                    "Sin referencia", "yellow", "lucide:alert-triangle",
                ))

            intervalo_dis = not ok  # False activa polling; True lo deja desactivado
            return False, html.Div(elementos), tubo_actualizado, False, "Importar", intervalo_dis

        except Exception:
            logger.exception("Error al importar archivo .dat")
            return (False, _alerta(
                "Error al importar. Consulte el log para más detalles.",
                "Error de importación", "red", "lucide:x-circle",
            ), no_update, False, "Importar", no_update)

    # ── h. Cancelar importacion ───────────────────────────────────────────────

    @app.callback(
        Output("ipi-import-modal", "opened", allow_duplicate=True),
        Input("ipi-import-cancelar", "n_clicks"),
        prevent_initial_call=True,
    )
    def cancelar_importacion(n_clicks):
        if not n_clicks:
            return no_update
        return False

    # ── h2. Visibilidad uploader .dat / botón SIGAP ───────────────────────────

    @app.callback(
        Output("ipi-dat-uploader", "style"),
        Output("ipi-sigap-importar", "style"),
        Input("ipi-tubo", "data"),
        prevent_initial_call=True,
    )
    def alternar_uploader_sigap(tubo):
        if not tubo:
            return {}, {"display": "none"}
        info = tubo.get("info", {})
        origen = (info.get("config_importador") or {}).get("origen", "dat")
        if origen == "sigap":
            return {"display": "none"}, {}
        return {}, {"display": "none"}

    # ── h3. Abrir modal SIGAP con fechas por defecto ──────────────────────────

    @app.callback(
        Output("ipi-sigap-modal", "opened"),
        Output("ipi-sigap-desde-fecha", "value"),
        Output("ipi-sigap-desde-hora", "value"),
        Output("ipi-sigap-hasta-fecha", "value"),
        Output("ipi-sigap-hasta-hora", "value"),
        Output("ipi-sigap-umbral", "value"),
        Output("ipi-sigap-referencia", "value"),
        Output("ipi-sigap-contorno-activo", "checked"),
        Output("ipi-sigap-contorno-a0", "value"),
        Output("ipi-sigap-contorno-aN", "label"),
        Output("ipi-sigap-contorno-aN", "value"),
        Output("ipi-sigap-contorno-b0", "value"),
        Output("ipi-sigap-contorno-bN", "label"),
        Output("ipi-sigap-contorno-bN", "value"),
        Output("ipi-sigap-contorno-b0", "disabled"),
        Output("ipi-sigap-contorno-bN", "disabled"),
        Input("ipi-sigap-importar", "n_clicks"),
        State("ipi-tubo", "data"),
        prevent_initial_call=True,
    )
    def abrir_sigap_modal(n_clicks, tubo):
        _nu16 = (no_update,) * 16
        if not n_clicks or not tubo:
            return _nu16
        sensor_id = tubo.get("sensor_id")
        if not sensor_id:
            return _nu16

        info = tubo.get("info", {})
        ci = info.get("config_importador") or {}
        conexion = ci.get("conexion")
        sensores = ci.get("sensores") or []
        n_segs = len(tubo.get("segmentos", []))
        umbral = ci.get("min_sensores_campana", n_segs)

        ahora = datetime.datetime.now()
        hasta_fecha = ahora.date().isoformat()
        hasta_hora = ahora.strftime("%H:%M")

        rango = tubo.get("rango_fechas", [None, None])
        tiene_campanas = bool(rango and rango[0])
        referencia_def = "no-cambiar" if tiene_campanas else "primera"

        if tiene_campanas and rango[1]:
            try:
                dt_max = datetime.datetime.fromisoformat(rango[1])
                dt_desde = dt_max - datetime.timedelta(hours=3)
            except (ValueError, TypeError):
                dt_desde = ahora - datetime.timedelta(hours=3)
        elif conexion and sensores:
            try:
                fm = funciones_importar_sigap.fecha_min_cadena(conexion, sensores)
                dt_desde = datetime.datetime.fromisoformat(fm) if fm else ahora - datetime.timedelta(hours=3)
            except Exception:
                dt_desde = ahora - datetime.timedelta(hours=3)
        else:
            dt_desde = ahora - datetime.timedelta(hours=3)

        desde_fecha = dt_desde.date().isoformat()
        desde_hora = dt_desde.strftime("%H:%M")

        # Poblar campos de contorno desde contorno_defecto del sensor
        n_nodos = tubo.get("nodos", 1)
        cd = info.get("contorno_defecto") or {}
        cd_activo = bool(cd.get("activo", False))
        cd_a = cd.get("a", [])
        cd_a0 = float(cd_a[0][1]) if cd_a else 0.0
        cd_aN_v = float(cd_a[-1][1]) if len(cd_a) >= 2 else cd_a0
        cd_b = cd.get("b", [])
        cd_b0 = float(cd_b[0][1]) if cd_b else 0.0
        cd_bN_v = float(cd_b[-1][1]) if len(cd_b) >= 2 else cd_b0
        biaxial = bool(info.get("biaxial", False))
        b_dis = not biaxial
        label_aN = f"Eje A · nodo {n_nodos} (mm)"
        label_bN = f"Eje B · nodo {n_nodos} (mm)"

        return (True, desde_fecha, desde_hora, hasta_fecha, hasta_hora, umbral, referencia_def,
                cd_activo, cd_a0, label_aN, cd_aN_v, cd_b0, label_bN, cd_bN_v, b_dis, b_dis)

    # ── h4. Consultar SIGAP ───────────────────────────────────────────────────

    @app.callback(
        Output("ipi-sigap-resumen", "children"),
        Output("ipi-sigap-grid", "rowData"),
        Output("ipi-sigap-grid", "selectedRows"),
        Output("ipi-sigap-params", "data"),
        Input("ipi-sigap-consultar", "n_clicks"),
        State("ipi-tubo", "data"),
        State("ipi-sigap-desde-fecha", "value"),
        State("ipi-sigap-desde-hora", "value"),
        State("ipi-sigap-hasta-fecha", "value"),
        State("ipi-sigap-hasta-hora", "value"),
        State("ipi-sigap-umbral", "value"),
        prevent_initial_call=True,
    )
    def consultar_sigap(n_clicks, tubo, desde_fecha, desde_hora, hasta_fecha, hasta_hora, umbral):
        if not n_clicks or not tubo:
            return no_update, no_update, no_update, no_update
        sensor_id = tubo.get("sensor_id")
        if not sensor_id:
            return no_update, no_update, no_update, no_update

        info = tubo.get("info", {})
        ci = info.get("config_importador") or {}
        conexion = ci.get("conexion")
        sensores = ci.get("sensores") or []
        n_segs = len(tubo.get("segmentos", []))

        desde_h = (desde_hora or "00:00")[:5]
        hasta_h = (hasta_hora or "23:59")[:5]
        desde = f"{desde_fecha}T{desde_h}:00" if desde_fecha else None
        hasta = f"{hasta_fecha}T{hasta_h}:59" if hasta_fecha else None

        if not conexion or not sensores or not desde or not hasta:
            return _alerta("Faltan parámetros de consulta.", "Sin datos",
                           "yellow", "lucide:alert-triangle"), [], [], None

        umbral_int = int(umbral) if umbral is not None else n_segs

        try:
            filas = funciones_importar_sigap.consultar_medidas(conexion, sensores, desde, hasta)
        except Exception as exc:
            return _alerta(
                f"Error de conexión con '{conexion}': {exc}",
                "Error de conexión", "red", "lucide:x-circle",
            ), [], [], None

        if not filas:
            return _alerta("Sin medidas en el rango indicado.", "Sin datos",
                           "yellow", "lucide:info"), [], [], None

        campanas = funciones_importar_sigap.resumir_campanas(filas, n_segs)
        ts_existentes = set(ipi_store.timestamps_disponibles(sensor_id))
        ts_repetidas_list = [c["ts"] for c in campanas if c["ts"] in ts_existentes]
        guardados = (
            ipi_store.segmentos_reportados_por_campana(sensor_id, ts_repetidas_list)
            if ts_repetidas_list else {}
        )

        row_data = []
        for c in campanas:
            ts = c["ts"]
            n_val = c["n_validos"]
            if ts in ts_existentes:
                estado = "repetida"
            elif n_val >= umbral_int:
                estado = "nueva"
            else:
                estado = "incompleta"
            row_data.append({
                "ts":        ts,
                "fecha":     ts,
                "nodos":     f"{n_val}/{n_segs}",
                "estado":    estado,
                "guardados": str(guardados.get(ts, "")) if estado == "repetida" else "",
            })

        preseleccionadas = [r for r in row_data if r["estado"] == "nueva"]
        n_nuevas   = sum(1 for r in row_data if r["estado"] == "nueva")
        n_incomp   = sum(1 for r in row_data if r["estado"] == "incompleta")
        n_rep      = sum(1 for r in row_data if r["estado"] == "repetida")
        ts_sorted  = sorted(c["ts"] for c in campanas)
        rango_txt  = (f"{ts_sorted[0][:10]} → {ts_sorted[-1][:10]}") if ts_sorted else ""
        resumen_txt = (
            f"Total: {len(campanas)} | Nuevas: {n_nuevas} | "
            f"Incompletas: {n_incomp} | Repetidas: {n_rep}"
            + (f" | Rango: {rango_txt}" if rango_txt else "")
        )

        params = {
            "conexion": conexion,
            "sensores": sensores,
            "desde": desde,
            "hasta": hasta,
            "umbral": umbral_int,
        }
        return dmc.Text(resumen_txt, size="sm"), row_data, preseleccionadas, params

    # ── h5. Marcar nuevas / Ninguna ───────────────────────────────────────────

    @app.callback(
        Output("ipi-sigap-grid", "selectedRows", allow_duplicate=True),
        Input("ipi-sigap-sel-nuevas", "n_clicks"),
        Input("ipi-sigap-sel-ninguna", "n_clicks"),
        State("ipi-sigap-grid", "rowData"),
        prevent_initial_call=True,
    )
    def seleccion_rapida_sigap(_n_nuevas, _n_ninguna, row_data):
        from dash import callback_context
        triggered = callback_context.triggered_id
        if not row_data:
            return no_update
        if triggered == "ipi-sigap-sel-nuevas":
            return [r for r in row_data if r["estado"] == "nueva"]
        if triggered == "ipi-sigap-sel-ninguna":
            return []
        return no_update

    # ── h6. Aviso de sobrescritura (reactivo a la selección y al switch contorno) ──

    @app.callback(
        Output("ipi-sigap-aviso", "children"),
        Output("ipi-sigap-confirm-pending", "data"),
        Input("ipi-sigap-grid", "selectedRows"),
        Input("ipi-sigap-contorno-activo", "checked"),
        State("ipi-tubo", "data"),
        prevent_initial_call=True,
    )
    def actualizar_aviso_sigap(selected, cd_activo, tubo):
        ts_repetidas = [r["ts"] for r in (selected or []) if r.get("estado") == "repetida"]
        n_rep = len(ts_repetidas)

        sensor_id = (tubo or {}).get("sensor_id")
        ts_con_contorno: set[str] = set()
        if sensor_id and ts_repetidas:
            ts_con_contorno = set(ipi_store.leer_contorno(sensor_id).keys())
        n_con = sum(1 for t in ts_repetidas if t in ts_con_contorno)

        partes: list[str] = []
        if n_rep > 0:
            partes.append(
                f"Se sobrescribirán {n_rep} campaña(s) ya guardadas y se recalculará la serie completa."
            )
        if cd_activo and n_rep > 0:
            partes.append(f"Su condición de contorno será sustituida ({n_con} la tenían).")
        elif not cd_activo and n_con > 0:
            partes.append(
                f"Se eliminará la condición de contorno de {n_con} campaña(s) existentes."
            )

        if partes:
            return _alerta(
                " ".join(partes),
                "Advertencia de importación", "yellow", "lucide:alert-triangle",
            ), False
        return None, False

    # ── h6b. Aviso reactivo opción de referencia SIGAP ────────────────────────

    @app.callback(
        Output("ipi-sigap-ref-info", "children"),
        Input("ipi-sigap-referencia", "value"),
        State("ipi-tubo", "data"),
        prevent_initial_call=True,
    )
    def actualizar_ref_info_sigap(opcion, tubo):
        ts_refs = (tubo or {}).get("ts_referencias") or []
        n_refs = len(ts_refs)
        if opcion == "primera":
            if n_refs:
                return dmc.Text(
                    f"El sensor ya tiene {n_refs} referencia(s); esta opción no las modificará.",
                    size="xs", c="dimmed",
                )
            return dmc.Text(
                "Se marcará la primera campaña importada como referencia.",
                size="xs", c="dimmed",
            )
        if opcion == "añadir-primera":
            return dmc.Text(
                "Se añadirá la primera campaña importada como referencia sin quitar las actuales.",
                size="xs", c="dimmed",
            )
        if opcion == "quitar-todas":
            if n_refs:
                return dmc.Text(
                    f"Se quitarán las {n_refs} referencia(s) actuales.",
                    size="xs", c="orange",
                )
            return dmc.Text("No hay referencias que quitar.", size="xs", c="dimmed")
        return None

    # ── h7. Confirmar importación SIGAP (dos clics si hay repetidas) ──────────

    @app.callback(
        Output("ipi-sigap-modal", "opened", allow_duplicate=True),
        Output("ipi-import-resultado", "children", allow_duplicate=True),
        Output("ipi-tubo", "data", allow_duplicate=True),
        Output("ipi-sigap-confirm-pending", "data", allow_duplicate=True),
        Output("ipi-sigap-confirmar", "children"),
        Output("ipi-trabajo-intervalo", "disabled", allow_duplicate=True),
        Input("ipi-sigap-confirmar", "n_clicks"),
        State("ipi-sigap-grid", "selectedRows"),
        State("ipi-sigap-params", "data"),
        State("ipi-sigap-confirm-pending", "data"),
        State("ipi-sigap-marcar-validas", "checked"),
        State("ipi-sigap-referencia", "value"),
        State("ipi-sigap-umbral", "value"),
        State("ipi-sigap-contorno-activo", "checked"),
        State("ipi-sigap-contorno-a0", "value"),
        State("ipi-sigap-contorno-aN", "value"),
        State("ipi-sigap-contorno-b0", "value"),
        State("ipi-sigap-contorno-bN", "value"),
        State("ipi-tubo", "data"),
        prevent_initial_call=True,
    )
    def confirmar_sigap(n_clicks, selected, params, pending, marcar_validas,
                        opcion_referencia, umbral, cd_activo, cd_a0, cd_aN, cd_b0, cd_bN,
                        tubo):
        if not n_clicks or not selected or not params or not tubo:
            return no_update, no_update, no_update, no_update, no_update, no_update

        n_rep = sum(1 for r in selected if r.get("estado") == "repetida")
        if n_rep > 0 and not pending:
            return no_update, no_update, no_update, True, "Confirmar sobrescritura", no_update

        sensor_id = tubo.get("sensor_id")
        if not sensor_id:
            return (no_update,
                    _alerta("Sin sensor activo.", "Error", "red", "lucide:x-circle"),
                    no_update, False, "Confirmar", no_update)
        if ipi_trabajos.en_curso(sensor_id):
            return (no_update, _alerta(
                "Hay un proceso de reconfiguración en curso. Espere a que termine.",
                "Ocupado", "yellow", "lucide:clock",
            ), no_update, False, "Confirmar", no_update)

        conexion = params.get("conexion")
        sensores = params.get("sensores") or []
        desde = params.get("desde")
        hasta = params.get("hasta")
        ts_seleccionados = {r["ts"] for r in selected}

        try:
            filas_all = funciones_importar_sigap.consultar_medidas(conexion, sensores, desde, hasta)
        except Exception as exc:
            return (no_update,
                    _alerta(f"Error de conexión: {exc}", "Error", "red", "lucide:x-circle"),
                    no_update, False, "Confirmar", no_update)

        filas_raw = [f for f in filas_all if f["ts"] in ts_seleccionados]

        info = ipi_store.info_sensor(sensor_id)
        _signo = info.get("signo", 1)
        config_norm = {
            "formula":            info.get("formula", "seno_grados"),
            "signo":              _signo,
            "signo_a":            info.get("signo_a", _signo),
            "signo_b":            info.get("signo_b", _signo),
            "longitud_m":         float(info.get("longitud_m") or 1.0),
            "factor_calibracion": info.get("factor_calibracion"),
            "unidad_raw":         info.get("unidad_raw", "deg"),
        }

        n_nodos = len(ipi_store.segmentos_sensor(sensor_id))
        biaxial = bool(info.get("biaxial", False))
        puntos_a_sig = [(0, float(cd_a0 or 0)), (n_nodos, float(cd_aN or 0))]
        puntos_b_sig = [(0, float(cd_b0 or 0)), (n_nodos, float(cd_bN or 0))] if biaxial else None

        def fn_contorno_sigap(ts_importados):
            if cd_activo:
                for t in ts_importados:
                    ipi_store.sustituir_contorno(sensor_id, t, "a", puntos_a_sig, origen="import")
                    if biaxial and puntos_b_sig:
                        ipi_store.sustituir_contorno(sensor_id, t, "b", puntos_b_sig, origen="import")
            else:
                ts_cc = set(ipi_store.leer_contorno(sensor_id).keys())
                for t in ts_importados:
                    if t in ts_cc:
                        ipi_store.borrar_contorno(sensor_id, t)

        try:
            ts_importados, modo_calc = _postprocesar_importacion(
                sensor_id, filas_raw, config_norm, bool(marcar_validas), opcion_referencia,
                fn_contorno=fn_contorno_sigap,
            )
        except Exception:
            logger.exception("confirmar_sigap: error en postproceso sensor=%s", sensor_id)
            return (no_update,
                    _alerta("Error al importar. Consulte el log.",
                            "Error de importación", "red", "lucide:x-circle"),
                    no_update, False, "Confirmar", no_update)

        if umbral is not None:
            try:
                ipi_store.actualizar_config_importador(
                    sensor_id, {"min_sensores_campana": int(umbral)}
                )
            except ValueError:
                pass

        rango = ipi_store.rango_fechas(sensor_id)
        tubo_actualizado = {
            **tubo,
            "rango_fechas":  list(rango),
            "ts_referencias": ipi_store.referencias(sensor_id),
        }

        ok = ipi_trabajos.lanzar(
            sensor_id, "calc_importacion", {"modo": modo_calc, "ts": ts_importados}
        )

        if ok:
            resultado = _alerta(
                f"{len(ts_importados)} campaña(s) importadas desde SIGAP; "
                "cálculo en segundo plano.",
                "Importación completada", "green", "lucide:check-circle",
            )
        else:
            resultado = html.Div([
                _alerta(
                    f"{len(ts_importados)} campaña(s) importadas desde SIGAP.",
                    "Importación completada", "green", "lucide:check-circle",
                ),
                _alerta(
                    "Lecturas importadas; el cálculo queda pendiente: pulse Regenerar.",
                    "Cálculo pendiente", "yellow", "lucide:clock",
                ),
            ])

        intervalo_dis = not ok
        return False, resultado, tubo_actualizado, False, "Confirmar", intervalo_dis

    # ── i. Rango por defecto al cambiar de sensor ─────────────────────────────

    @app.callback(
        Output("ipi-campanas-rango", "value"),
        Output("ipi-campanas-rango", "minDate"),
        Output("ipi-campanas-rango", "maxDate"),
        Input("ipi-selector-sensor", "value"),
        prevent_initial_call=True,
    )
    def fijar_rango_defecto(sensor_id):
        if not sensor_id:
            return None, None, None
        rango = ipi_store.rango_fechas(sensor_id)
        if not rango or not rango[0]:
            return None, None, None
        ts_min = rango[0][:10]
        ts_max = rango[1][:10]
        fecha_max = datetime.date.fromisoformat(ts_max)
        fecha_desde = (fecha_max - datetime.timedelta(days=30)).isoformat()
        return [fecha_desde, ts_max], ts_min, ts_max

    # ── j. Cargar campañas del rango ──────────────────────────────────────────
    # Disparadores: selector de sensor o botón "Aplicar rango".
    # ipi-tubo solo como State, nunca como Input: usarlo como Input causaba que al
    # guardar cambios (callback m) se sobreescribiera el rango y se vaciaran los pendientes.

    @app.callback(
        Output("ipi-campanas-grid", "rowData"),
        Output("ipi-campanas-aviso", "children"),
        Output("ipi-campanas-todas-validas", "disabled"),
        Output("ipi-campanas-todas-descartadas", "disabled"),
        Output("ipi-campanas-pendientes", "data"),
        Output("ipi-campanas-grid", "selectedRows", allow_duplicate=True),
        Input("ipi-selector-sensor", "value"),
        Input("ipi-campanas-aplicar", "n_clicks"),
        State("ipi-campanas-rango", "value"),
        State("ipi-campanas-pendientes", "data"),
        prevent_initial_call=True,
    )
    def cargar_rango(sensor_id, n_clicks, rango_val, pendientes):
        from dash import callback_context
        if not sensor_id:
            return [], None, True, True, no_update, []

        triggered_id = callback_context.triggered_id

        if triggered_id == "ipi-selector-sensor":
            rango_sensor = ipi_store.rango_fechas(sensor_id)
            if not rango_sensor or not rango_sensor[0]:
                return [], None, True, True, dict(_PENDIENTES_VACIOS), []
            fecha_max = datetime.date.fromisoformat(rango_sensor[1][:10])
            desde = (fecha_max - datetime.timedelta(days=30)).isoformat()
            hasta = rango_sensor[1][:10]
            pendientes_salida = dict(_PENDIENTES_VACIOS)
            pendientes_aplicar = None
        else:
            if not rango_val or len(rango_val) < 2 or not rango_val[0] or not rango_val[1]:
                aviso = _alerta(
                    "Seleccione un rango de fechas válido.",
                    "Rango vacío", "yellow", "lucide:alert-triangle",
                )
                return [], aviso, True, True, no_update, []
            desde, hasta = rango_val[0], rango_val[1]
            pendientes_salida = no_update
            pendientes_aplicar = pendientes

        n = ipi_store.contar_campanas(sensor_id, desde, hasta)
        if n > _MAX_FILAS_TABLA:
            aviso = _alerta(
                f"El rango contiene {n} campañas (tope: {_MAX_FILAS_TABLA}). Reduzca el rango.",
                "Demasiadas campañas", "yellow", "lucide:alert-triangle",
            )
            return [], aviso, True, True, pendientes_salida, []
        if n == 0:
            aviso = _alerta(
                "No hay campañas en el rango seleccionado.",
                "Sin datos", "blue", "lucide:info",
            )
            return [], aviso, True, True, pendientes_salida, []

        filas = ipi_store.listar_campanas(sensor_id, desde, hasta, limite=_MAX_FILAS_TABLA)
        # Columna "Completa": se omite si supera 300 ms (ver APRENDIZAJES §Fase 3)
        t0_c = time.perf_counter()
        try:
            filas_c = _calcular_completa(filas, sensor_id)
            ms_c = (time.perf_counter() - t0_c) * 1000
            if ms_c > 300:
                logger.warning(
                    "cargar_rango: _calcular_completa %.0f ms > 300 ms (%d filas) — omitida",
                    ms_c, len(filas),
                )
            else:
                filas = filas_c
                logger.info(
                    "cargar_rango: _calcular_completa %.0f ms (%d filas)",
                    ms_c, len(filas),
                )
        except Exception:
            logger.exception("cargar_rango: error en _calcular_completa — columna omitida")
        filas = _aplicar_pendientes(filas, pendientes_aplicar)
        return filas, None, False, False, pendientes_salida, []

    # ── k. Edición de celda → acumular en pendientes ──────────────────────────
    # MINA DE VERSIÓN: en dash-ag-grid 33.x (IncliData) cellValueChanged entrega un
    # único dict. En 35.x entrega una lista de dicts (soporta paste y edición en bloque).
    # Traza original: AttributeError: 'list' object has no attribute 'get'
    #   en pages/ipi.py, línea 574, `col_id = cell_changed.get("colId")`.
    # Se normalizan las dos formas para tolerar cualquier versión sin anclarla.

    @app.callback(
        Output("ipi-campanas-pendientes", "data", allow_duplicate=True),
        Output("ipi-campanas-log", "children"),
        Output("ipi-campanas-grid", "rowData", allow_duplicate=True),
        Output("ipi-campanas-guardar", "disabled"),
        Output("ipi-campanas-descartar", "disabled"),
        Input("ipi-campanas-grid", "cellValueChanged"),
        State("ipi-campanas-grid", "rowData"),
        State("ipi-campanas-pendientes", "data"),
        State("ipi-campanas-log", "children"),
        prevent_initial_call=True,
    )
    def editar_celda(cell_changed, row_data, pendientes, log_children):
        if not cell_changed:
            return no_update, no_update, no_update, no_update, no_update

        # Normalizar: v33 entrega dict, v35 entrega lista. Se toleran las dos formas.
        if isinstance(cell_changed, dict):
            cambios = [cell_changed]
        else:
            cambios = list(cell_changed)

        cambios_aplicables = [
            c for c in cambios
            if isinstance(c, dict)
            and c.get("colId") in ("activa", "referencia")
            and c.get("data", {}).get("ts")
        ]
        if not cambios_aplicables:
            return no_update, no_update, no_update, no_update, no_update

        pendientes = dict(pendientes) if pendientes else {}
        pendientes.setdefault("activa", {})
        pendientes.setdefault("referencia", {})
        log_children = list(log_children) if log_children else []
        row_data = list(row_data) if row_data else []
        ahora = datetime.datetime.now().strftime("%H:%M:%S")

        for cambio in cambios_aplicables:
            col_id = cambio["colId"]
            ts = cambio["data"]["ts"]
            nuevo_valor = bool(cambio.get("value"))

            if col_id == "activa":
                # Guard: no desactivar si la fila tiene referencia=True (ya en BD o pendiente)
                if not nuevo_valor:
                    ref_en_bd = bool(cambio["data"].get("referencia"))
                    ref_pendiente = pendientes["referencia"].get(ts)
                    tiene_ref = ref_en_bd if ref_pendiente is None else ref_pendiente
                    if tiene_ref:
                        log_children.append(html.Div(
                            f"[{ahora}] {ts}: no se puede desactivar (es referencia)",
                            style={"fontSize": "0.875rem", "color": "var(--mantine-color-orange-6)"},
                        ))
                        continue
                pendientes["activa"][ts] = nuevo_valor
                marca = "✓" if nuevo_valor else "✗"
                log_children.append(html.Div(
                    f"[{ahora}] {ts}: activa → {marca}",
                    style={"fontSize": "0.875rem"},
                ))
            else:  # referencia — dict, no exclusiva
                pendientes["referencia"][ts] = nuevo_valor
                if nuevo_valor:
                    row_data = [{**f, "referencia": f["ts"] == ts or bool(f.get("referencia"))} for f in row_data]
                    log_children.append(html.Div(
                        f"[{ahora}] Referencia añadida: {ts}",
                        style={"fontSize": "0.875rem"},
                    ))
                else:
                    row_data = [{**f, "referencia": False if f["ts"] == ts else bool(f.get("referencia"))} for f in row_data]
                    log_children.append(html.Div(
                        f"[{ahora}] Referencia quitada: {ts}",
                        style={"fontSize": "0.875rem"},
                    ))

        return pendientes, log_children, row_data, False, False

    # ── l. Marcado en bloque ──────────────────────────────────────────────────

    @app.callback(
        Output("ipi-campanas-pendientes", "data", allow_duplicate=True),
        Output("ipi-campanas-log", "children", allow_duplicate=True),
        Output("ipi-campanas-grid", "rowData", allow_duplicate=True),
        Output("ipi-campanas-guardar", "disabled", allow_duplicate=True),
        Output("ipi-campanas-descartar", "disabled", allow_duplicate=True),
        Input("ipi-campanas-todas-validas", "n_clicks"),
        Input("ipi-campanas-todas-descartadas", "n_clicks"),
        State("ipi-campanas-grid", "rowData"),
        State("ipi-campanas-pendientes", "data"),
        State("ipi-campanas-log", "children"),
        prevent_initial_call=True,
    )
    def marcar_en_bloque(n_validas, n_descartadas, row_data, pendientes, log_children):
        from dash import callback_context
        triggered_id = callback_context.triggered_id
        if not triggered_id or not row_data:
            return no_update, no_update, no_update, no_update, no_update

        activa = triggered_id == "ipi-campanas-todas-validas"
        pendientes = dict(pendientes) if pendientes else {}
        pendientes.setdefault("activa", {})
        pendientes.setdefault("referencia", {})
        log_children = list(log_children) if log_children else []

        n_saltadas = 0
        for f in row_data:
            ts = f["ts"]
            if not activa:
                ref_pendiente = pendientes["referencia"].get(ts)
                tiene_ref = bool(f.get("referencia")) if ref_pendiente is None else ref_pendiente
                if tiene_ref:
                    n_saltadas += 1
                    continue
            pendientes["activa"][ts] = activa

        row_data = [
            {**f, "activa": activa}
            if (activa or not (
                pendientes["referencia"].get(f["ts"])
                if pendientes["referencia"].get(f["ts"]) is not None
                else bool(f.get("referencia"))
            ))
            else f
            for f in row_data
        ]
        accion = "válidas" if activa else "descartadas"
        ahora = datetime.datetime.now().strftime("%H:%M:%S")
        msg = f"[{ahora}] {len(row_data) - n_saltadas} campañas marcadas como {accion}"
        if n_saltadas:
            msg += f" ({n_saltadas} referencias saltadas)"
        log_children.append(html.Div(msg, style={"fontSize": "0.875rem"}))
        return pendientes, log_children, row_data, False, False

    # ── m. Guardar cambios → escribir en store ────────────────────────────────

    @app.callback(
        Output("ipi-campanas-grid", "rowData", allow_duplicate=True),
        Output("ipi-campanas-pendientes", "data", allow_duplicate=True),
        Output("ipi-campanas-guardar", "disabled", allow_duplicate=True),
        Output("ipi-campanas-descartar", "disabled", allow_duplicate=True),
        Output("ipi-campanas-log", "children", allow_duplicate=True),
        Output("ipi-tubo", "data", allow_duplicate=True),
        Output("ipi-sensor-label", "children", allow_duplicate=True),
        Output("ipi-trabajo-intervalo", "disabled", allow_duplicate=True),
        Output("ipi-campanas-grid", "selectedRows", allow_duplicate=True),
        Input("ipi-campanas-guardar", "n_clicks"),
        State("ipi-campanas-pendientes", "data"),
        State("ipi-tubo", "data"),
        State("ipi-campanas-grid", "rowData"),
        State("ipi-campanas-rango", "value"),
        State("ipi-campanas-log", "children"),
        prevent_initial_call=True,
    )
    def guardar_cambios(n_clicks, pendientes, tubo, row_data, rango_val, log_children):
        if not n_clicks or not pendientes or not tubo:
            return (no_update,) * 9
        sensor_id = tubo.get("sensor_id")
        if ipi_trabajos.en_curso(sensor_id):
            return (no_update,) * 9
        log_children = list(log_children) if log_children else []
        ahora = datetime.datetime.now().strftime("%H:%M:%S")
        try:
            activa_diff = pendientes.get("activa") or {}
            ref_diff: dict = pendientes.get("referencia") or {}
            contorno_diff = pendientes.get("contorno") or {}
            biaxial = tubo.get("biaxial", False)

            resultado_ref = ipi_store.aplicar_cambios_campanas(
                sensor_id,
                activa=activa_diff if activa_diff else None,
                referencia=ref_diff if ref_diff else None,
            )
            ref_cambio = bool(resultado_ref["refs_puestas"] or resultado_ref["refs_quitadas"])

            # Aplicar cambios de contorno pendientes
            n_aplicadas = 0
            n_quitadas = 0
            for ts, valor in contorno_diff.items():
                if valor is None:
                    ipi_store.borrar_contorno(sensor_id, ts)
                    n_quitadas += 1
                else:
                    puntos_a = [(int(p[0]), float(p[1])) for p in valor.get("a", [])]
                    if puntos_a:
                        ipi_store.sustituir_contorno(sensor_id, ts, "a", puntos_a, origen="manual")
                    if biaxial:
                        puntos_b = [(int(p[0]), float(p[1])) for p in valor.get("b", [])]
                        if puntos_b:
                            ipi_store.sustituir_contorno(sensor_id, ts, "b", puntos_b, origen="manual")
                    n_aplicadas += 1

            # Regenerar calc en segundo plano si cambia referencia o contorno desactualiza el calc
            intervalo_dis = no_update
            necesita_calc = ref_cambio or ipi_calc.calc_desactualizado(sensor_id)
            if necesita_calc:
                lanzado = ipi_trabajos.lanzar(sensor_id, "regenerar", {})
                if lanzado:
                    intervalo_dis = False
                else:
                    log_children.append(html.Div(
                        f"[{ahora}] Datos guardados — calc se regenerará al terminar el trabajo actual",
                        style={"fontSize": "0.875rem", "color": "var(--mantine-color-yellow-8)"},
                    ))

            ts_referencias_nuevas = ipi_store.referencias(sensor_id)
            tubo_actualizado = {**tubo, "ts_referencias": ts_referencias_nuevas}
            n_refs = len(ts_referencias_nuevas)
            if n_refs == 1:
                label = f"{sensor_id} · ref: {ts_referencias_nuevas[0][:10]}"
            elif n_refs > 1:
                label = f"{sensor_id} · {n_refs} refs"
            else:
                label = sensor_id

            filas = _filas_campanas(sensor_id, rango_val)

            n_activa = resultado_ref["activa_cambiadas"]
            msg = f"[{ahora}] Guardado: {n_activa} flags activa"
            if resultado_ref["refs_puestas"]:
                msg += f"; +{resultado_ref['refs_puestas']} refs"
            if resultado_ref["refs_quitadas"]:
                msg += f"; -{resultado_ref['refs_quitadas']} refs"
            if n_aplicadas:
                msg += f"; contorno aplicado a {n_aplicadas}"
            if n_quitadas:
                msg += f"; contorno quitado de {n_quitadas}"
            if necesita_calc and intervalo_dis is not no_update:
                msg += " → regenerando calc"
            log_children.append(html.Div(msg, style={"fontSize": "0.875rem"}))

            return (filas, dict(_PENDIENTES_VACIOS), True, True,
                    log_children, tubo_actualizado, label, intervalo_dis, [])

        except ValueError as exc:
            entrada = html.Div(
                f"[{ahora}] {exc}",
                style={"fontSize": "0.875rem", "color": "var(--mantine-color-orange-6)"},
            )
            log_children.append(entrada)
            return (no_update, pendientes, no_update, no_update,
                    log_children, no_update, no_update, no_update, no_update)
        except Exception:
            logger.exception("Error al guardar cambios de campañas")
            entrada = html.Div(
                f"[{ahora}] ERROR al guardar — ver log del servidor",
                style={"fontSize": "0.875rem", "color": "var(--mantine-color-red-6)"},
            )
            log_children.append(entrada)
            return (no_update, no_update, no_update, no_update,
                    log_children, no_update, no_update, no_update, no_update)

    # ── m2. Habilitar/deshabilitar botones de contorno según selección ───────────

    @app.callback(
        Output("ipi-campanas-aplicar-contorno", "disabled"),
        Output("ipi-campanas-quitar-contorno", "disabled"),
        Output("ipi-campanas-eliminar", "disabled"),
        Input("ipi-campanas-grid", "selectedRows"),
        prevent_initial_call=True,
    )
    def habilitar_botones_contorno(selected_rows):
        sin_sel = not selected_rows
        return sin_sel, sin_sel, sin_sel

    # ── m3. Abrir modal de contorno por campaña ───────────────────────────────

    @app.callback(
        Output("ipi-contorno-campana-modal", "opened"),
        Output("ipi-contorno-campana-activo", "checked"),
        Output("ipi-contorno-campana-a0", "value"),
        Output("ipi-contorno-campana-aN", "value"),
        Output("ipi-contorno-campana-b0", "value"),
        Output("ipi-contorno-campana-bN", "value"),
        Output("ipi-contorno-campana-b0", "disabled"),
        Output("ipi-contorno-campana-bN", "disabled"),
        Output("ipi-contorno-campana-aviso", "children"),
        Input("ipi-campanas-aplicar-contorno", "n_clicks"),
        State("ipi-campanas-grid", "selectedRows"),
        State("ipi-tubo", "data"),
        prevent_initial_call=True,
    )
    def abrir_contorno_campana_modal(n_clicks, selected_rows, tubo):
        if not n_clicks or not selected_rows or not tubo:
            return (no_update,) * 9
        sensor_id = tubo.get("sensor_id")
        biaxial = tubo.get("biaxial", False)
        info = tubo.get("info", {})
        b_dis = not biaxial
        a0, aN_val, b0, bN_val = 0.0, 0.0, 0.0, 0.0
        activo = True
        if len(selected_rows) == 1:
            ts = selected_rows[0].get("ts")
            if ts:
                ct = ipi_store.contorno_campana(sensor_id, ts)
                puntos_a = ct.get("a", [])
                puntos_b = ct.get("b", [])
                if puntos_a:
                    a0    = puntos_a[0][1]
                    aN_val = puntos_a[-1][1]
                    activo = True
                    if puntos_b:
                        b0    = puntos_b[0][1]
                        bN_val = puntos_b[-1][1]
                else:
                    cd = info.get("contorno_defecto") or {}
                    cd_a = cd.get("a", []); cd_b = cd.get("b", [])
                    a0    = cd_a[0][1] if len(cd_a) > 0 else 0.0
                    aN_val = cd_a[1][1] if len(cd_a) > 1 else 0.0
                    b0    = cd_b[0][1] if len(cd_b) > 0 else 0.0
                    bN_val = cd_b[1][1] if len(cd_b) > 1 else 0.0
                    activo = bool(cd.get("activo", False))
        else:
            cd = info.get("contorno_defecto") or {}
            cd_a = cd.get("a", []); cd_b = cd.get("b", [])
            a0    = cd_a[0][1] if len(cd_a) > 0 else 0.0
            aN_val = cd_a[1][1] if len(cd_a) > 1 else 0.0
            b0    = cd_b[0][1] if len(cd_b) > 0 else 0.0
            bN_val = cd_b[1][1] if len(cd_b) > 1 else 0.0
            activo = bool(cd.get("activo", False))
        ts_refs_ct = tubo.get("ts_referencias") or []
        r0 = ts_refs_ct[0] if ts_refs_ct else None
        sel_ts = {r.get("ts") for r in selected_rows}
        aviso = None
        if r0 and r0 in sel_ts:
            aviso = _alerta(
                "La campaña de referencia base (r0) está en la selección; no recibirá corrección de contorno.",
                "Aviso", "yellow", "lucide:alert-triangle",
            )
        return True, activo, a0, aN_val, b0, bN_val, b_dis, b_dis, aviso

    # ── m4. Confirmar contorno → escribir en pendientes ───────────────────────

    @app.callback(
        Output("ipi-campanas-pendientes", "data", allow_duplicate=True),
        Output("ipi-campanas-log", "children", allow_duplicate=True),
        Output("ipi-campanas-grid", "rowData", allow_duplicate=True),
        Output("ipi-campanas-guardar", "disabled", allow_duplicate=True),
        Output("ipi-campanas-descartar", "disabled", allow_duplicate=True),
        Output("ipi-contorno-campana-modal", "opened", allow_duplicate=True),
        Input("ipi-contorno-campana-confirmar", "n_clicks"),
        State("ipi-contorno-campana-a0", "value"),
        State("ipi-contorno-campana-aN", "value"),
        State("ipi-contorno-campana-b0", "value"),
        State("ipi-contorno-campana-bN", "value"),
        State("ipi-campanas-grid", "selectedRows"),
        State("ipi-campanas-grid", "rowData"),
        State("ipi-campanas-pendientes", "data"),
        State("ipi-campanas-log", "children"),
        State("ipi-tubo", "data"),
        prevent_initial_call=True,
    )
    def aplicar_contorno_a_pendientes(n_clicks, a0, aN_val, b0, bN_val,
                                      selected_rows, row_data, pendientes, log_children, tubo):
        if not n_clicks or not selected_rows or not tubo:
            return (no_update,) * 6
        biaxial = tubo.get("biaxial", False)
        n_nodos = len(tubo.get("segmentos", []))
        N = n_nodos if isinstance(n_nodos, int) else 1
        ts_refs_acp = tubo.get("ts_referencias") or []
        r0 = ts_refs_acp[0] if ts_refs_acp else None
        pendientes = dict(pendientes) if pendientes else {}
        pendientes.setdefault("activa", {})
        pendientes.setdefault("referencia", {})
        pendientes.setdefault("contorno", {})
        log_children = list(log_children) if log_children else []
        ahora = datetime.datetime.now().strftime("%H:%M:%S")
        contorno_nuevo = {
            "a": [[0, float(a0 or 0)], [N, float(aN_val or 0)]],
            "b": [[0, float(b0 or 0)], [N, float(bN_val or 0)]] if biaxial else [],
        }
        n_aplicadas = 0
        n_ref_skip = 0
        ts_aplicadas: set[str] = set()
        for row in selected_rows:
            ts = row.get("ts")
            if not ts:
                continue
            if ts == r0:
                n_ref_skip += 1
                continue
            pendientes["contorno"][ts] = contorno_nuevo
            ts_aplicadas.add(ts)
            n_aplicadas += 1
        row_data = list(row_data) if row_data else []
        resumen_a = f"{float(a0 or 0):.2f} | {float(aN_val or 0):.2f}"
        row_data = [
            {**f, "contorno_a": resumen_a if f["ts"] in ts_aplicadas else f.get("contorno_a", "—")}
            for f in row_data
        ]
        msg = f"[{ahora}] Contorno marcado para {n_aplicadas} campaña(s)"
        if n_ref_skip:
            msg += f" ({n_ref_skip} r0 ignorada)"
        log_children.append(html.Div(msg, style={"fontSize": "0.875rem"}))
        return pendientes, log_children, row_data, False, False, False

    # ── m5. Quitar contorno → marcar null en pendientes ───────────────────────

    @app.callback(
        Output("ipi-campanas-pendientes", "data", allow_duplicate=True),
        Output("ipi-campanas-log", "children", allow_duplicate=True),
        Output("ipi-campanas-grid", "rowData", allow_duplicate=True),
        Output("ipi-campanas-guardar", "disabled", allow_duplicate=True),
        Output("ipi-campanas-descartar", "disabled", allow_duplicate=True),
        Input("ipi-campanas-quitar-contorno", "n_clicks"),
        State("ipi-campanas-grid", "selectedRows"),
        State("ipi-campanas-grid", "rowData"),
        State("ipi-campanas-pendientes", "data"),
        State("ipi-campanas-log", "children"),
        State("ipi-tubo", "data"),
        prevent_initial_call=True,
    )
    def quitar_contorno_pendientes(n_clicks, selected_rows, row_data, pendientes, log_children, tubo):
        if not n_clicks or not selected_rows:
            return (no_update,) * 5
        ts_refs_qcp = (tubo.get("ts_referencias") or []) if tubo else []
        r0_q = ts_refs_qcp[0] if ts_refs_qcp else None
        pendientes = dict(pendientes) if pendientes else {}
        pendientes.setdefault("activa", {})
        pendientes.setdefault("referencia", {})
        pendientes.setdefault("contorno", {})
        log_children = list(log_children) if log_children else []
        ahora = datetime.datetime.now().strftime("%H:%M:%S")
        n_quitadas = 0
        n_ref_skip = 0
        ts_quitadas: set[str] = set()
        for row in selected_rows:
            ts = row.get("ts")
            if not ts:
                continue
            if ts == r0_q:
                n_ref_skip += 1
                continue
            pendientes["contorno"][ts] = None
            ts_quitadas.add(ts)
            n_quitadas += 1
        row_data = list(row_data) if row_data else []
        row_data = [
            {**f, "contorno_a": "—" if f["ts"] in ts_quitadas else f.get("contorno_a", "—")}
            for f in row_data
        ]
        msg = f"[{ahora}] Contorno marcado para quitar de {n_quitadas} campaña(s)"
        if n_ref_skip:
            msg += f" ({n_ref_skip} r0 ignorada)"
        log_children.append(html.Div(msg, style={"fontSize": "0.875rem"}))
        return pendientes, log_children, row_data, False, False

    # ── m6. Cancelar modal de contorno ────────────────────────────────────────

    @app.callback(
        Output("ipi-contorno-campana-modal", "opened", allow_duplicate=True),
        Input("ipi-contorno-campana-cancelar", "n_clicks"),
        prevent_initial_call=True,
    )
    def cancelar_contorno_modal(n_clicks):
        if not n_clicks:
            return no_update
        return False

    # ── n. Descartar cambios ──────────────────────────────────────────────────

    @app.callback(
        Output("ipi-campanas-pendientes", "data", allow_duplicate=True),
        Output("ipi-campanas-grid", "rowData", allow_duplicate=True),
        Output("ipi-campanas-guardar", "disabled", allow_duplicate=True),
        Output("ipi-campanas-descartar", "disabled", allow_duplicate=True),
        Output("ipi-campanas-log", "children", allow_duplicate=True),
        Output("ipi-campanas-grid", "selectedRows", allow_duplicate=True),
        Input("ipi-campanas-descartar", "n_clicks"),
        State("ipi-tubo", "data"),
        State("ipi-campanas-rango", "value"),
        State("ipi-campanas-log", "children"),
        prevent_initial_call=True,
    )
    def descartar_cambios(n_clicks, tubo, rango_val, log_children):
        if not n_clicks or not tubo:
            return (no_update,) * 6
        sensor_id = tubo.get("sensor_id")
        log_children = list(log_children) if log_children else []

        filas = _filas_campanas(sensor_id, rango_val)

        ahora = datetime.datetime.now().strftime("%H:%M:%S")
        log_children.append(html.Div(
            f"[{ahora}] Cambios descartados",
            style={"fontSize": "0.875rem"},
        ))
        return dict(_PENDIENTES_VACIOS), filas, True, True, log_children, []

    # ── ñ. Clic en celda ts → escribe ts en ipi-fecha-perfil ────────────────
    # Solo escribe el ts; el pintado de gráficos lo hace el callback o (abajo).

    @app.callback(
        Output("ipi-fecha-perfil", "data"),
        Input("ipi-campanas-grid", "cellClicked"),
        prevent_initial_call=True,
    )
    def seleccionar_fecha_perfil(cell_clicked):
        if not cell_clicked or cell_clicked.get("colId") != "ts":
            return no_update
        ts = cell_clicked.get("value")
        if not ts:
            return no_update
        return ts

    # ── o. ipi-fecha-perfil → sincronizar DatePicker y Select de hora ────────

    @app.callback(
        Output("ipi-perfil-fecha", "value"),
        Output("ipi-perfil-hora", "value"),
        Output("ipi-perfil-hora", "data"),
        Input("ipi-fecha-perfil", "data"),
        State("ipi-tubo", "data"),
        prevent_initial_call=True,
    )
    def sincronizar_selectores_desde_store(ts, tubo):
        if not ts or not tubo:
            return no_update, no_update, no_update
        sensor_id = tubo.get("sensor_id")
        if not sensor_id:
            return no_update, no_update, no_update
        dia = ts[:10]
        lista_ts = ipi_store.campanas_del_dia(sensor_id, dia, solo_activas=True)
        opciones = [{"label": t[11:], "value": t} for t in lista_ts]
        ts_seleccionado = ts if ts in lista_ts else (lista_ts[-1] if lista_ts else None)
        return dia, ts_seleccionado, opciones

    # ── p. DatePicker o Select de hora → escribir ts en ipi-fecha-perfil ─────

    @app.callback(
        Output("ipi-fecha-perfil", "data", allow_duplicate=True),
        Output("ipi-perfil-hora", "data", allow_duplicate=True),
        Output("ipi-perfil-hora", "value", allow_duplicate=True),
        Input("ipi-perfil-fecha", "value"),
        Input("ipi-perfil-hora", "value"),
        State("ipi-tubo", "data"),
        State("ipi-fecha-perfil", "data"),
        prevent_initial_call=True,
    )
    def sincronizar_store_desde_selectores(dia, hora_ts, tubo, ts_actual):
        from dash import callback_context
        triggered_id = callback_context.triggered_id
        if not tubo:
            return no_update, no_update, no_update
        sensor_id = tubo.get("sensor_id")
        if not sensor_id:
            return no_update, no_update, no_update

        if triggered_id == "ipi-perfil-fecha":
            if not dia:
                return no_update, no_update, no_update
            dia_str = dia if isinstance(dia, str) else str(dia)
            lista_ts = ipi_store.campanas_del_dia(sensor_id, dia_str, solo_activas=True)
            opciones = [{"label": t[11:], "value": t} for t in lista_ts]
            if not lista_ts:
                return no_update, opciones, None
            ts_nuevo = lista_ts[-1]
            if ts_nuevo == ts_actual:
                return no_update, opciones, ts_nuevo
            return ts_nuevo, opciones, ts_nuevo
        else:  # ipi-perfil-hora
            if not hora_ts or hora_ts == ts_actual:
                return no_update, no_update, no_update
            return hora_ts, no_update, no_update

    # ── q. Poblar minDate/maxDate del DatePicker de perfil al cambiar sensor ──

    @app.callback(
        Output("ipi-perfil-fecha", "minDate"),
        Output("ipi-perfil-fecha", "maxDate"),
        Input("ipi-tubo", "data"),
        prevent_initial_call=True,
    )
    def fijar_rango_datepicker_perfil(tubo):
        if not tubo:
            return None, None
        rango = tubo.get("rango_fechas", ["", ""])
        if not rango or not rango[0]:
            return None, None
        return rango[0][:10], rango[1][:10]

    # ── r. Ocultar columna B en sensores uniaxiales ──────────────────────────

    @app.callback(
        Output("ipi-col-b-desp", "style"),
        Output("ipi-col-b-incr", "style"),
        Input("ipi-tubo", "data"),
        prevent_initial_call=True,
    )
    def ocultar_columna_b(tubo):
        if not tubo:
            return no_update, no_update
        biaxial = tubo.get("biaxial", False)
        if biaxial:
            return {}, {}
        return {"display": "none"}, {"display": "none"}

    # ── s. Callback de pintado del perfil ─────────────────────────────────────

    @app.callback(
        Output("ipi-graf-desp-a", "figure"),
        Output("ipi-graf-desp-b", "figure"),
        Output("ipi-graf-incr-a", "figure"),
        Output("ipi-graf-incr-b", "figure"),
        Output("ipi-perfil-avisos", "children"),
        Input("ipi-fecha-perfil", "data"),
        Input("ipi-perfil-sin-corregir", "checked"),
        State("ipi-tubo", "data"),
        prevent_initial_call=True,
    )
    def pintar_perfil(ts, sin_corregir, tubo):
        import plotly.graph_objects as go

        def _fig_vacia():
            fig = go.Figure()
            fig.update_layout(
                paper_bgcolor="rgba(0,0,0,0)",
                plot_bgcolor="rgba(0,0,0,0)",
                margin=dict(l=50, r=20, t=45, b=50),
            )
            return fig

        figuras_vacias = (_fig_vacia(), _fig_vacia(), _fig_vacia(), _fig_vacia())

        if not ts or not tubo:
            return *figuras_vacias, None

        sensor_id = tubo.get("sensor_id")
        if ipi_trabajos.en_curso(sensor_id):
            aviso = _alerta(
                "Un proceso de reconfiguración está en curso. Espere a que termine.",
                "Ocupado", "yellow", "lucide:clock",
            )
            return *figuras_vacias, aviso

        nodos_meta = tubo.get("segmentos", [])

        if not tubo.get("ts_referencias"):
            aviso = _alerta(
                "No hay campaña de referencia fijada. Fije una referencia en la tabla de "
                "campañas (columna 'Referencia') y guarde los cambios.",
                "Sin referencia", "yellow", "lucide:alert-triangle",
            )
            return *figuras_vacias, aviso

        try:
            t0 = time.perf_counter()

            config = ipi_store.config_calculo(sensor_id)
            biaxial = config.get("biaxial", False)
            nodos_meta = tubo.get("segmentos", [])

            resultado = ipi_calc.perfil_campana(sensor_id, ts)
            if resultado is None:
                aviso = _alerta(
                    "Campaña anterior a la primera referencia: sin cálculo.",
                    "Sin cálculo", "yellow", "lucide:alert-triangle",
                )
                return *figuras_vacias, aviso

            filas_segs, filas_nodos, resumen = resultado

            contorno_ts = ipi_store.contorno_campana(sensor_id, ts)
            tiene_contorno = bool(contorno_ts.get("a") or contorno_ts.get("b"))
            nodos_sc = segs_sc = None
            if sin_corregir and tiene_contorno:
                res_sc = ipi_calc.perfil_campana(sensor_id, ts, sin_contorno=True)
                if res_sc is not None:
                    segs_sc, nodos_sc, _ = res_sc

            elapsed_ms = (time.perf_counter() - t0) * 1000
            logger.info(
                "pintar_perfil: sensor=%s ts=%s ciclo=%.1f ms huecos=%d arrastrados=%d",
                sensor_id, ts, elapsed_ms,
                resumen["huecos_a"], resumen["arrastrados_a"],
            )

            info_sensor_dict = tubo.get("info", {})
            disposicion = info_sensor_dict.get("disposicion", "vertical")
            config_fig = {**config, "disposicion": disposicion}

            fig_desp_a = funciones_ipi.construir_figura_perfil(
                filas_nodos, nodos_meta, "desp", config_fig,
                f"Desplazamiento Eje A · {ts[:10]}",
                eje="A", uirevision=f"perfil-desp-A-{sensor_id}",
                filas_sin_corregir=nodos_sc,
            )
            fig_desp_b = funciones_ipi.construir_figura_perfil(
                filas_nodos, nodos_meta, "desp", config_fig,
                f"Desplazamiento Eje B · {ts[:10]}",
                eje="B", uirevision=f"perfil-desp-B-{sensor_id}",
                filas_sin_corregir=nodos_sc,
            ) if biaxial else _fig_vacia()

            fig_incr_a = funciones_ipi.construir_figura_perfil(
                filas_segs, nodos_meta, "incr_dev", config_fig,
                f"Incremental Eje A · {ts[:10]}",
                eje="A", uirevision=f"perfil-incr-A-{sensor_id}",
                filas_sin_corregir=segs_sc,
            )
            fig_incr_b = funciones_ipi.construir_figura_perfil(
                filas_segs, nodos_meta, "incr_dev", config_fig,
                f"Incremental Eje B · {ts[:10]}",
                eje="B", uirevision=f"perfil-incr-B-{sensor_id}",
                filas_sin_corregir=segs_sc,
            ) if biaxial else _fig_vacia()

            # Avisos
            avisos_campana = [a for a in resumen["avisos"] if not a.startswith("[REFERENCIA]")]
            avisos_ref = [a for a in resumen["avisos"] if a.startswith("[REFERENCIA]")]
            elementos_aviso = []
            if avisos_ref:
                elementos_aviso.append(_alerta(
                    " | ".join(a.replace("[REFERENCIA] ", "") for a in avisos_ref),
                    "Avisos de la referencia", "orange", "lucide:alert-triangle",
                ))
            if avisos_campana:
                elementos_aviso.append(_alerta(
                    " | ".join(avisos_campana),
                    "Avisos de la campaña", "yellow", "lucide:info",
                ))

            return fig_desp_a, fig_desp_b, fig_incr_a, fig_incr_b, (
                html.Div(elementos_aviso) if elementos_aviso else None
            )

        except Exception:
            logger.exception("Error en pintar_perfil: sensor=%s ts=%s", sensor_id, ts)
            aviso = _alerta(
                "Error al calcular el perfil. Consulte el log del servidor.",
                "Error", "red", "lucide:x-circle",
            )
            return *figuras_vacias, aviso

    # ── t2. Mostrar/ocultar switch "Sin corregir" según contorno de la campaña ──

    @app.callback(
        Output("ipi-perfil-sin-corregir", "style"),
        Input("ipi-fecha-perfil", "data"),
        State("ipi-tubo", "data"),
        prevent_initial_call=True,
    )
    def mostrar_switch_sin_corregir(ts, tubo):
        if not ts or not tubo:
            return {"display": "none"}
        sensor_id = tubo.get("sensor_id")
        if not sensor_id:
            return {"display": "none"}
        ct = ipi_store.contorno_campana(sensor_id, ts)
        tiene = bool(ct.get("a") or ct.get("b"))
        if tiene:
            return {"alignSelf": "flex-end", "marginBottom": "4px"}
        return {"display": "none"}

    # ── u. Poblar MultiSelect de nodos al cambiar sensor ─────────────────────

    @app.callback(
        Output("ipi-evolucion-nodos", "data"),
        Output("ipi-evolucion-nodos", "value"),
        Input("ipi-tubo", "data"),
        prevent_initial_call=True,
    )
    def poblar_nodos_evolucion(tubo):
        if not tubo:
            return [], []
        segs = tubo.get("segmentos", [])
        info = tubo.get("info", {})
        sentido = info.get("sentido_calculo", "inicio-fin")
        n_segs = len(segs)
        anchor = 0 if sentido == "inicio-fin" else n_segs
        data = [
            {"value": str(k), "label": funciones_ipi.etiqueta_nodo(k, sentido, segs)}
            for k in range(n_segs + 1) if k != anchor
        ]
        val_default = [item["value"] for item in data[:5]]
        return data, val_default

    # ── u-bis. Botón "Todos": selecciona todos los nodos disponibles ──────────

    @app.callback(
        Output("ipi-evolucion-nodos", "value", allow_duplicate=True),
        Input("ipi-evolucion-todos", "n_clicks"),
        State("ipi-evolucion-nodos", "data"),
        prevent_initial_call=True,
    )
    def seleccionar_todos_nodos(n_clicks, data):
        if not data:
            return []
        return [item["value"] for item in data]

    # ── v. Poblar rango del DatePicker de evolución al cambiar sensor ─────────

    @app.callback(
        Output("ipi-evolucion-rango", "minDate"),
        Output("ipi-evolucion-rango", "maxDate"),
        Output("ipi-evolucion-rango", "value"),
        Input("ipi-tubo", "data"),
        prevent_initial_call=True,
    )
    def poblar_rango_evolucion(tubo):
        if not tubo:
            return None, None, [None, None]
        rango = tubo.get("rango_fechas") or ["", ""]
        if not rango[0]:
            return None, None, [None, None]
        min_date = rango[0][:10]
        max_date = rango[1][:10] if len(rango) > 1 and rango[1] else min_date
        return min_date, max_date, [min_date, max_date]

    # ── w. Ocultar eje B en la ventana temporal para sensores uniaxiales ──────

    @app.callback(
        Output("ipi-evolucion-col-b", "style"),
        Input("ipi-tubo", "data"),
        prevent_initial_call=True,
    )
    def ocultar_evolucion_b(tubo):
        if not tubo:
            return no_update
        return {} if tubo.get("biaxial", False) else {"display": "none"}

    # ── x. Calcular y pintar series temporales ───────────────────────────────

    @app.callback(
        Output("ipi-evolucion-graf-a", "figure"),
        Output("ipi-evolucion-graf-b", "figure"),
        Output("ipi-evolucion-aviso", "children"),
        Output("ipi-evolucion-info", "children"),
        Output("ipi-evolucion-server-ms", "data"),
        Output("ipi-evolucion-zoom-rango", "data"),
        Output("ipi-trabajo-intervalo", "disabled", allow_duplicate=True),
        Input("ipi-evolucion-calcular", "n_clicks"),
        State("ipi-tubo", "data"),
        State("ipi-evolucion-nodos", "value"),
        State("ipi-evolucion-rango", "value"),
        prevent_initial_call=True,
    )
    def calcular_evolucion(n_clicks, tubo, nodos_sel, rango_val):
        figs_vacias = (_fig_vacia(), _fig_vacia())

        if not tubo:
            return *figs_vacias, None, None, None, None, no_update

        sensor_id = tubo.get("sensor_id")
        if ipi_trabajos.en_curso(sensor_id):
            aviso = _alerta(
                "Un proceso de reconfiguración está en curso. Espere a que termine.",
                "Ocupado", "yellow", "lucide:clock",
            )
            return *figs_vacias, aviso, None, None, None, no_update

        biaxial = tubo.get("biaxial", False)

        if not tubo.get("ts_referencias"):
            aviso = _alerta(
                "No hay campaña de referencia fijada. Fije una referencia en la tabla de "
                "campañas y guarde los cambios.",
                "Sin referencia", "yellow", "lucide:alert-triangle",
            )
            return *figs_vacias, aviso, None, None, None, no_update

        if not nodos_sel:
            aviso = _alerta(
                "Seleccione al menos un segmento en el panel izquierdo.",
                "Sin segmentos", "yellow", "lucide:alert-triangle",
            )
            return *figs_vacias, aviso, None, None, None, no_update

        nodos_int = [int(n) for n in nodos_sel]

        desde = None
        hasta = None
        if rango_val and len(rango_val) >= 1 and rango_val[0]:
            desde = rango_val[0] + "T00:00:00"
            hasta = (rango_val[1] + "T23:59:59") if len(rango_val) > 1 and rango_val[1] else None

        # Si el calc no está vigente, no leer: lanzar la regeneración en segundo
        # plano y avisar (la regeneración síncrona congelaría la UI).
        if not ipi_calc.calc_vigente(sensor_id):
            if ipi_trabajos.lanzar(sensor_id, "regenerar", {}):
                aviso = _alerta(
                    "Regenerando el cálculo en segundo plano; pulse Calcular cuando termine.",
                    "Regenerando calc", "blue", "lucide:loader-circle",
                )
                return *figs_vacias, aviso, None, None, None, False
            aviso = _alerta(
                "Hay un proceso en curso; pulse Calcular cuando termine.",
                "Ocupado", "yellow", "lucide:clock",
            )
            return *figs_vacias, aviso, None, None, None, no_update

        try:
            t0 = time.perf_counter()
            resultado = ipi_store.leer_calc(sensor_id, nodos_int, desde, hasta)
            t_leer = (time.perf_counter() - t0) * 1000

            desp_a = resultado["desp_a"]
            desp_b = resultado["desp_b"]

            if desp_a.empty:
                aviso = _alerta(
                    "Sin datos en el rango seleccionado.",
                    "Sin datos", "yellow", "lucide:info",
                )
                return *figs_vacias, aviso, None, None, None, no_update

            segs_meta = tubo.get("segmentos", [])
            sentido_evol = tubo.get("info", {}).get("sentido_calculo", "inicio-fin")

            t1 = time.perf_counter()
            fig_a = _construir_figura_serie(
                desp_a, "A", f"Evolución Eje A · {sensor_id}",
                segmentos_meta=segs_meta, sentido=sentido_evol,
            )
            t_fig_a = (time.perf_counter() - t1) * 1000

            fig_b = _fig_vacia()
            t_fig_b = 0.0
            if biaxial and not desp_b.empty:
                t2 = time.perf_counter()
                fig_b = _construir_figura_serie(
                    desp_b, "B", f"Evolución Eje B · {sensor_id}",
                    segmentos_meta=segs_meta, sentido=sentido_evol,
                )
                t_fig_b = (time.perf_counter() - t2) * 1000

            n_ts = len(desp_a)
            n_nodos = len(desp_a.columns)
            t_total = t_leer + t_fig_a + t_fig_b

            # Reducción mín-máx aplicada: calcular pts/nodo en la vista
            reducido = n_ts > 2 * _N_TRAMOS_VISTA
            if reducido:
                pts_por_tramo = n_ts // _N_TRAMOS_VISTA
                n_t = n_ts // pts_por_tramo
                n_pts_vista = 2 * n_t
                indicador = (
                    f"Vista reducida: ~{n_pts_vista} pts/nodo de {n_ts} — "
                    "haz zoom para resolución completa"
                )
            else:
                n_pts_vista = n_ts
                indicador = f"Resolución completa ({n_ts} pts/nodo)"

            # Estimación KB con pts reducidos (bdata: 8 bytes × 4/3 base64 × 2 arrays/traza)
            _bpf = n_pts_vista * 8 * 4 / 3 * 2
            json_kb = round(n_nodos * _bpf / 1024)
            if biaxial and not desp_b.empty:
                json_kb += round(len(desp_b.columns) * _bpf / 1024)

            server_ms_data = {"server_ms": round(t_total), "kb": json_kb}

            logger.debug(
                "calcular_evolucion DESGLOSE: sensor=%s nodos=%d ts=%d reducido=%s pts_vista=%d "
                "leer=%.0fms fig_a=%.0fms fig_b=%.0fms total_cb=%.0fms kb=%d",
                sensor_id, n_nodos, n_ts, reducido, n_pts_vista,
                t_leer, t_fig_a, t_fig_b, t_total, json_kb,
            )
            logger.info(
                "calcular_evolucion: sensor=%s nodos=%d ts=%d pts_vista=%d "
                "leer=%.0fms fig=%.0fms total=%.0fms kb=%d",
                sensor_id, n_nodos, n_ts, n_pts_vista,
                t_leer, t_fig_a + t_fig_b, t_total, json_kb,
            )

            info_text = dmc.Text(
                f"{n_nodos} nodos · {n_ts} campañas · {indicador} · "
                f"leer {t_leer:.0f} ms · fig {t_fig_a + t_fig_b:.0f} ms · ~{json_kb} KB",
                size="xs",
                c="dimmed",
            )
            return fig_a, fig_b, None, info_text, server_ms_data, None, no_update

        except ValueError as exc:
            logger.warning("calcular_evolucion: ValueError sensor=%s: %s", sensor_id, exc)
            aviso = _alerta(str(exc), "Datos insuficientes", "yellow", "lucide:alert-triangle")
            return *figs_vacias, aviso, None, None, None, no_update
        except Exception:
            logger.exception("Error en calcular_evolucion: sensor=%s", sensor_id)
            aviso = _alerta(
                "Error al calcular la evolución. Consulte el log del servidor.",
                "Error", "red", "lucide:x-circle",
            )
            return *figs_vacias, aviso, None, None, None, no_update

    # ── Clientside A: captura t0 (performance.now) al pulsar Calcular ────────
    app.clientside_callback(
        "function(n) { return n ? window.performance.now() : null; }",
        Output("ipi-evolucion-t0", "data"),
        Input("ipi-evolucion-calcular", "n_clicks"),
        prevent_initial_call=True,
    )

    # ── Clientside B: mide llegada y dibujado via doble rAF ──────────────────
    app.clientside_callback(
        """
        function(figure, t0, server_data) {
            if (!figure || t0 == null || !server_data) return '';
            var t1 = window.performance.now();
            var arrival = Math.round(t1 - t0);
            var sms = server_data.server_ms;
            var kb  = server_data.kb;
            var elId = 'ipi-evolucion-cronometro';
            window.requestAnimationFrame(function() {
                window.requestAnimationFrame(function() {
                    var t2 = window.performance.now();
                    var draw  = Math.round(t2 - t1);
                    var total = Math.round(t2 - t0);
                    var el = document.getElementById(elId);
                    if (el) {
                        el.innerText = 'Servidor ' + sms + ' ms · Llegada ' + arrival +
                            ' ms · Dibujado ' + draw + ' ms · Total ' + total +
                            ' ms · JSON ' + kb + ' KB';
                    }
                });
            });
            return 'Servidor ' + sms + ' ms · Llegada ' + arrival +
                ' ms · Dibujado: ... · JSON ' + kb + ' KB';
        }
        """,
        Output("ipi-evolucion-cronometro", "children"),
        Input("ipi-evolucion-graf-a", "figure"),
        State("ipi-evolucion-t0", "data"),
        State("ipi-evolucion-server-ms", "data"),
        prevent_initial_call=True,
    )

    # ── y. Limpiar graficos al cambiar de sensor ──────────────────────────────
    @app.callback(
        Output("ipi-evolucion-graf-a", "figure", allow_duplicate=True),
        Output("ipi-evolucion-graf-b", "figure", allow_duplicate=True),
        Output("ipi-evolucion-info", "children", allow_duplicate=True),
        Output("ipi-evolucion-aviso", "children", allow_duplicate=True),
        Output("ipi-evolucion-server-ms", "data", allow_duplicate=True),
        Output("ipi-evolucion-cronometro", "children", allow_duplicate=True),
        Output("ipi-evolucion-zoom-rango", "data", allow_duplicate=True),
        Input("ipi-tubo", "data"),
        prevent_initial_call=True,
    )
    def limpiar_evolucion_sensor(tubo):
        sensor_id = (tubo or {}).get("sensor_id", "")
        label = sensor_id or "el sensor"
        return (
            _fig_vacia(),
            _fig_vacia(),
            dmc.Text(
                f"Pulsa Calcular para ver la evolución de {label}.",
                size="xs",
                c="dimmed",
            ),
            None,
            None,
            "",
            None,
        )

    # ── Clientside A-zoom: captura t0 al cambiar rango del eje x ─────────────
    app.clientside_callback(
        """
        function(relay) {
            if (!relay) return window.dash_clientside.no_update;
            if (relay['xaxis.range[0]'] != null || relay['xaxis.autorange']) {
                return window.performance.now();
            }
            return window.dash_clientside.no_update;
        }
        """,
        Output("ipi-evolucion-t0", "data", allow_duplicate=True),
        Input("ipi-evolucion-graf-a", "relayoutData"),
        prevent_initial_call=True,
    )

    # ── z. Zoom / pan: recarga datos del tramo visible ────────────────────────
    @app.callback(
        Output("ipi-evolucion-graf-a", "figure", allow_duplicate=True),
        Output("ipi-evolucion-graf-b", "figure", allow_duplicate=True),
        Output("ipi-evolucion-info", "children", allow_duplicate=True),
        Output("ipi-evolucion-server-ms", "data", allow_duplicate=True),
        Output("ipi-evolucion-zoom-rango", "data", allow_duplicate=True),
        Input("ipi-evolucion-graf-a", "relayoutData"),
        Input("ipi-evolucion-graf-b", "relayoutData"),
        State("ipi-tubo", "data"),
        State("ipi-evolucion-nodos", "value"),
        State("ipi-evolucion-rango", "value"),
        State("ipi-evolucion-zoom-rango", "data"),
        prevent_initial_call=True,
    )
    def zoom_evolucion(relay_a, relay_b, tubo, nodos_sel, rango_sel, zoom_rango_actual):
        from dash import ctx

        triggered_id = ctx.triggered_id
        relay = relay_a if triggered_id == "ipi-evolucion-graf-a" else relay_b

        if not relay or not tubo or not nodos_sel:
            return no_update, no_update, no_update, no_update, no_update

        sensor_id_z = tubo.get("sensor_id")
        if ipi_trabajos.en_curso(sensor_id_z):
            return no_update, no_update, no_update, no_update, no_update
        if not ipi_calc.calc_vigente(sensor_id_z):
            return no_update, no_update, no_update, no_update, no_update

        x0_raw = relay.get("xaxis.range[0]")
        x1_raw = relay.get("xaxis.range[1]")
        autorange = relay.get("xaxis.autorange")

        # Ignorar relayoutData sin cambio de eje x (ej. solo arrastre en y)
        if x0_raw is None and not autorange:
            return no_update, no_update, no_update, no_update, no_update

        sensor_id = tubo.get("sensor_id")
        biaxial = tubo.get("biaxial", False)
        nodos_int = [int(n) for n in nodos_sel]

        if autorange:
            # Doble clic: volver al rango completo de la selección del DatePicker
            desde = None
            hasta = None
            if rango_sel and len(rango_sel) >= 1 and rango_sel[0]:
                desde = rango_sel[0] + "T00:00:00"
                hasta = (rango_sel[1] + "T23:59:59") if len(rango_sel) > 1 and rango_sel[1] else None
            xaxis_range_layout = None
            nuevo_zoom_rango = None
        else:
            # Prevención de bucle: mismo rango ya renderizado → no hacer nada
            nuevo_x0 = str(x0_raw)
            nuevo_x1 = str(x1_raw)
            if (zoom_rango_actual
                    and zoom_rango_actual[0] == nuevo_x0
                    and zoom_rango_actual[1] == nuevo_x1):
                return no_update, no_update, no_update, no_update, no_update

            try:
                ts0 = pd.Timestamp(x0_raw)
                ts1 = pd.Timestamp(x1_raw)
            except Exception:
                return no_update, no_update, no_update, no_update, no_update

            desde = ts0.strftime("%Y-%m-%dT%H:%M:%S")
            hasta = ts1.strftime("%Y-%m-%dT%H:%M:%S")
            xaxis_range_layout = [x0_raw, x1_raw]
            nuevo_zoom_rango = [nuevo_x0, nuevo_x1]

        try:
            t0 = time.perf_counter()
            resultado = ipi_store.leer_calc(sensor_id, nodos_int, desde, hasta)
            t_leer = (time.perf_counter() - t0) * 1000

            desp_a = resultado["desp_a"]
            desp_b = resultado["desp_b"]

            if desp_a.empty:
                return no_update, no_update, no_update, no_update, no_update

            n_ts = len(desp_a)
            n_segments = len(desp_a.columns)
            reducido = n_ts > 2 * _N_TRAMOS_VISTA
            if reducido:
                pts_por_tramo = n_ts // _N_TRAMOS_VISTA
                n_pts_vista = 2 * (n_ts // pts_por_tramo)
                indicador = (
                    f"Vista reducida: ~{n_pts_vista} pts/seg de {n_ts} — "
                    "haz zoom para resolución completa"
                )
            else:
                n_pts_vista = n_ts
                indicador = f"Resolución completa ({n_ts} pts/seg)"

            _bpf = n_pts_vista * 8 * 4 / 3 * 2
            json_kb = round(n_segments * _bpf / 1024)

            segs_meta_z = tubo.get("segmentos", [])
            sentido_z = tubo.get("info", {}).get("sentido_calculo", "inicio-fin")

            t1 = time.perf_counter()
            if triggered_id == "ipi-evolucion-graf-a":
                fig_nueva = _construir_figura_serie(
                    desp_a, "A", f"Evolución Eje A · {sensor_id}",
                    xaxis_range=xaxis_range_layout,
                    segmentos_meta=segs_meta_z, sentido=sentido_z,
                )
                t_fig = (time.perf_counter() - t1) * 1000
                fig_out = (fig_nueva, no_update)
            else:
                if not biaxial or desp_b.empty:
                    return no_update, no_update, no_update, no_update, no_update
                fig_nueva = _construir_figura_serie(
                    desp_b, "B", f"Evolución Eje B · {sensor_id}",
                    xaxis_range=xaxis_range_layout,
                    segmentos_meta=segs_meta_z, sentido=sentido_z,
                )
                t_fig = (time.perf_counter() - t1) * 1000
                fig_out = (no_update, fig_nueva)

            t_total = t_leer + t_fig
            server_ms_data = {"server_ms": round(t_total), "kb": json_kb}

            info_text = dmc.Text(
                f"{n_segments} segmentos · {n_ts} campañas · {indicador} · "
                f"leer {t_leer:.0f} ms · fig {t_fig:.0f} ms · ~{json_kb} KB",
                size="xs",
                c="dimmed",
            )
            logger.info(
                "zoom_evolucion: sensor=%s segments=%d ts=%d reducido=%s "
                "leer=%.0fms fig=%.0fms kb=%d",
                sensor_id, n_segments, n_ts, reducido, t_leer, t_fig, json_kb,
            )
            return *fig_out, info_text, server_ms_data, nuevo_zoom_rango

        except Exception:
            logger.exception("zoom_evolucion: error sensor=%s", sensor_id)
            return no_update, no_update, no_update, no_update, no_update

    # ── z1. Abrir modal de alta + resetear stepper ───────────────────────────

    @app.callback(
        Output("ipi-alta-modal", "opened"),
        Output("ipi-alta-stepper", "active"),
        Output("ipi-alta-anterior", "style"),
        Output("ipi-alta-siguiente", "style"),
        Input("ipi-alta-abrir", "n_clicks"),
        prevent_initial_call=True,
    )
    def abrir_modal_alta(n_clicks):
        return True, 0, {"display": "none"}, {}

    # ── z2. Navegación del stepper ───────────────────────────────────────────

    @app.callback(
        Output("ipi-alta-stepper", "active", allow_duplicate=True),
        Output("ipi-alta-anterior", "style", allow_duplicate=True),
        Output("ipi-alta-siguiente", "style", allow_duplicate=True),
        Input("ipi-alta-siguiente", "n_clicks"),
        Input("ipi-alta-anterior", "n_clicks"),
        State("ipi-alta-stepper", "active"),
        prevent_initial_call=True,
    )
    def navegar_stepper(n_sig, n_ant, activo):
        from dash import ctx
        paso = activo or 0
        if ctx.triggered_id == "ipi-alta-siguiente":
            paso = min(paso + 1, 2)
        else:
            paso = max(paso - 1, 0)
        ant_style = {"display": "none"} if paso == 0 else {}
        sig_style = {"display": "none"} if paso == 2 else {}
        return paso, ant_style, sig_style

    # ── z3. Visibilidad del factor de calibración según fórmula ──────────────

    @app.callback(
        Output("ipi-alta-factor", "style"),
        Input("ipi-alta-formula", "value"),
        prevent_initial_call=True,
    )
    def mostrar_factor_alta(formula):
        if formula == "digits_lineal":
            return {"display": "block", "marginBottom": "0.5rem"}
        return {"display": "none"}

    # ── z4. Poblar campos de configuración desde ipi-tubo ────────────────────

    @app.callback(
        Output("ipi-config-nombre", "value"),
        Output("ipi-config-disposicion", "value"),
        Output("ipi-config-biaxial", "checked"),
        Output("ipi-config-longitud", "value"),
        Output("ipi-config-sentido", "value"),
        Output("ipi-config-signo-a", "value"),
        Output("ipi-config-signo-b", "value"),
        Output("ipi-config-formula", "value"),
        Output("ipi-config-factor", "value"),
        Output("ipi-config-factor", "style"),
        Output("ipi-config-arrastre", "value"),
        Output("ipi-config-politica", "value"),
        Output("ipi-config-contorno-activo", "checked"),
        Output("ipi-config-contorno-a0", "value"),
        Output("ipi-config-contorno-aN", "label"),
        Output("ipi-config-contorno-aN", "value"),
        Output("ipi-config-contorno-b0", "value"),
        Output("ipi-config-contorno-bN", "label"),
        Output("ipi-config-contorno-bN", "value"),
        Output("ipi-config-contorno-b0", "disabled"),
        Output("ipi-config-contorno-bN", "disabled"),
        Input("ipi-tubo", "data"),
        prevent_initial_call=True,
    )
    def poblar_config(tubo):
        if not tubo:
            return tuple([no_update] * 21)
        info = tubo.get("info", {})
        nombre = info.get("nom_sensor", "")
        disposicion = info.get("disposicion", None)
        biaxial = bool(info.get("biaxial"))
        longitud = info.get("longitud_m", None)
        sentido = info.get("sentido_calculo", None)
        _signo_base = info.get("signo", -1)
        sa = info.get("signo_a", _signo_base)
        sb = info.get("signo_b", _signo_base)
        _fmt = lambda v: f"+{v}" if v == 1 else str(v)
        formula = info.get("formula", None)
        factor = info.get("factor_calibracion", None)
        factor_style = (
            {"display": "block", "marginBottom": "0.5rem"}
            if formula == "digits_lineal"
            else {"display": "none"}
        )
        arrastre = info.get("arrastre_max_horas", 24.0)
        politica = info.get("politica_relleno") or "interpolar"
        n_nodos = tubo.get("nodos", 1)
        N = n_nodos if isinstance(n_nodos, int) else 1
        cd = info.get("contorno_defecto") or {}
        cd_activo = cd.get("activo", False)
        cd_a = cd.get("a", [])
        cd_b = cd.get("b", [])
        cd_a0  = cd_a[0][1] if len(cd_a) > 0 else None
        cd_aN  = cd_a[1][1] if len(cd_a) > 1 else None
        cd_b0  = cd_b[0][1] if len(cd_b) > 0 else None
        cd_bN  = cd_b[1][1] if len(cd_b) > 1 else None
        label_aN = f"Eje A · nodo {N} (mm)"
        label_bN = f"Eje B · nodo {N} (mm)"
        b_dis = not biaxial
        return (nombre, disposicion, biaxial, longitud, sentido, _fmt(sa), _fmt(sb),
                formula, factor, factor_style, arrastre, politica,
                cd_activo, cd_a0, label_aN, cd_aN, cd_b0, label_bN, cd_bN,
                b_dis, b_dis)

    # ── z5. Habilitar botón Guardar configuración ────────────────────────────

    @app.callback(
        Output("ipi-config-guardar", "disabled"),
        Input("ipi-config-nombre", "value"),
        Input("ipi-config-signo-a", "value"),
        Input("ipi-config-signo-b", "value"),
        Input("ipi-config-formula", "value"),
        Input("ipi-config-factor", "value"),
        Input("ipi-config-longitud", "value"),
        Input("ipi-config-sentido", "value"),
        Input("ipi-config-arrastre", "value"),
        Input("ipi-config-politica", "value"),
        Input("ipi-config-contorno-activo", "checked"),
        Input("ipi-config-contorno-a0", "value"),
        Input("ipi-config-contorno-aN", "value"),
        Input("ipi-config-contorno-b0", "value"),
        Input("ipi-config-contorno-bN", "value"),
        State("ipi-tubo", "data"),
        prevent_initial_call=True,
    )
    def habilitar_config_guardar(nombre, sa_str, sb_str, formula, factor, longitud,
                                 sentido, arrastre, politica,
                                 cd_activo, cd_a0, cd_aN_val, cd_b0, cd_bN_val,
                                 tubo):
        if not tubo:
            return True
        info = tubo.get("info", {})
        _signo_base = info.get("signo", -1)
        _fmt = lambda v: f"+{v}" if v == 1 else str(v)
        sa_actual = info.get("signo_a", _signo_base)
        sb_actual = info.get("signo_b", _signo_base)
        arrastre_actual = float(info.get("arrastre_max_horas") or 24.0)
        cd_actual = info.get("contorno_defecto") or {}
        cd_a_act = cd_actual.get("a", [])
        cd_b_act = cd_actual.get("b", [])
        cambio = any([
            nombre is not None and nombre.strip() != (info.get("nom_sensor") or "").strip(),
            sa_str is not None and sa_str != _fmt(sa_actual),
            sb_str is not None and sb_str != _fmt(sb_actual),
            formula is not None and formula != info.get("formula"),
            factor is not None and factor != info.get("factor_calibracion"),
            longitud is not None and longitud != info.get("longitud_m"),
            sentido is not None and sentido != info.get("sentido_calculo"),
            arrastre is not None and arrastre != arrastre_actual,
            politica is not None and politica != (info.get("politica_relleno") or "interpolar"),
            bool(cd_activo) != bool(cd_actual.get("activo", False)),
            cd_a0 != (cd_a_act[0][1] if len(cd_a_act) > 0 else None),
            cd_aN_val != (cd_a_act[1][1] if len(cd_a_act) > 1 else None),
            cd_b0 != (cd_b_act[0][1] if len(cd_b_act) > 0 else None),
            cd_bN_val != (cd_b_act[1][1] if len(cd_b_act) > 1 else None),
        ])
        return not cambio

    # ── z6. Guardar configuración: directo (solo nombre) o modal (regen) ──────

    @app.callback(
        Output("ipi-config-confirmar-modal", "opened"),
        Output("ipi-config-confirmar-resumen", "children"),
        Output("ipi-sensor-label", "children", allow_duplicate=True),
        Output("ipi-config-resultado", "children", allow_duplicate=True),
        Output("ipi-config-guardar", "disabled", allow_duplicate=True),
        Input("ipi-config-guardar", "n_clicks"),
        State("ipi-config-nombre", "value"),
        State("ipi-config-signo-a", "value"),
        State("ipi-config-signo-b", "value"),
        State("ipi-config-formula", "value"),
        State("ipi-config-factor", "value"),
        State("ipi-config-longitud", "value"),
        State("ipi-config-sentido", "value"),
        State("ipi-config-arrastre", "value"),
        State("ipi-config-politica", "value"),
        State("ipi-config-contorno-activo", "checked"),
        State("ipi-config-contorno-a0", "value"),
        State("ipi-config-contorno-aN", "value"),
        State("ipi-config-contorno-b0", "value"),
        State("ipi-config-contorno-bN", "value"),
        State("ipi-tubo", "data"),
        prevent_initial_call=True,
    )
    def guardar_config(n_clicks, nombre, sa_str, sb_str, formula, factor, longitud,
                       sentido, arrastre, politica,
                       cd_activo, cd_a0, cd_aN_val, cd_b0, cd_bN_val,
                       tubo):
        if not n_clicks or not tubo:
            return no_update, no_update, no_update, no_update, no_update
        if ipi_trabajos.en_curso():
            alerta = _alerta(
                "Hay un proceso en curso. Espere a que termine.",
                "Ocupado", "yellow", "lucide:clock",
            )
            return False, no_update, no_update, alerta, True
        sensor_id = tubo.get("sensor_id")
        if not sensor_id:
            return no_update, no_update, no_update, no_update, no_update
        info = tubo.get("info", {})
        _signo_base = info.get("signo", -1)
        _fmt = lambda v: f"+{v}" if v == 1 else str(v)
        sa_actual = info.get("signo_a", _signo_base)
        sb_actual = info.get("signo_b", _signo_base)
        arrastre_actual = float(info.get("arrastre_max_horas") or 24.0)

        # Contorno defecto: directo, sin modal ni ipi_trabajos
        n_nodos = tubo.get("nodos", 1)
        N = n_nodos if isinstance(n_nodos, int) else 1
        cd_nuevo = {
            "activo": bool(cd_activo),
            "a": [[0, cd_a0], [N, cd_aN_val]],
            "b": [[0, cd_b0], [N, cd_bN_val]],
        }
        cd_actual_info = info.get("contorno_defecto") or {}
        cd_cambio = cd_nuevo != cd_actual_info
        if cd_cambio:
            try:
                ipi_store.actualizar_info(sensor_id, {"contorno_defecto": cd_nuevo})
            except Exception:
                logger.exception("guardar_config: contorno_defecto sensor=%s", sensor_id)
                alerta = _alerta(
                    "Error al guardar las condiciones de contorno.",
                    "Error", "red", "lucide:x-circle",
                )
                return False, no_update, no_update, alerta, no_update

        cambios: dict = {}
        if nombre is not None and nombre.strip() != (info.get("nom_sensor") or "").strip():
            cambios["nom_sensor"] = nombre.strip()
        if sa_str is not None and sa_str != _fmt(sa_actual):
            cambios["signo_a"] = int(sa_str)
        if sb_str is not None and sb_str != _fmt(sb_actual):
            cambios["signo_b"] = int(sb_str)
        if formula is not None and formula != info.get("formula"):
            cambios["formula"] = formula
        if factor is not None and factor != info.get("factor_calibracion"):
            cambios["factor_calibracion"] = factor
        if longitud is not None and longitud != info.get("longitud_m"):
            cambios["longitud_m"] = longitud
        if sentido is not None and sentido != info.get("sentido_calculo"):
            cambios["sentido_calculo"] = sentido
        if arrastre is not None and arrastre != arrastre_actual:
            cambios["arrastre_max_horas"] = arrastre
        if politica is not None and politica != (info.get("politica_relleno") or "interpolar"):
            cambios["politica_relleno"] = politica

        if not cambios:
            if cd_cambio:
                alerta = _alerta(
                    "Condiciones de contorno por defecto guardadas.",
                    "Guardado", "green", "lucide:check-circle",
                )
                return False, no_update, no_update, alerta, True
            return False, no_update, no_update, no_update, True

        _regen_keys = {"signo_a", "signo_b", "formula", "factor_calibracion", "longitud_m"}
        solo_nombre = set(cambios.keys()) == {"nom_sensor"}
        if solo_nombre:
            try:
                ipi_store.actualizar_info(sensor_id, cambios)
                info_nueva = ipi_store.info_sensor(sensor_id)
                nodos = tubo.get("segmentos", [])
                chips = _chips_sensor(sensor_id, info_nueva, len(nodos), tubo.get("ts_referencias", []))
                msg = cambios["nom_sensor"]
                alerta = _alerta(
                    f"Nombre actualizado a '{msg}'.",
                    "Guardado", "green", "lucide:check-circle",
                )
                return False, no_update, chips, alerta, True
            except Exception:
                logger.exception("guardar_config: sensor=%s", sensor_id)
                alerta = _alerta("Error al guardar.", "Error", "red", "lucide:x-circle")
                return False, no_update, no_update, alerta, no_update

        need_renorm = bool(set(cambios.keys()) & _regen_keys)
        tipo = "renormalizar" if need_renorm else "regenerar"
        etiqueta_tipo = (
            "Renormalización + regeneración de calc"
            if tipo == "renormalizar"
            else "Regeneración de calc"
        )
        _nombres_campo = {
            "nom_sensor": "Nombre",
            "signo_a": "Signo eje A",
            "signo_b": "Signo eje B",
            "formula": "Fórmula",
            "factor_calibracion": "Factor de calibración",
            "longitud_m": "Longitud (m)",
            "sentido_calculo": "Sentido de cálculo",
            "arrastre_max_horas": "Arrastre máx. (h)",
            "politica_relleno": "Relleno de huecos",
        }
        filas = [dmc.Text(f"Acción: {etiqueta_tipo}", size="sm", fw=600, mb="xs")]
        for k, v in cambios.items():
            filas.append(dmc.Text(f"  · {_nombres_campo.get(k, k)}: {v}", size="sm"))
        filas.append(dmc.Text(
            "Esta operación puede tardar varios segundos y no puede interrumpirse.",
            size="xs", c="dimmed", mt="sm",
        ))
        return True, filas, no_update, no_update, no_update

    # ── z7. Deshabilitar signo-b en alta cuando el sensor es uniaxial ─────────

    @app.callback(
        Output("ipi-alta-signo-b", "disabled"),
        Input("ipi-alta-biaxial", "checked"),
        prevent_initial_call=True,
    )
    def sincronizar_signo_b_biaxial(biaxial):
        return not bool(biaxial)

    # ── z7b. Deshabilitar signo-b en config según biaxial del sensor ──────────

    @app.callback(
        Output("ipi-config-signo-b", "disabled"),
        Input("ipi-tubo", "data"),
        prevent_initial_call=True,
    )
    def sincronizar_signo_b_config(tubo):
        if not tubo:
            return True
        return not bool(tubo.get("biaxial", False))

    # ── z8. Confirmar cambio de configuración → lanzar trabajo de fondo ───────

    @app.callback(
        Output("ipi-config-confirmar-modal", "opened", allow_duplicate=True),
        Output("ipi-config-resultado", "children", allow_duplicate=True),
        Output("ipi-config-guardar", "disabled", allow_duplicate=True),
        Output("ipi-trabajo-banner", "children"),
        Output("ipi-trabajo-intervalo", "disabled"),
        Input("ipi-config-confirmar-si", "n_clicks"),
        State("ipi-config-nombre", "value"),
        State("ipi-config-signo-a", "value"),
        State("ipi-config-signo-b", "value"),
        State("ipi-config-formula", "value"),
        State("ipi-config-factor", "value"),
        State("ipi-config-longitud", "value"),
        State("ipi-config-sentido", "value"),
        State("ipi-config-arrastre", "value"),
        State("ipi-config-politica", "value"),
        State("ipi-tubo", "data"),
        prevent_initial_call=True,
    )
    def confirmar_config(n_clicks, nombre, sa_str, sb_str, formula, factor, longitud,
                         sentido, arrastre, politica, tubo):
        if not n_clicks or not tubo:
            return no_update, no_update, no_update, no_update, no_update
        sensor_id = tubo.get("sensor_id")
        if not sensor_id:
            return no_update, no_update, no_update, no_update, no_update
        info = tubo.get("info", {})
        _signo_base = info.get("signo", -1)
        _fmt = lambda v: f"+{v}" if v == 1 else str(v)
        sa_actual = info.get("signo_a", _signo_base)
        sb_actual = info.get("signo_b", _signo_base)
        arrastre_actual = float(info.get("arrastre_max_horas") or 24.0)
        cambios: dict = {}
        if nombre is not None and nombre.strip() != (info.get("nom_sensor") or "").strip():
            cambios["nom_sensor"] = nombre.strip()
        if sa_str is not None and sa_str != _fmt(sa_actual):
            cambios["signo_a"] = int(sa_str)
        if sb_str is not None and sb_str != _fmt(sb_actual):
            cambios["signo_b"] = int(sb_str)
        if formula is not None and formula != info.get("formula"):
            cambios["formula"] = formula
        if factor is not None and factor != info.get("factor_calibracion"):
            cambios["factor_calibracion"] = factor
        if longitud is not None and longitud != info.get("longitud_m"):
            cambios["longitud_m"] = longitud
        if sentido is not None and sentido != info.get("sentido_calculo"):
            cambios["sentido_calculo"] = sentido
        if arrastre is not None and arrastre != arrastre_actual:
            cambios["arrastre_max_horas"] = arrastre
        if politica is not None and politica != (info.get("politica_relleno") or "interpolar"):
            cambios["politica_relleno"] = politica
        if not cambios:
            return False, no_update, True, no_update, no_update

        _regen_keys = {"signo_a", "signo_b", "formula", "factor_calibracion", "longitud_m"}
        need_renorm = bool(set(cambios.keys()) & _regen_keys)
        tipo = "renormalizar" if need_renorm else "regenerar"

        ok = ipi_trabajos.lanzar(sensor_id, tipo, cambios)
        if not ok:
            alerta = _alerta(
                "Ya hay un proceso en curso. Espere a que termine.",
                "Ocupado", "yellow", "lucide:clock",
            )
            return False, alerta, no_update, no_update, no_update

        etiqueta = "Renormalizando" if tipo == "renormalizar" else "Regenerando calc"
        banner = dmc.Alert(
            f"{etiqueta}… Sensor: {sensor_id}. No cierre la página.",
            title="Proceso en curso",
            color="blue",
            icon=DashIconify(icon="lucide:loader-circle", width=16),
        )
        return False, no_update, True, banner, False

    # ── z9. Cancelar modal de confirmación ────────────────────────────────────

    @app.callback(
        Output("ipi-config-confirmar-modal", "opened", allow_duplicate=True),
        Input("ipi-config-confirmar-no", "n_clicks"),
        prevent_initial_call=True,
    )
    def cancelar_config(n_clicks):
        if not n_clicks:
            return no_update
        return False

    # ── z10. Intervalo de sondeo del trabajo de fondo ─────────────────────────

    @app.callback(
        Output("ipi-trabajo-banner", "children", allow_duplicate=True),
        Output("ipi-trabajo-intervalo", "disabled", allow_duplicate=True),
        Output("ipi-config-resultado", "children", allow_duplicate=True),
        Output("ipi-tubo", "data", allow_duplicate=True),
        Output("ipi-campanas-grid", "rowData", allow_duplicate=True),
        Output("ipi-campanas-pendientes", "data", allow_duplicate=True),
        Output("ipi-campanas-grid", "selectedRows", allow_duplicate=True),
        Input("ipi-trabajo-intervalo", "n_intervals"),
        State("ipi-tubo", "data"),
        State("ipi-campanas-rango", "value"),
        prevent_initial_call=True,
    )
    def poll_trabajo(n, tubo, rango_val):
        estado_t = ipi_trabajos.estado()
        if estado_t is None:
            return no_update, True, no_update, no_update, no_update, no_update, no_update
        fase = estado_t.get("fase")
        if fase == "en curso":
            tipo = estado_t.get("tipo", "")
            if tipo == "renormalizar":
                etiqueta = "Renormalizando"
            elif tipo == "borrar":
                etiqueta = "Eliminando campañas"
            elif tipo == "calc_importacion":
                etiqueta = "Cálculo tras importación"
            else:
                etiqueta = "Regenerando calc"
            banner = dmc.Alert(
                f"{etiqueta}… Sensor: {estado_t.get('sensor', '')}. No cierre la página.",
                title="Proceso en curso",
                color="blue",
                icon=DashIconify(icon="lucide:loader-circle", width=16),
            )
            return banner, False, no_update, no_update, no_update, no_update, no_update
        # Trabajo completado (ok o error)
        dur = estado_t.get("duracion_s", "?")
        tipo = estado_t.get("tipo", "")
        tubo_nuevo = no_update
        filas_nuevas = no_update
        pendientes_nuevos = no_update
        selected_nuevas = no_update
        if fase == "ok":
            if tipo == "renormalizar":
                etiqueta = "Renormalización"
            elif tipo == "borrar":
                etiqueta = "Eliminación de campañas"
            elif tipo == "calc_importacion":
                etiqueta = "Cálculo tras importación"
            else:
                etiqueta = "Regeneración de calc"
            msg_extra = estado_t.get("mensaje")
            texto = f"{etiqueta} completada en {dur} s."
            if msg_extra:
                texto += f" {msg_extra}"
            alerta = _alerta(texto, "Listo", "green", "lucide:check-circle")
            if tubo and tubo.get("sensor_id") == estado_t.get("sensor"):
                sid = tubo["sensor_id"]
                info_nueva = ipi_store.info_sensor(sid)
                nodos = ipi_store.segmentos_sensor(sid)
                rango = ipi_store.rango_fechas(sid)
                tubo_nuevo = {
                    "sensor_id": sid,
                    "info": info_nueva,
                    "segmentos": nodos,
                    "rango_fechas": list(rango),
                    "biaxial": bool(info_nueva.get("biaxial")),
                    "ts_referencias": ipi_store.referencias(sid),
                }
                filas_nuevas = _filas_campanas(sid, rango_val)
                pendientes_nuevos = dict(_PENDIENTES_VACIOS)
                selected_nuevas = []
        else:
            msg = estado_t.get("mensaje", "Error desconocido")
            if tipo == "renormalizar":
                etiqueta = "Renormalización"
            elif tipo == "borrar":
                etiqueta = "Eliminación de campañas"
            elif tipo == "calc_importacion":
                etiqueta = "Cálculo tras importación"
            else:
                etiqueta = "Regeneración de calc"
            alerta = _alerta(
                f"{etiqueta} falló: {msg}", "Error", "red", "lucide:x-circle",
            )
        return None, True, alerta, tubo_nuevo, filas_nuevas, pendientes_nuevos, selected_nuevas

    # ── me1. Abrir modal de eliminación de campañas ───────────────────────────

    @app.callback(
        Output("ipi-campanas-eliminar-modal", "opened"),
        Output("ipi-campanas-eliminar-resumen", "children"),
        Input("ipi-campanas-eliminar", "n_clicks"),
        State("ipi-campanas-grid", "selectedRows"),
        State("ipi-tubo", "data"),
        State("ipi-campanas-pendientes", "data"),
        prevent_initial_call=True,
    )
    def abrir_modal_eliminar(n_clicks, selected_rows, tubo, pendientes):
        if not n_clicks:
            return no_update, no_update
        if ipi_trabajos.en_curso():
            return no_update, no_update
        if not selected_rows or not tubo:
            return no_update, no_update

        # No permitir eliminar si hay cambios pendientes sin guardar
        pendientes = pendientes or {}
        hay_activa = any(pendientes.get("activa", {}).values())
        hay_ref = bool(pendientes.get("referencia"))
        hay_contorno = any(v is not None for v in pendientes.get("contorno", {}).values())
        if hay_activa or hay_ref or hay_contorno:
            return no_update, dmc.Alert(
                "Guarde o descarte los cambios pendientes antes de eliminar campañas.",
                color="orange", variant="light",
            )

        # No permitir eliminar campañas que son referencia activa (F-2 A)
        ts_refs = set(tubo.get("ts_referencias") or [])
        ts_con_ref = sorted(r.get("ts") for r in selected_rows if r.get("ts") in ts_refs)
        if ts_con_ref:
            return no_update, dmc.Alert(
                f"Las campañas {', '.join(ts_con_ref)} son referencia activa. "
                "Desmárquelas como referencia antes de eliminarlas.",
                color="orange", variant="light",
            )

        ts_list = [r.get("ts") for r in selected_rows if r.get("ts")]
        n = len(ts_list)
        resumen = dmc.Stack([
            dmc.Text(
                f"Se eliminarán {n} campaña{'s' if n != 1 else ''}:",
                size="sm", fw=600,
            ),
            dmc.Text(
                ", ".join(sorted(ts_list)),
                size="xs",
                style={"color": "var(--id-text-secondary)", "wordBreak": "break-all"},
            ),
        ], gap="xs")
        return True, resumen

    # ── me2. Confirmar eliminación de campañas ────────────────────────────────

    @app.callback(
        Output("ipi-campanas-eliminar-modal", "opened", allow_duplicate=True),
        Output("ipi-campanas-log", "children", allow_duplicate=True),
        Output("ipi-trabajo-intervalo", "disabled", allow_duplicate=True),
        Input("ipi-campanas-eliminar-confirmar", "n_clicks"),
        State("ipi-campanas-grid", "selectedRows"),
        State("ipi-tubo", "data"),
        State("ipi-campanas-pendientes", "data"),
        prevent_initial_call=True,
    )
    def confirmar_eliminar(n_clicks, selected_rows, tubo, pendientes):
        if not n_clicks:
            return no_update, no_update, no_update
        if ipi_trabajos.en_curso():
            aviso = _alerta(
                "Hay un proceso en curso. Espere a que termine antes de eliminar.",
                "Proceso activo", "orange", "lucide:loader-circle",
            )
            return False, aviso, no_update
        if not selected_rows or not tubo:
            return False, no_update, no_update

        # Re-validar pendientes
        pendientes = pendientes or {}
        hay_activa = any(pendientes.get("activa", {}).values())
        hay_ref = bool(pendientes.get("referencia"))
        hay_contorno = any(v is not None for v in pendientes.get("contorno", {}).values())
        if hay_activa or hay_ref or hay_contorno:
            aviso = _alerta(
                "Guarde o descarte los cambios pendientes antes de eliminar campañas.",
                "Cambios pendientes", "orange", "lucide:alert-circle",
            )
            return False, aviso, no_update

        sensor_id = tubo.get("sensor_id")
        ts_list = [r.get("ts") for r in selected_rows if r.get("ts")]
        if not ts_list or not sensor_id:
            return False, no_update, no_update

        ok = ipi_trabajos.lanzar(sensor_id, "borrar", {"ts": ts_list})
        if not ok:
            aviso = _alerta(
                "No se pudo lanzar el proceso: ya hay uno en curso.",
                "Proceso activo", "orange", "lucide:loader-circle",
            )
            return False, aviso, no_update

        return False, no_update, False

    # ── me3. Cancelar eliminación de campañas ─────────────────────────────────

    @app.callback(
        Output("ipi-campanas-eliminar-modal", "opened", allow_duplicate=True),
        Input("ipi-campanas-eliminar-cancelar", "n_clicks"),
        prevent_initial_call=True,
    )
    def cancelar_eliminar(n_clicks):
        if not n_clicks:
            return no_update
        return False

    # ── ca1. Abrir modal de conexiones ────────────────────────────────────────

    @app.callback(
        Output("ipi-conex-modal", "opened"),
        Input("ipi-conex-abrir", "n_clicks"),
        prevent_initial_call=True,
    )
    def abrir_conex_modal(n_clicks):
        if not n_clicks:
            return no_update
        return True

    # ── ca2. Cargar campos al abrir el modal o al cambiar la selección ─────────

    @app.callback(
        Output("ipi-conex-select", "data",     allow_duplicate=True),
        Output("ipi-conex-select", "value",    allow_duplicate=True),
        Output("ipi-conex-nombre", "value",    allow_duplicate=True),
        Output("ipi-conex-type",   "value",    allow_duplicate=True),
        Output("ipi-conex-host",   "value",    allow_duplicate=True),
        Output("ipi-conex-port",   "value",    allow_duplicate=True),
        Output("ipi-conex-user",   "value",    allow_duplicate=True),
        Output("ipi-conex-database", "value",  allow_duplicate=True),
        Output("ipi-conex-msg",    "children", allow_duplicate=True),
        Output("ipi-conex-eliminar", "disabled", allow_duplicate=True),
        Input("ipi-conex-modal",  "opened"),
        Input("ipi-conex-select", "value"),
        prevent_initial_call=True,
    )
    def cargar_conex_campos(opened, seleccion):
        from dash import ctx

        def _opciones(lista):
            return [{"value": "__nueva__", "label": "— Nueva conexión —"}] + [
                {"value": c["nombre"], "label": c["nombre"]} for c in lista
            ]

        lista = ipi_conexiones.listar_conexiones()
        opciones = _opciones(lista)

        if ctx.triggered_id == "ipi-conex-modal":
            if not opened:
                return (no_update,) * 10
            # Modal recién abierto: refrescar lista y resetear al estado vacío
            return opciones, "__nueva__", "", "mysql", "", 3306, "", "", None, True

        # Select cambió
        if not seleccion or seleccion == "__nueva__":
            return opciones, no_update, "", "mysql", "", 3306, "", "", None, True

        conx_map = {c["nombre"]: c for c in lista}
        d = conx_map.get(seleccion)
        if not d:
            return opciones, no_update, "", "mysql", "", 3306, "", "", None, True

        return (
            opciones, no_update,
            d.get("nombre", ""),
            d.get("type",   "mysql"),
            d.get("host",   ""),
            d.get("port",   3306),
            d.get("user",   ""),
            d.get("database", ""),
            None,
            False,  # conexión existente: habilitar Eliminar
        )

    # ── ca3. Probar conexión ──────────────────────────────────────────────────

    @app.callback(
        Output("ipi-conex-msg", "children", allow_duplicate=True),
        Input("ipi-conex-probar", "n_clicks"),
        State("ipi-conex-select",   "value"),
        State("ipi-conex-type",     "value"),
        State("ipi-conex-host",     "value"),
        State("ipi-conex-port",     "value"),
        State("ipi-conex-user",     "value"),
        State("ipi-conex-password", "value"),
        State("ipi-conex-database", "value"),
        prevent_initial_call=True,
    )
    def probar_conex(n_clicks, seleccion, type_, host, port, user, pwd, database):
        if not n_clicks:
            return no_update
        datos = {
            "type":     type_    or "",
            "host":     host     or "",
            "port":     port,
            "user":     user     or "",
            "password": pwd      or "",
            "database": database or "",
        }
        # Si la password llega vacía y hay una conexión guardada, usarla en servidor
        if not datos["password"] and seleccion and seleccion != "__nueva__":
            todas = ipi_conexiones.cargar_conexiones()
            datos["password"] = todas.get(seleccion, {}).get("password", "")
        ok, msg = ipi_conexiones.probar_conexion(datos)
        color = "green" if ok else "red"
        icon  = "lucide:check-circle" if ok else "lucide:x-circle"
        return _alerta(msg, "Prueba de conexión", color, icon)

    # ── ca4. Guardar conexión ─────────────────────────────────────────────────

    @app.callback(
        Output("ipi-conex-msg",    "children", allow_duplicate=True),
        Output("ipi-conex-select", "data",     allow_duplicate=True),
        Output("ipi-conex-select", "value",    allow_duplicate=True),
        Input("ipi-conex-guardar", "n_clicks"),
        State("ipi-conex-select",   "value"),
        State("ipi-conex-nombre",   "value"),
        State("ipi-conex-type",     "value"),
        State("ipi-conex-host",     "value"),
        State("ipi-conex-port",     "value"),
        State("ipi-conex-user",     "value"),
        State("ipi-conex-password", "value"),
        State("ipi-conex-database", "value"),
        prevent_initial_call=True,
    )
    def guardar_conex(n_clicks, seleccion, nombre, type_, host, port, user, pwd, database):
        if not n_clicks:
            return no_update, no_update, no_update
        nombre_ant = seleccion if seleccion and seleccion != "__nueva__" else None
        datos = {
            "type":     type_    or "",
            "host":     host     or "",
            "port":     port,
            "user":     user     or "",
            "password": pwd      or "",
            "database": database or "",
        }
        try:
            ipi_conexiones.guardar_conexion(nombre or "", datos, nombre_anterior=nombre_ant)
        except ValueError as e:
            return _alerta(str(e), "Error de validación", "red", "lucide:x-circle"), no_update, no_update
        except Exception:
            logger.exception("guardar_conex: error inesperado")
            return _alerta("Error al guardar la conexión.", "Error", "red", "lucide:x-circle"), no_update, no_update

        lista = ipi_conexiones.listar_conexiones()
        opciones = [{"value": "__nueva__", "label": "— Nueva conexión —"}] + [
            {"value": c["nombre"], "label": c["nombre"]} for c in lista
        ]
        nombre_guardado = (nombre or "").strip()
        return (
            _alerta(f"Conexión '{nombre_guardado}' guardada.", "Guardado", "green", "lucide:check-circle"),
            opciones,
            nombre_guardado,
        )

    # ── ca5. Eliminar conexión ────────────────────────────────────────────────

    @app.callback(
        Output("ipi-conex-msg",      "children", allow_duplicate=True),
        Output("ipi-conex-select",   "data",     allow_duplicate=True),
        Output("ipi-conex-select",   "value",    allow_duplicate=True),
        Output("ipi-conex-eliminar", "disabled", allow_duplicate=True),
        Input("ipi-conex-eliminar", "n_clicks"),
        State("ipi-conex-select", "value"),
        prevent_initial_call=True,
    )
    def eliminar_conex(n_clicks, seleccion):
        if not n_clicks or not seleccion or seleccion == "__nueva__":
            return no_update, no_update, no_update, no_update
        try:
            ipi_conexiones.eliminar_conexion(seleccion)
        except ValueError as e:
            return _alerta(str(e), "Uso en curso", "red", "lucide:x-circle"), \
                   no_update, no_update, no_update
        lista = ipi_conexiones.listar_conexiones()
        opciones = [{"value": "__nueva__", "label": "— Nueva conexión —"}] + [
            {"value": c["nombre"], "label": c["nombre"]} for c in lista
        ]
        return (
            _alerta(f"Conexión '{seleccion}' eliminada.", "Eliminado", "orange", "lucide:trash-2"),
            opciones,
            "__nueva__",
            True,
        )
