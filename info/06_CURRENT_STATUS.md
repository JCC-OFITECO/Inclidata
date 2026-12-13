# 06 — Estado Actual del Proyecto
_Fecha: 2026-10-11_

---

## Versión actual

**v2.0** — tag `v2.0-motor-html` (2026-07-03)

Hito: migración completa al motor HTML/Playwright, eliminación del editor visual, archivado de ReportLab. IncliData es a partir de aquí un viewer/corrector/printer sin capacidad de edición de plantillas.

---

## Completado

| Área | Descripción |
|---|---|
| Motor HTML/Playwright | `engines/html_engine.py` + `utils/report_engine.py` trasplantados y operativos |
| Eliminación del editor | `pages/editor_plantilla.py`, `pages/editor_visual.py`, `dash_component_editor` eliminados |
| Limpieza de residuos del editor (S1, 2026-12-06) | `utils/funciones_grupos.py`, `utils/funciones_configuracion_plantilla.py` y `scripts/migrate_assets.py` archivados en `info/legacy/` (sin importadores en código vivo). `pages/info.py` ya no anuncia el editor: remite a Maketator. Las funciones de escritura de `utils/asset_manager.py` quedan sin llamadores en código vivo. |
| pandas 3 y versiones fijadas (S2, 2026-12-06) | `requirements.txt` pasa de mínimos (`>=`) a versiones fijadas (`==`): dash 4.4.1, dash-mantine-components 2.8.0, dash-ag-grid 35.3.0, plotly 6.9.0, pandas 3.0.5, numpy 2.5.2, más pyarrow 25.0.1. Se retira el tope `pandas<3.0`. Sin cambios de código. Verificado frente al entorno anterior: 84 tests, 5 layouts, HTML del informe (captura idéntica píxel a píxel) y prueba de humo en navegador. Pendiente de validar en Windows: generación de un PDF real y registro de cambios al editar celdas en Correcciones. |
| Re-trasplante del motor HTML (S4, 2026-12-06) | `engines/html_engine.py` sustituido por el de maketator_web `48e245f` (antes: `54561ca1`, 2026-06-29). Scripts de inclinómetros actualizados y añadidos (`grafico_inclinometro_v3`, `grafico_escala_inclis_v2`, `nesima_lect_incli_v2`), módulos `utils/campanas_inclis.py` y `utils/lectura_delta.py`, y plantillas `Incli_vertical_00_iter_1` a `iter_5`. Todo copia literal. Solo motor `html` (DEC-010). Verificado: 84 tests, render HTML de `iter_0`, `iter_3` e `iter_5` y prueba de humo en navegador. Pendiente de validar en Windows: PDF real con una plantilla antigua y una nueva. |
| Módulo IPI integrado (S5, 2026-12-06) | Página `/ipi` con el código de Inclidata_IPI `db42578` copiado literalmente (2 páginas y 8 módulos de `utils/`). Datos en `ipi_data/` (SQLite + Parquet, sin versionar). `pymysql` añadido a `requirements.txt`. La app pasa de 62 a 130 callbacks, sin ids duplicados. Verificado con un sensor sintético de 65 nodos y 26.256 campañas, comparando con la app IPI original: mismo resultado. Sin impresión PDF de IPI todavía (DEC-011). Pendiente de validar en Windows con datos reales. |
| Importador de paquetes de plantillas (S6, 2026-12-13) | `utils/paquete_plantillas.py`: formato de paquete v1, inspección, importación y empaquetador de referencia, con 22 tests. Graficar convierte en absolutas, en memoria, las rutas de imagen relativas a la carpeta de la plantilla, de modo que las imágenes estáticas ya se imprimen. El diálogo de informe ofrece un selector por cada hueco de imagen dinámica, con los archivos de `images/` (DEC-013, 6 tests). Pendiente: exportador en Maketator e importación desde la interfaz (DEC-012). |
| Generación de informes sin navegador (lotes, paso 1, 2026-12-13) | `utils/generar_informe.py`: la generación del PDF sale del callback de Graficar a un módulo que usan la pantalla y la consola (`python -m utils.generar_informe`), con 14 tests. Base de la impresión por lotes y programada (DEC-014). |
| Página Lotes (lotes, paso 2, 2026-12-13) | `/lotes`: tabla de informes definidos (sensor de `data/`, plantilla, logos, últimas campañas, carpeta de salida) y generación en segundo plano de los seleccionados, con avance y resultado por informe. `utils/lotes.py` + `pages/lotes.py` + `pages/lotes_layout.py`, 9 tests. Lista en `lotes/informes.json`, PDF en `informes/` (no versionados). |
| Entrega, programador e historial de lotes (paso 3, 2026-12-13) | Entrega del lote por descarga, correo o solo en servidor; tareas semanales con hilo propio (`utils/lotes_programador.py`); historial en `lotes/historial.json`; correo con `utils/mailer.py` copiado de Maketator y `python-dotenv` (variables `SMTP_*` en `.env`, ver `.env.example`). Mejoras tras las pruebas del usuario: elegir entre un PDF por informe o un único PDF (`pypdf`), todo el lote en un solo correo y edición de tareas. Añadidos después: varias horas por tarea, nombre elegible para el PDF único y limpieza automática de `informes/` por antigüedad y tope de tamaño (`utils/lotes_limpieza.py`). Pendiente: sensores IPI en lotes, y arranque del programador si la aplicación se sirve sin `python app.py`. |
| ReportLab retirado | Fuera de `requirements.txt` y del código vivo; archivado en `info/legacy/` |
| Puente json_inclis | Escritura al subir sensor; lectura por motor HTML y funciones de tabla |
| Refactorización Fase 1-3 | Limpieza, separación de layouts, extracción a utils |
| Arranque dual | Estable (`python app.py`) y dev (`INCLIDATA_DEBUG=1`) con `exclude_patterns` |
| Correcciones Rozmarin | Datos de sensores IN-02, 07, 09, 14, 21, 22 y spikes corregidos (commit `e585675d`, 2026-10-11) |
| Vista 3D y slider temporal | Vista 3D interactiva, slider temporal proporcional con snap, eje temporal independiente (commits `cea73f5f`–`dc411fc4`) |
| CodeGraph | Indexado (`.codegraph/`, 2026-10-11, 132 archivos, 1424 nodos, 2643 aristas) |

