# 05 — Decisiones de Diseño
_Fecha: 2026-10-11_

Registro de decisiones relevantes. Formato: **Estado** / **Decisión** / **Motivo** / **Consecuencia** / **Fuente**. Las decisiones inferidas (sin documento explícito de decisión) se marcan **[INFERENCIA]**.

---

## DEC-001 — Motor PDF HTML/Playwright como motor productivo único

**Estado:** Aprobada (2026-07-03)

**Decisión:** Migrar el motor de generación PDF de ReportLab/Matplotlib a HTML/Playwright, trasplantando `html_engine.py` de Maketator.

**Motivo:** Unificar el motor con Maketator; eliminar la dependencia de ReportLab; aprovechar Plotly (interactivo) también para gráficos PDF; HTML/CSS es más expresivo para maquetación que el canvas de ReportLab.

**Consecuencia:** Motor más potente y mantenido en Maketator. Requiere `playwright install chromium` post-instalación. `html_engine.py` no se parchea localmente (coordinación con Maketator). ReportLab eliminado de `requirements.txt`.

**Fuente:** Commits `177cb4ab` (trasplante inicial), `92c63be9` (consolidación); `memory/project_v2_motor_html.md`.

---

## DEC-002 — Eliminación del editor visual de plantillas

**Estado:** Aprobada (2026-07-03)

**Decisión:** Eliminar `pages/editor_plantilla.py`, `pages/editor_visual.py`, `dash_component_editor`, y todas las funciones de guardado/edición de plantillas de `utils/template_service.py`.

**Motivo:** Las plantillas se diseñan en Maketator (editor visual externo con React). Mantener un editor local en IncliData es redundante, costoso de mantener y duplica funcionalidad.

**Consecuencia:** IncliData pasa a ser exclusivamente viewer/corrector/printer. El código eliminado queda archivado en `info/legacy/`. La función `cargar_plantilla_para_editor()` (que inyectaba `chartScripts`/`tableScripts` en el estado del editor) también fue eliminada en el mismo commit.

**Fuente:** Commit `9af43705` ("poda de UI de creación/edición de plantillas"). Verificado con `git log -S "cargar_plantilla_para_editor"`: la función aparece en `1271ca04` (foto fija pre-poda) y desaparece en `9af43705`.

---

## DEC-003 — ReportLab archivado en `info/legacy/`

**Estado:** Aprobada (2026-07-03)

**Decisión:** Mover motor ReportLab (`motor_reportlab/`), scripts de gráficos Matplotlib (`graficos_reportlab/`), modelos Pydantic del editor (`template_models.py`), y funciones de informe legacy a `info/legacy/`. Retirar `reportlab` de `requirements.txt`.

**Motivo:** Eliminar deuda técnica y dependencias obsoletas tras migración a HTML. Conservar código como referencia histórica.

**Consecuencia:** Recuperación del estado anterior posible en `tag v1.0-pre-poda-reportlab` o `rama archive/full-editor-reportlab`. Sin camino de vuelta sin esa rama.

**Fuente:** Commit `92c63be9` ("consolidación migración motor HTML — ReportLab retirado, código muerto archivado").

---

## DEC-004 — Puente `json_inclis` como mecanismo de integración sensor→motor

**Estado:** Aprobada (2026-07-03)

**Decisión:** Al subir un archivo de sensor en Graficar, `pages/graficar.py` escribe el JSON completo en `json_inclis/{sensor_id}.json`. El motor HTML y las funciones de tabla leen ese archivo desde disco.

**Motivo:** El motor HTML necesita acceso a los datos del sensor en tiempo de render sin modificar `html_engine.py` (que no puede recibir los datos por parámetro sin cambiar el contrato). El fichero en disco es la solución más simple.

**Consecuencia:** El sensor debe haberse subido en la misma sesión para que el archivo exista. La regla de claves del store (solo timestamps + `info` + `umbrales`) y la ubicación de `_sensor_id` dentro de `info{}` son consecuencia de esta decisión (ver DEC-006).

**Fuente:** Commits `1b269f32` ("puente json_inclis en la subida"), `0e8e1251` ("_sensor_id movido a info{}").

