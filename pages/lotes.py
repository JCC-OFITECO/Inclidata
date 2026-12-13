"""
Callbacks de la página Lotes (impresión por lotes). El layout está en pages/lotes_layout.py.

Los callbacks son ligeros: la lista de informes y la generación viven en utils/lotes.py.
La generación corre en un hilo; la página la sigue con un dcc.Interval.
"""
import logging

import dash
import dash_mantine_components as dmc
from dash import ALL, Input, Output, State, dcc, html

from pages.lotes_layout import (
    TEXTO_GUARDAR, TEXTO_PROGRAMAR, filas_historial, filas_tabla, filas_tareas, texto_ocupacion,
)
from utils import lotes, lotes_limpieza, lotes_programador

logger = logging.getLogger(__name__)


def _aviso(texto: str, color: str, titulo: str | None = None):
    return dmc.Alert(texto, title=titulo, color=color, radius="md")


def _vista_progreso(estado: dict | None):
    """Barra de avance mientras se genera y resumen al terminar."""
    if not estado:
        return []
    total, hechos = estado["total"], estado["hechos"]
    if estado["fase"] == "en curso":
        return [
            dmc.Text(f"Generando {min(hechos + 1, total)} de {total}: {estado.get('actual') or ''}", size="sm", mb=4),
            dmc.Progress(value=100 * hechos / total if total else 0, animated=True),
        ]
    fallos = [r for r in estado["resultados"] if not r["ok"]]
    correctos = [r for r in estado["resultados"] if r["ok"]]
    hijos = []
    if correctos:
        hijos.append(_aviso(
            html.Ul([html.Li(r["detalle"]) for r in correctos], style={"margin": 0, "paddingLeft": "1.2rem"}),
            "green", f"{len(correctos)} de {total} informes generados"))
    if fallos:
        hijos.append(html.Div(_aviso(
            html.Ul([html.Li(f"{r['informe']}: {r['detalle']}") for r in fallos],
                    style={"margin": 0, "paddingLeft": "1.2rem"}),
            "red", f"{len(fallos)} con error"), style={"marginTop": "0.5rem"}))
    if estado.get("correo"):
        enviado = estado["correo"].startswith("Correo enviado")
        hijos.append(html.Div(_aviso(estado["correo"], "green" if enviado else "orange"),
                              style={"marginTop": "0.5rem"}))
    return hijos