---

## Backlog activo

| Prioridad | Área | Descripción |
|---|---|---|
| 🟡 Media | `pages/graficar.py` | Callbacks `actualizar_graficos` y `actualizar_grafico_temporal` muy largos; candidatos a extracción a `utils/funciones_graficar.py` |
| 🟢 Baja | `models/server.py`, `models/database.py` | Stubs que ocultan la dependencia con Maketator; documentados pero no eliminables sin cambio en `html_engine.py` |
| 🟢 Baja | `biblioteca_plantillas/incli_L9_BCN_v0[b]/` | Corchetes en el nombre del directorio pueden romper glob/shell en algunos entornos |
| 🔵 Info | Ingesta de plantillas desde Maketator | La única vía es copiar manualmente la carpeta `{nombre}/` en `biblioteca_plantillas/html/`. El endpoint HTTP (Opción B del ESTUDIO §4.4) nunca se implementó ni se tomó decisión explícita de descartarlo. `generate_report_pdf_from_state()` es el mecanismo interno de render —el nombre es histórico del editor React ya eliminado— no un mecanismo de ingesta. |
| 🔵 Info | Gestión de assets de plantillas externas | No documentado cómo se transfieren imágenes (logos, imágenes corporativas) desde Maketator a `biblioteca_plantillas/_assets/`. `utils/asset_manager.py` conserva las funciones de lectura (`get_asset_path`, `resolve_image_path`) pero no hay procedimiento definido para la escritura desde fuera. |
| 🟢 Baja | Vista previa de informe | `report_engine.py` expone `generate_preview_html_from_state` y `render_preview_png` pero no están cableados a la UI de Graficar. Una vista previa real (sin ReportLab) es posible sin nueva infraestructura. |
| 🟢 Baja | Mantenimiento del motor | Revisar periódicamente re-trasplante si Maketator evoluciona `html_engine` (nuevos tipos de elemento, rama BD real). Método: inventario de imports → clausura → condiciones de parada. |

El backlog de la "Fase 4" descrito en `state.md` (refactorización de `editor_plantilla.py`) quedó obsoleto al eliminarse el editor en v2.0.

---

## Archivos residuales pendientes de limpieza

Limpieza hecha el 2026-12-13:

- `data/` deja de versionarse (1.792 archivos de datos de obra y pruebas). La carpeta se conserva vacía con `.gitkeep`, porque Importar, Correcciones e Importar umbrales trabajan sobre ella; su contenido vive solo en cada equipo o servidor. Los archivos siguen en el historial de git.
- Eliminados `kk/`, `temp_lovable_reference` (enlace a un repositorio inexistente), `test_thread.pdf` y `test_thread_after_app.pdf`.
- `debug_bias.json` y `debug_spikes.json` (los escribe `pages/correcciones.py` en ejecución) se eliminan del repositorio y pasan a `.gitignore`.

Se conservan `state.md` y `memory/`, obsoletos pero citados como fuente en `01_RULES.md` y `05_DECISIONS.md`.

