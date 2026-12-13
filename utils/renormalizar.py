"""
Herramienta para renormalizar lecturas de un sensor sin volver a importar el archivo original.

Justificacion:
    raw_a y raw_b se almacenan intactos en el Parquet. Si el usuario corrige el signo,
    la formula o el factor de calibracion en la tabla info del sensor, basta con ejecutar
    este script para recalcular dev_a y dev_b aplicando la nueva config. No hace falta
    recuperar el archivo .dat original del fabricante.

Uso:
    python utils/renormalizar.py SENSOR_ID
"""

import logging
import sys
import time
from pathlib import Path

# Permitir ejecucion desde la raiz del proyecto
sys.path.insert(0, str(Path(__file__).parent.parent))

from utils import funciones_ipi, ipi_calc, ipi_store

logger = logging.getLogger(__name__)


def renormalizar(sensor_id: str) -> None:
    """Recalcula dev_a y dev_b de todas las filas del sensor con la config activa."""
    t0 = time.perf_counter()

    config = ipi_store.config_normalizacion(sensor_id)
    logger.info(
        "Renormalizando '%s' con config: formula=%s signo=%s longitud_m=%s",
        sensor_id, config.get("formula"), config.get("signo"), config.get("longitud_m"),
    )

    filas_crudas = ipi_store._leer_crudo_nativo(sensor_id)
    if not filas_crudas:
        logger.warning("No hay filas para renormalizar en '%s'", sensor_id)
        return

    logger.info("Filas leidas: %d", len(filas_crudas))

    filas_norm = funciones_ipi.normalizar_filas(filas_crudas, config)
    ipi_store.guardar_lecturas(
        sensor_id, filas_norm,
        config_aplicada=config,
        renormalizado_en=time.strftime("%Y-%m-%dT%H:%M:%S"),
    )

    elapsed_dev = time.perf_counter() - t0
    logger.info(
        "Renormalizacion completada: %d filas en %.2f s", len(filas_norm), elapsed_dev
    )

    # La renormalización cambia dev_a/b → el calc derivado queda vencido
    res_calc = ipi_calc.regenerar_calc(sensor_id)
    if res_calc.get("ok"):
        logger.info(
            "Calc regenerado tras renormalización: %d filas en %d ms",
            res_calc.get("n_filas", 0), res_calc.get("ms_total", 0),
        )
    else:
        logger.warning("Calc no regenerado: %s", res_calc.get("motivo", "desconocido"))


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    if len(sys.argv) != 2:
        logger.error("Uso: python utils/renormalizar.py SENSOR_ID")
        sys.exit(1)

    renormalizar(sys.argv[1])