---

## DEC-005 — Stubs de compatibilidad `models/server.py` y `models/database.py`

**Estado:** Aprobada

**Decisión:** Mantener `class Server` y `get_session()` como stubs que lanzan `RuntimeError`. Existen solo para satisfacer los imports condicionales de `html_engine.py` (líneas 3304-3305 y 3817-3818).

**Motivo:** `html_engine.py` se trasplanta completo desde Maketator (donde sí existe ORM). No es viable modificarlo para eliminar esos imports sin desincronizarlo de Maketator.

**Consecuencia:** IncliData no tiene ORM. La rama SQL de `html_engine` nunca se ejecuta porque `context` nunca lleva `server_id`. Si alguna plantilla intentara usar datos SQL, el error sería explícito.

**Fuente:** Docstrings de `models/server.py` y `models/database.py`; `CONTEXT.md §stubs`.

---

## DEC-006 — Regla de claves raíz del store `graficar-tubo`

**Estado:** Aprobada

**Decisión:** Las claves raíz del store `graficar-tubo` son exclusivamente timestamps ISO 8601 + `info` + `umbrales`. Cualquier metadato va dentro de `info{}`.

**Motivo:** Permite iterar campañas directamente sobre las claves del store sin filtrar metadatos. El `_sensor_id` estaba originalmente en la raíz y rompía este invariante.

**Consecuencia:** `_sensor_id` vive en `info._sensor_id`. Todo código que accede al sensor_id debe buscarlo ahí.

**Fuente:** Commit `0e8e1251` ("_sensor_id movido a info{} — las claves raíz del store deben ser solo timestamps de campaña"); `CLAUDE.md`.

---

## DEC-007 — Arranque dual con `exclude_patterns`

**Estado:** Aprobada

**Decisión:** Dos modos de arranque: estable (`debug=False, use_reloader=False`) y dev (`INCLIDATA_DEBUG=1`, con `exclude_patterns` protegiendo `json_inclis/` y `_assets/`).

**Motivo:** El watcher de werkzeug reiniciaba el servidor cuando la app escribía `json_inclis/*.json` durante un callback en vuelo, matando la petición con "server did not respond". Desactivar el reloader completo en dev haría perder el hot-reload de cambios de código.

**Consecuencia:** En modo dev: sin hot-reload (`dev_tools_hot_reload=False`), pero el reloader detecta cambios de código mientras protege los archivos de runtime.

**Fuente:** `CONTEXT.md §arranque dual`, `CLAUDE.md`.

---

## DEC-008 — Adopción del esquema de plantilla Maketator (HTML)

**Estado:** Aprobada

**Decisión:** IncliData adopta el esquema JSON de Maketator para plantillas: campo `engine:"html"`, rutas de scripts con namespace `html/`, tokens `$CURRENT*`, estructura `secciones` round-trip.

**Motivo:** El motor HTML se trasplanta completo desde Maketator; adoptar su esquema evita una capa de conversión. Las plantillas anteriores (esquema ReportLab) son incompatibles.

**Consecuencia:** Plantillas antiguas (ReportLab) no funcionan con el motor HTML sin conversión. El contrato vigente es `_migracion/CONTRATO_motor_maketador.md`.

**Fuente:** `CONTRATO_motor_maketador.md §2.1`; commit `177cb4ab`.

---

## DEC-009 — Consolidación del trigger PDF de `graficar.py` en `report_engine`

**Estado:** Aprobada

**Decisión:** El callback `generar_informe_pdf` en `pages/graficar.py` llama a `report_engine.generate_report_pdf_from_state()`, no a `pdf_generator.py` directamente.

**Motivo:** Unificar la vía de generación PDF en `report_engine.py`; eliminar dependencia directa de `pdf_generator.py` (ya archivado). Las dos vías que existían en v1.0 (editor visual → `from_state`; graficar → `pdf_generator` directo) se consolidan en una.

**Consecuencia:** Toda generación PDF pasa por `report_engine.py`. `pdf_generator.py` ya no forma parte del código vivo.

**Fuente:** Commit `1b269f32` ("Graficar recableado al motor HTML"); `pages/graficar.py:1992-2048`.