## Deuda técnica activa

Fuente: `CONTEXT.md`, `state.md`.

| Item | Prioridad |
|---|---|
| `pages/graficar.py` — callbacks muy largos (`actualizar_graficos`, `actualizar_grafico_temporal`) | Media |
| `models/server.py` y `models/database.py` — stubs que ocultan dependencias de Maketator | Baja |
| `biblioteca_plantillas/incli_L9_BCN_v0[b]/` — corchetes en nombre pueden romper glob | Baja |
| `pages/spikes.json` — ruta relativa intencional (`path calculado en correcciones.py:1059`); documentar mejor | Baja |
| `README.md` — desactualizado (describe v1.0 con ReportLab/Matplotlib y editor de plantillas) | Baja |
| `CONTEXT_maketator_web.md` en el repo — describe arquitectura de Maketator Web; su presencia genera confusión | Baja |
| `print()` residuales en páginas vivas — confirmados en `graficar.py:541` (fallback leyenda) | Baja |
| Logs `[HTML][DBG]` y `[DEBUG-STATIC-FN]` del motor ruidosos en nivel `WARNING`; corrección se coordina con Maketator | Baja |
| `sensor_id` sin sanitización de nombre de archivo: si `nom_sensor` contiene caracteres inválidos en rutas, la escritura de `json_inclis/{sensor_id}.json` falla en `graficar.py:400` sin validación previa. Además, si `nom_sensor` difiere del stem del archivo subido, el nombre del archivo en `data/` y `sensor_id` divergen (no rompe el render, que usa `json_inclis/`, pero viola la convención de 04 §1). | Baja |

---

## Discrepancias detectadas

Estado tras la verificación en la Fase 0 de auditoría.

| # | Discrepancia | Estado | Verificación |
|---|---|---|---|
| 1 | `README.md` describe v1.0: Matplotlib, ReportLab, editor de plantillas como activos | **Confirmada** | README no fue actualizado en v2.0. Contenido obsoleto. |
| 2 | `info/PROJECT_SNAPSHOT.md` (2026-07-01) dice "motor activo = ReportLab" | **Confirmada** | Snapshot tomado 2 días antes de v2.0 (2026-07-03). Quedó inmediatamente obsoleto. |
| 3 | `info/ESTUDIO_impresion_independiente.md §7` lista 8 decisiones "abiertas" | **Parcialmente resuelta** | 7 de 8 tienen evidencia de resolución en código/commits (DEC-001 a DEC-009). La #6 (assets) permanece pendiente. Ver `05_DECISIONS.md`. |
| 4 | `CONTEXT_maketator_web.md` describe módulos de Maketator Web que no existen en IncliData | **Confirmada** | `dispatch_table.py`, `admin_servidores.py`, ORM SQLite completo, `engines/reportlab_engine.py`, `core/job_runner.py` no existen en IncliData. El archivo es referencia del sistema origen del trasplante. |
| 5 | `state.md §Fase 4` menciona `pages/editor_plantilla.py` como pendiente de refactorizar | **Confirmada (obsoleta)** | El archivo fue eliminado en v2.0 (commit `9af43705`). La Fase 4 del backlog quedó desactualizada. |
| 6 | `kk/` descrita como "eliminada" en `state.md §1.6` pero existe y está rastreada por git | **Confirmada** | `git ls-files kk/` devuelve `kk/grafico_inclinometro_v1.py`. La carpeta `kk/` del estado anterior (plantillas sandbox) fue eliminada, pero esta `kk/` con un script de gráfico es diferente o fue recreada. | Resuelta en la limpieza del 2026-12-13.
| 7 | `debug_bias.json` y `debug_spikes.json` descritos como "eliminados" en `state.md §1.3` pero presentes y rastreados | **Confirmada** | Son generados en runtime por `pages/correcciones.py`. La limpieza de `state.md §1.3` se refería a versiones anteriores; reaparecen como artefactos de ejecución. | Resuelta en la limpieza del 2026-12-13.
| 8 | `models/server.py` y `models/database.py` en `CONTEXT.md §stubs` vs. su contenido real | **Resuelta** | Verificado: son stubs con `class Server` y `get_session()` que lanzan `RuntimeError` explícito. Comportamiento exactamente el descrito. No hay discrepancia funcional. |

---

## Recuperación del estado anterior

| Punto de restauración | Descripción |
|---|---|
| `tag v1.0-pre-poda-reportlab` | Estado completo con editor visual React, motor ReportLab activo, `dash_component_editor` |
| `rama archive/full-editor-reportlab` | Ídem; rama de archivo permanente |
