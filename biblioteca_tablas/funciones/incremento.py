"""Función de celda: diferencia entre el último y el penúltimo dato de un sensor."""

from typing import Any

CELL_FUNCTION_METADATA: dict[str, Any] = {
    "nombre": "incremento",
    "devuelve": "numero",
    "descripcion": {
        "es": "Calcula valor_actual - valor_anterior a partir de dos columnas de la misma fila.",
        "en": "Calculates valor_actual - valor_anterior from two columns of the same row.", "he": "מחשב valor_actual - valor_anterior מתוך שתי עמודות באותה שורה.",
    },
    "parametros": [
        {"nombre": "valor_actual",   "tipo": "ref_celda", "descripcion": {"es": "Columna con el último dato", "en": "Column with the last value", "he": "עמודה עם הנתון האחרון"}},
        {"nombre": "valor_anterior", "tipo": "ref_celda", "descripcion": {"es": "Columna con el penúltimo dato", "en": "Column with the penultimate value", "he": "עמודה עם הנתון שלפני האחרון"}},
        {"nombre": "decimales",      "tipo": "numero",    "descripcion": {"es": "Decimales para redondear (default 3)", "en": "Decimal places to round (default 3)", "he": "מספר ספרות עשרוניות לעיגול (ברירת מחדל 3)"}},
    ],
}


def evaluate(
    params: dict[str, Any],
    data: dict[str, Any],
    context: dict[str, Any],
) -> float | str:
    """Resta ``valor_actual - valor_anterior`` usando valores ya resueltos de otras columnas.

    No accede a ``data["historico"]``. Los valores llegan resueltos por el motor
    mediante ref_celda desde columnas anteriores de la misma fila.

    Args:
        params:  ``{"valor_actual": float|str, "valor_anterior": float|str, "decimales": int}``.
        data:    No utilizado.
        context: No utilizado.

    Returns:
        Diferencia redondeada, o cadena vacía si alguno de los valores no es numérico.
    """
    decimales: int = int(params.get("decimales") or 3)

    try:
        actual = float(params.get("valor_actual", ""))
        anterior = float(params.get("valor_anterior", ""))
    except (ValueError, TypeError):
        return ""

    diff = round(actual - anterior, decimales)
    if diff > 0:
        return f"↗ +{diff}"
    elif diff < 0:
        return f"↘ {diff}"
    else:
        return f"→ {diff}"