---

## DEC-010 — Re-trasplante del motor HTML: solo motor `html`, sin `dinamico`

**Estado:** Aprobada (2026-12-06, decisión del usuario)

**Decisión:** IncliData mantiene únicamente el motor `html`. El motor `dinamico` de Maketator no se trae ("no aplica en IncliData"). El re-trasplante del motor (sprint S4) sustituye `engines/html_engine.py` por el de maketator_web `48e245f`, actualiza los scripts de inclinómetros ya presentes, añade `grafico_inclinometro_v3`, `grafico_escala_inclis_v2`, `nesima_lect_incli_v2`, los módulos `utils/campanas_inclis.py` y `utils/lectura_delta.py`, y las plantillas `Incli_vertical_00_iter_1` a `iter_5`. Todo copia literal, sin modificar.

**Motivo:** El motor de IncliData era idéntico byte a byte al de Maketator `54561ca1` (2026-06-29), sin parches locales, y las plantillas de inclinómetros nuevas de Maketator (`iter_3` a `iter_5`) usan scripts que IncliData no tenía.

**Consecuencia:** `utils/report_engine.py` no se toca (su única diferencia con Maketator es el registro del motor `dinamico`). `utils/script_registry.py` y `utils/template_service.py` NO se traen de Maketator: tienen el mismo nombre pero distinto contrato, y se conservan las versiones de IncliData. No se traen los módulos que el motor solo importa en ramas de mapa, sinóptico o consulta a servidor (`datos_cache`, `gis_client`, `alarma_*`, `sensor_palette`, `sensor_clave`, `serie_function_registry`, `sinoptico_componentes`, `core/data_fetcher`), ni los scripts de Maketator que no son de inclinómetros. `grafico_spline_l9_v2.py` se deja en su versión anterior porque la nueva exige `utils/sensor_palette`. Cambios visibles en informes existentes: los huecos de imagen sin asignar dejan de imprimirse y la tabla lleva una fila menos por página.

**Fuente:** Comparación de repositorios del 2026-12-06 (IncliData `610e3809`, maketator_web `48e245f`); sprint S4.

---

## DEC-011 — Módulo IPI integrado como vertical aislado (`/ipi`)

**Estado:** Aprobada (2026-12-06, decisión del usuario)

**Decisión:** La gestión de inclinómetros automáticos (IPI), desarrollada como prueba de concepto en el repositorio Inclidata_IPI, entra en IncliData como módulo vertical aislado: página `/ipi`, con sus propios archivos (`pages/ipi.py`, `pages/ipi_layout.py`, `utils/ipi_*.py`, `utils/funciones_ipi.py`, `utils/funciones_importar_ipi.py`, `utils/funciones_importar_sigap.py`, `utils/renormalizar.py`) copiados literalmente desde Inclidata_IPI `db42578`, sin su historial git. Se mantienen dos almacenes: sensores manuales en JSON (`data/`, `json_inclis/`) y sensores IPI en `ipi_data/{sensor_id}/` (SQLite + Parquet).

**Motivo:** El PoC se diseñó para trasplantarse copiando carpetas (ids con prefijo `ipi-`, sin dependencias de las páginas de IncliData). Unificar los dos almacenes es un trabajo aparte y no es necesario para que ambos convivan.

**Consecuencia:** `app.py` añade la entrada de menú, la ruta y el registro de callbacks, y amplía `exclude_patterns` con los archivos que IPI escribe en runtime. `requirements.txt` añade `pymysql` (importación desde SIGAP, import diferido). `ipi_data/` no se versiona (contiene datos y `conexiones.json` con credenciales). El módulo IPI no usa el motor PDF: la impresión de IPI queda para un sprint posterior. Reglas del módulo, heredadas del PoC: ningún dato de lectura entra en stores Dash; todos los ids llevan prefijo `ipi-`; series temporales con `go.Scattergl`; NULL distinto de 0; SQLite por `sqlite3` sin ORM. El diseño detallado sigue documentado en el repositorio Inclidata_IPI (`CONTEXT.md`, `info/APRENDIZAJES.md`).