def register_callbacks(app):
    """Registra los callbacks de la página Lotes."""

    @app.callback(
        Output("lotes-imagenes", "children"),
        Input("lotes-plantilla", "value"),
    )
    def lotes_pintar_selectores_imagenes(nombre_plantilla):
        """Un selector por cada hueco de imagen dinámica (logo) de la plantilla elegida."""
        if not nombre_plantilla:
            return []
        from utils.generar_informe import InformeError, cargar_plantilla
        from utils.imagenes_informe import huecos_dinamicos, listar_imagenes
        try:
            huecos = huecos_dinamicos(cargar_plantilla(nombre_plantilla))
        except InformeError as exc:
            return _aviso(str(exc), "red")
        except Exception as exc:
            logger.exception("No se pudo leer la plantilla %s", nombre_plantilla)
            return _aviso(f"No se pudo leer la plantilla: {exc}", "red")
        if not huecos:
            return []
        disponibles = listar_imagenes()
        return dmc.Grid([
            dmc.GridCol(dmc.Select(
                id={"type": "lotes-imagen", "elemento": hueco["id"]},
                label=f"Imagen: {hueco['nombre']} ({hueco['ubicacion']})",
                data=disponibles, clearable=True, searchable=True,
                placeholder="Sin imagen" if disponibles else "No hay imágenes en images/",
            ), span=3)
            for hueco in huecos
        ], gutter="md")

    @app.callback(
        [Output("lotes-tabla", "rowData", allow_duplicate=True),
         Output("lotes-aviso-alta", "children")],
        Input("lotes-anadir", "n_clicks"),
        [State("lotes-sensor", "value"),
         State("lotes-plantilla", "value"),
         State("lotes-ultimas", "value"),
         State("lotes-carpeta", "value"),
         State({"type": "lotes-imagen", "elemento": ALL}, "value"),
         State({"type": "lotes-imagen", "elemento": ALL}, "id")],
        prevent_initial_call=True,
    )
    def lotes_anadir_informe(n_clicks, sensor, plantilla, ultimas, carpeta, imagenes_valores, imagenes_ids):
        """Valida y guarda un informe nuevo en la lista."""
        if not n_clicks:
            return dash.no_update, dash.no_update
        from utils.imagenes_informe import contexto_imagenes
        try:
            informe = lotes.nuevo_informe(
                sensor or "", plantilla or "", ultimas_camp=ultimas,
                imagenes=contexto_imagenes(imagenes_ids, imagenes_valores), carpeta_salida=carpeta)
        except lotes.LoteError as exc:
            return dash.no_update, _aviso(str(exc), "orange")
        informes = lotes.anadir_informe(informe)
        return filas_tabla(informes), _aviso(f"Añadido: {informe['sensor']} con {informe['plantilla']}.", "green")

    @app.callback(
        [Output("lotes-tabla", "rowData", allow_duplicate=True),
         Output("lotes-tabla", "selectedRows", allow_duplicate=True),
         Output("lotes-progreso", "children", allow_duplicate=True)],
        Input("lotes-eliminar", "n_clicks"),
        State("lotes-tabla", "selectedRows"),
        prevent_initial_call=True,
    )
    def lotes_eliminar_informes(n_clicks, seleccion):
        """Quita de la lista los informes marcados."""
        if not n_clicks:
            return dash.no_update, dash.no_update, dash.no_update
        if not seleccion:
            return dash.no_update, dash.no_update, _aviso("Marca antes los informes que quieres eliminar.", "orange")
        if lotes.en_curso():
            return dash.no_update, dash.no_update, _aviso("Espera a que termine el lote en curso.", "orange")
        informes = lotes.eliminar_informes([fila["id"] for fila in seleccion])
        return filas_tabla(informes), [], []

    @app.callback(
        [Output("lotes-intervalo", "disabled", allow_duplicate=True),
         Output("lotes-progreso", "children", allow_duplicate=True)],
        Input("lotes-generar", "n_clicks"),
        [State("lotes-tabla", "selectedRows"),
         State("lotes-entrega", "value"),
         State("lotes-destinatarios", "value"),
         State("lotes-unir", "value"),
         State("lotes-nombre-unido", "value")],
        prevent_initial_call=True,
    )
    def lotes_generar(n_clicks, seleccion, entrega, destinatarios, unir, nombre_unido):
        """Lanza en segundo plano la generación de los informes marcados."""
        if not n_clicks:
            return dash.no_update, dash.no_update
        if not seleccion:
            return dash.no_update, _aviso("Marca antes los informes que quieres generar.", "orange")
        entrega = entrega or "carpeta"
        direcciones = []
        if entrega == "correo":
            from utils import mailer
            try:
                direcciones = lotes.validar_destinatarios(destinatarios)
            except lotes.LoteError as exc:
                return dash.no_update, _aviso(str(exc), "orange")
            if not direcciones:
                return dash.no_update, _aviso("Escribe al menos un destinatario para enviar por correo.", "orange")
            if not mailer.smtp_configurado():
                return dash.no_update, _aviso(
                    "El correo no está configurado en este equipo (archivo .env). Elige otra forma de entrega.",
                    "orange")
        if not lotes.lanzar([fila["id"] for fila in seleccion], entrega=entrega, destinatarios=direcciones,
                            unir=unir == "unido", nombre_archivo=nombre_unido):
            return False, _aviso("Ya hay un lote generándose. Espera a que termine.", "orange")
        return False, _vista_progreso(lotes.estado())

    @app.callback(
        [Output("lotes-progreso", "children", allow_duplicate=True),
         Output("lotes-intervalo", "disabled", allow_duplicate=True),
         Output("lotes-tabla", "rowData", allow_duplicate=True),
         Output("lotes-historial", "rowData", allow_duplicate=True),
         Output("lotes-descarga", "data"),
         Output("lotes-descargado", "data")],
        Input("lotes-intervalo", "n_intervals"),
        State("lotes-descargado", "data"),
        prevent_initial_call=True,
    )
    def lotes_seguir_progreso(_n, ya_descargado):
        """Refresca el avance; al terminar detiene el sondeo, actualiza las tablas y entrega la descarga."""
        nada = dash.no_update
        estado = lotes.estado()
        if not estado:
            return nada, True, nada, nada, nada, nada
        if estado["fase"] == "en curso":
            return _vista_progreso(estado), False, nada, nada, nada, nada
        descarga, marca = nada, nada
        if estado.get("descarga") and ya_descargado != estado["id"]:
            descarga, marca = dcc.send_file(estado["descarga"]), estado["id"]
        return (_vista_progreso(estado), True, filas_tabla(lotes.cargar_informes()),
                filas_historial(lotes.cargar_historial()), descarga, marca)

    @app.callback(
        [Output("lotes-tareas", "rowData", allow_duplicate=True),
         Output("lotes-tarea-aviso", "children", allow_duplicate=True),
         Output("lotes-tarea-editando", "data", allow_duplicate=True),
         Output("lotes-tarea-anadir", "children", allow_duplicate=True),
         Output("lotes-tarea-cancelar", "style", allow_duplicate=True)],
        Input("lotes-tarea-anadir", "n_clicks"),
        [State("lotes-tarea-nombre", "value"),
         State("lotes-tarea-dias", "value"),
         State("lotes-tarea-horas", "value"),
         State("lotes-tarea-destinatarios", "value"),
         State("lotes-tarea-unir", "checked"),
         State("lotes-tarea-nombre-unido", "value"),
         State("lotes-tabla", "selectedRows"),
         State("lotes-tarea-editando", "data")],
        prevent_initial_call=True,
    )
    def lotes_programar_tarea(n_clicks, nombre, dias, hora, destinatarios, unir, nombre_unido,
                              seleccion, editando):
        """Crea una tarea semanal con los informes marcados, o guarda los cambios de la que se edita."""
        nada = dash.no_update
        if not n_clicks:
            return nada, nada, nada, nada, nada
        marcados = [fila["id"] for fila in seleccion or []]
        try:
            if editando:
                tareas = lotes_programador.actualizar_tarea(
                    editando, nombre or "", marcados, dias, hora or "", destinatarios, bool(unir),
                    nombre_archivo=nombre_unido)
                texto = f"Guardados los cambios de '{(nombre or '').strip()}'."
            else:
                tarea = lotes_programador.nueva_tarea(
                    nombre or "", marcados, dias, hora or "", destinatarios, unir=bool(unir),
                    nombre_archivo=nombre_unido)
                tareas = lotes_programador.anadir_tarea(tarea)
                texto = f"Programada '{tarea['nombre']}' con {len(tarea['informes'])} informe(s)."
        except lotes.LoteError as exc:
            return nada, _aviso(str(exc), "orange"), nada, nada, nada
        return filas_tareas(tareas), _aviso(texto, "green"), None, TEXTO_PROGRAMAR, {"display": "none"}

    @app.callback(
        [Output("lotes-tarea-nombre", "value"),
         Output("lotes-tarea-dias", "value"),
         Output("lotes-tarea-horas", "value"),
         Output("lotes-tarea-destinatarios", "value"),
         Output("lotes-tarea-unir", "checked"),
         Output("lotes-tarea-nombre-unido", "value"),
         Output("lotes-tarea-editando", "data", allow_duplicate=True),
         Output("lotes-tarea-anadir", "children", allow_duplicate=True),
         Output("lotes-tarea-cancelar", "style", allow_duplicate=True),
         Output("lotes-tarea-aviso", "children", allow_duplicate=True)],
        [Input("lotes-tarea-editar", "n_clicks"),
         Input("lotes-tarea-cancelar", "n_clicks")],
        State("lotes-tareas", "selectedRows"),
        prevent_initial_call=True,
    )
    def lotes_editar_tarea(_editar, _cancelar, seleccion):
        """Carga en el formulario la tarea marcada para editarla, o cancela la edición."""
        nada = dash.no_update
        if dash.ctx.triggered_id == "lotes-tarea-cancelar":
            return "", [], "08:00", "", False, "", None, TEXTO_PROGRAMAR, {"display": "none"}, []
        if dash.ctx.triggered_id != "lotes-tarea-editar":
            return (nada,) * 10
        if not seleccion or len(seleccion) != 1:
            return (nada,) * 9 + (_aviso("Marca una sola tarea para editarla.", "orange"),)
        tarea = next((t for t in lotes_programador.cargar_tareas() if t["id"] == seleccion[0]["id"]), None)
        if tarea is None:
            return (nada,) * 9 + (_aviso("Esa tarea ya no existe.", "orange"),)
        aviso = _aviso(
            f"Editando '{tarea['nombre']}'. Cambia lo que necesites y pulsa \"{TEXTO_GUARDAR}\". "
            "Si marcas informes en la tabla de arriba, sustituirán a los de la tarea; si no marcas ninguno, "
            "se conservan los que tenía.", "blue")
        return (tarea["nombre"], [str(d) for d in tarea.get("dias") or []],
                ", ".join(lotes_programador.horas_de(tarea)) or "08:00",
                ", ".join(tarea.get("destinatarios") or []), bool(tarea.get("unir")),
                tarea.get("nombre_archivo") or "", tarea["id"],
                TEXTO_GUARDAR, {"display": "inline-block"}, aviso)

    @app.callback(
        [Output("lotes-tareas", "rowData", allow_duplicate=True),
         Output("lotes-tareas", "selectedRows", allow_duplicate=True),
         Output("lotes-tarea-aviso", "children", allow_duplicate=True)],
        [Input("lotes-tarea-pausar", "n_clicks"),
         Input("lotes-tarea-eliminar", "n_clicks")],
        State("lotes-tareas", "selectedRows"),
        prevent_initial_call=True,
    )
    def lotes_gestionar_tareas(_pausar, _eliminar, seleccion):
        """Pausa, reanuda o elimina las tareas marcadas."""
        if not dash.ctx.triggered_id:
            return dash.no_update, dash.no_update, dash.no_update
        if not seleccion:
            return dash.no_update, dash.no_update, _aviso("Marca antes una tarea en la tabla.", "orange")
        ids = [fila["id"] for fila in seleccion]
        if dash.ctx.triggered_id == "lotes-tarea-eliminar":
            return filas_tareas(lotes_programador.eliminar_tareas(ids)), [], []
        return filas_tareas(lotes_programador.cambiar_activa(ids)), [], []

    @app.callback(
        Output("lotes-historial", "rowData", allow_duplicate=True),
        Input("lotes-historial-actualizar", "n_clicks"),
        prevent_initial_call=True,
    )
    def lotes_actualizar_historial(_n):
        """Vuelve a leer el historial (por ejemplo, tras una ejecución programada)."""
        return filas_historial(lotes.cargar_historial())

    @app.callback(
        [Output("lotes-historial-descarga", "data"),
         Output("lotes-historial-aviso", "children")],
        Input("lotes-historial-descargar", "n_clicks"),
        State("lotes-historial", "selectedRows"),
        prevent_initial_call=True,
    )
    def lotes_descargar_ejecucion(n_clicks, seleccion):
        """Descarga los PDF de una ejecución del historial, si siguen en el servidor."""
        if not n_clicks:
            return dash.no_update, dash.no_update
        if not seleccion:
            return dash.no_update, _aviso("Marca antes una ejecución del historial.", "orange")
        paquete = lotes.paquete_de_ejecucion(seleccion[0]["id"])
        if paquete is None:
            return dash.no_update, _aviso(
                "Los informes de esa ejecución ya no están en el servidor.", "orange")
        return dcc.send_file(str(paquete)), []

    @app.callback(
        [Output("lotes-limpieza-aviso", "children"),
         Output("lotes-limpieza-estado", "children")],
        [Input("lotes-limpieza-guardar", "n_clicks"),
         Input("lotes-limpieza-ahora", "n_clicks")],
        [State("lotes-limpieza-activa", "checked"),
         State("lotes-limpieza-dias", "value"),
         State("lotes-limpieza-tope", "value")],
        prevent_initial_call=True,
    )
    def lotes_limpieza_informes(_guardar, _ahora, activa, dias, tope):
        """Guarda la configuración de limpieza o la ejecuta en el momento."""
        if not dash.ctx.triggered_id:
            return dash.no_update, dash.no_update
        try:
            lotes_limpieza.guardar_config(bool(activa), dias, tope)
            if dash.ctx.triggered_id == "lotes-limpieza-guardar":
                return _aviso("Configuración guardada.", "green"), texto_ocupacion()
            resultado = lotes_limpieza.limpiar()
        except lotes.LoteError as exc:
            return _aviso(str(exc), "orange"), dash.no_update
        return _aviso(
            f"Limpieza hecha: {resultado['borrados']} archivo(s) borrados, "
            f"{resultado['bytes'] / 1024 ** 2:.1f} MB liberados.", "green"), texto_ocupacion()