**Fuente:** Sprint S5; Inclidata_IPI `db42578`; `info/APRENDIZAJES.md` de Inclidata_IPI, sección "Plan de reintegración en IncliData".

---

## DEC-012 — Las plantillas llegan de Maketator en paquetes (`.zip` con manifiesto)

**Estado:** Aprobada (2026-12-13, decisión del usuario; primero el lado IncliData)

**Decisión:** Las plantillas diseñadas en Maketator se llevan a IncliData en un paquete `.zip` con `manifest.json`, `plantilla/{nombre}.json` y `plantilla/assets/` (imágenes estáticas). El importador es `utils/paquete_plantillas.py` (consola: `python -m utils.paquete_plantillas inspeccionar|importar|crear`). El formato (versión 1) está descrito en el docstring de ese módulo.

**Motivo:** IncliData debe funcionar de forma autónoma, con su propio motor y sus plantillas en disco. Hasta ahora las plantillas se copiaban a mano y sin sus imágenes.

**Consecuencia:** El paquete nunca transporta código: declara qué scripts necesita y el importador rechaza la plantilla si esta instalación no los tiene (hay que re-trasplantar el motor antes). Solo motor `html` (DEC-010). El JSON se instala sin modificar en `biblioteca_plantillas/html/{nombre}/`; no se sobrescribe una plantilla existente sin pedirlo. Se validan rutas, tipos de archivo, tamaños y sumas SHA-256. Al cargar una plantilla en Graficar, las rutas de imagen relativas a su carpeta se convierten en absolutas solo en memoria (`absolutizar_imagenes`), porque el motor no las resuelve cuando renderiza desde estado; el motor no se toca. Pendiente: exportador en Maketator e importación desde la interfaz. Las imágenes en modo dinámico se tratan en DEC-013. El contrato `_migracion/CONTRATO_motor_maketador.md` no se ha modificado; el formato del paquete se incorporará a él cuando se coordine con Maketator.

**Fuente:** Sprint S6; `utils/paquete_plantillas.py`; `tests/test_paquete_plantillas.py`.

---

## DEC-013 — Imágenes dinámicas de los informes: se eligen al imprimir

**Estado:** Aprobada (2026-12-13, decisión del usuario)

**Decisión:** Los huecos de imagen en modo dinámico de una plantilla (logos) se eligen en el diálogo de informe de Graficar: un selector por hueco, con los archivos de la carpeta `images/` de IncliData. La última elección por plantilla se recuerda en el navegador.

**Motivo:** Es el funcionamiento de Maketator (la imagen se elige por informe, no va dentro de la plantilla) y permite usar una misma plantilla con logos de distintos clientes. IncliData no rellenaba `context["imagenes_dinamicas"]`, por lo que esos logos nunca se imprimían.

**Consecuencia:** `utils/imagenes_informe.py` localiza los huecos, lista `images/` y construye `context["imagenes_dinamicas"]`; `pages/graficar.py` añade los selectores y los pasa al motor. El motor no se toca. `images/` es la misma carpeta que usa el motor (`_IMAGES_DIR`); se versiona vacía (`.gitkeep`) y el usuario copia ahí sus logos. Un hueco sin elección no imprime nada. La memoria vive en el almacenamiento local del navegador (`graficar-imagenes-memoria`), no en disco.

**Fuente:** Sprint S6; `utils/imagenes_informe.py`; `tests/test_imagenes_informe.py`.

---

## DEC-014 — Impresión por lotes y programada propia, para el periodo de transición

**Estado:** Aprobada (2026-12-13, decisión del usuario)

**Decisión:** Mientras los datos de inclinómetros no estén integrados en TunnelData, Maketator no imprime inclinómetros y los informes se generan desde IncliData. Para ello IncliData tendrá un módulo propio y ligero de impresión por lotes y programada, en tres pasos: (1) generación del PDF separada de la pantalla de Graficar y lanzable por consola; (2) página de lotes; (3) programador con historial.

**Motivo:** Trasplantar la dispatch table y el programador de Maketator supondría traer más de 13.000 líneas acopladas a su base de datos, servidores, traducciones y sistema de diseño, y mantenerlas sincronizadas. Un módulo propio cubre la necesidad del periodo de transición y se puede retirar sin afectar al resto.

**Consecuencia:** Paso 1 hecho: `utils/generar_informe.py` reúne la sustitución de `$CURRENT`, el contexto del contrato §2.2 y la llamada al motor; lo usan `pages/graficar.py` y la consola (`python -m utils.generar_informe SENSOR.json PLANTILLA salida.pdf`). El motor y el contrato no se tocan. Las plantillas siguen llegando de Maketator por paquete (DEC-012). Para la impresión desatendida los JSON de sensor deben estar en una carpeta del servidor. Los sensores IPI quedan fuera hasta que exista su proyección a PDF. El vínculo de datos por API con Maketator queda aparcado.

Paso 2 hecho: página `/lotes`. Cada informe del lote es un sensor de `data/`, una plantilla, sus imágenes dinámicas, el número de últimas campañas y la carpeta de salida; la campaña seleccionada es siempre la última activa al generar. La lista se guarda en `lotes/informes.json` y los PDF van por defecto a `informes/` (ninguna de las dos carpetas se versiona). No hay base de datos. La generación corre en un hilo, un lote a la vez, y un informe que falla no detiene el resto.

Paso 3 hecho: entrega, programador e historial. Al generar un lote se elige la entrega: descargarlo al terminar (un PDF, o un `.zip` si son varios), enviarlo por correo o solo guardarlo en el servidor; los PDF quedan siempre en su carpeta. El correo usa `utils/mailer.py`, copia literal del de Maketator (mismas variables `SMTP_*` en `.env`); todo el lote va en un solo mensaje, y solo se reparte en varios si los adjuntos superan lo que admite el correo (cambio del 2026-12-13 tras las pruebas del usuario; antes iba un PDF por mensaje). Se puede elegir entre un PDF por informe o todos unidos en un único PDF (`pypdf`; Maketator documenta un fallo de PyPDF2 3.0.1 al unir, por eso no se usa). Las tareas programadas se pueden editar. Una tarea admite varias horas al día. Al unir se puede elegir el nombre del PDF (`{fecha}` se sustituye por la fecha). Las tareas programadas son semanales (días y hora local del servidor), se guardan en `lotes/tareas.json` y las revisa cada 30 s un hilo de la propia aplicación (`utils/lotes_programador.py`), arrancado desde `app.py`. No se recuperan ejecuciones perdidas: un turno que se pasa más de 10 minutos queda anotado como no realizado. Cada ejecución, manual o programada, se anota en `lotes/historial.json` (últimas 500) y sus PDF se pueden volver a descargar mientras sigan en disco. Limpieza de la carpeta de informes (aprobada por el usuario el 2026-12-13): `utils/lotes_limpieza.py` borra una vez al día los `.pdf` y `.zip` de `informes/` con más de N días (30 por defecto) y, si aun así se supera un tope de tamaño (2 GB por defecto), los más antiguos; ambos valores se cambian en la página Lotes y se guardan en `lotes/config.json`. Las carpetas de salida personalizadas no se tocan.

**Fuente:** `utils/generar_informe.py`; `utils/lotes.py`; `utils/lotes_programador.py`; `utils/lotes_limpieza.py`; `utils/mailer.py`; `pages/lotes.py`; `pages/lotes_layout.py`; `tests/test_generar_informe.py`; `tests/test_lotes.py`; `tests/test_lotes_programador.py`; `tests/test_mailer.py`.

---

## Pendiente de confirmar (desde `ESTUDIO_impresion_independiente.md §7`)

Las siguientes preguntas del estudio no tienen evidencia de resolución explícita:

| # | Pregunta original | Estado | Evidencia encontrada |
|---|---|---|---|
| 6 | Gestión de assets de imágenes en plantillas externas (logos, imágenes corporativas) | **Pendiente confirmar** | `utils/asset_manager.py` se conserva con funciones de lectura (`get_asset_path`, `resolve_image_path`). No hay documentación de cómo se transfieren assets desde Maketator a `biblioteca_plantillas/_assets/`. |
