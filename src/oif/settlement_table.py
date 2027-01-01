"""Boundary values for the settlement table shared by UI and report exports.

This module only presents the saved calculation. It does not choose Hc, rebuild
stress diagrams, or change the stress used by the settlement formula.
"""

from decimal import Decimal, InvalidOperation

from .pz_settlement import MODE_LECTURE
from .units import Quantity


SETTLEMENT_TABLE_HEADERS = (
    "Вид грунта", "zᵢ, м", "hᵢ, м", "ξ = 2z/b", "α",
    "σzp,i, кПа", "σzp,i ср, кПа", "σzy,i, кПа", "σzy,i ср, кПа",
    "σzp ср − σzy ср, кПа", "σzg,i, кПа", "0,5·σzg,i, кПа", "Eᵢ, МПа",
)
SETTLEMENT_TABLE_PLACES = (None, 3, 3, 3, 3, 2, 2, 2, 2, 2, 2, 2, 2)
SETTLEMENT_TABLE_WORD_WIDTHS = (2, 1.5, 1.5, 1.5, 1.2, 2.1, 2.3, 2.1, 2.3, 2.8, 2.1, 2.1, 1.8)


class SettlementTableError(ValueError):
    pass


def settlement_table_columns(snapshot: dict) -> tuple[int, ...]:
    """Display column indices in the stable thirteen-position raw table."""
    omitted = (7, 8, 9) if snapshot.get("stress_mode") == MODE_LECTURE else ()
    return tuple(index for index in range(len(SETTLEMENT_TABLE_HEADERS)) if index not in omitted)


def settlement_table_headers(snapshot: dict) -> tuple[str, ...]:
    return tuple(SETTLEMENT_TABLE_HEADERS[index] for index in settlement_table_columns(snapshot))


def settlement_table_word_widths(snapshot: dict) -> tuple[float, ...]:
    return tuple(SETTLEMENT_TABLE_WORD_WIDTHS[index] for index in settlement_table_columns(snapshot))


def settlement_table_display_rows(snapshot: dict) -> list[tuple]:
    columns = settlement_table_columns(snapshot)
    return [tuple(row[index] for index in columns) for row in settlement_table_rows(snapshot)]


def settlement_hc_description(snapshot: dict) -> str:
    """Explain the boundary used by a conditional-foundation table."""
    details = snapshot.get("hc_details") or {}
    if snapshot.get("hc_origin") == "manual":
        requested = details.get("requested_depth")
        return (("Hc задана пользователем; принята нижняя граница целого слоя"
                 + (f" (запрошено {requested['value']} м)" if requested else "")) if snapshot.get("hc")
                else "Ручная Hc не принята")
    if details:
        return f"Автоматический поиск Hc: нижняя граница первого подходящего целого слоя. {details.get('source', '')}"
    return "Автоматическая Hc не определена" if snapshot.get("hc_origin") == "automatic" else "Принятая граница сжимаемой толщи"


def _decimal(value) -> Decimal:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise SettlementTableError("Некорректное число в сохранённой таблице осадки") from exc
    if not number.is_finite():
        raise SettlementTableError("Неконечное число в сохранённой таблице осадки")
    return number


def _quantity(value: dict | None, unit: str) -> Decimal | None:
    if value is None:
        return None
    try:
        return _decimal(Quantity.from_dict(value).to(unit).value)
    except (KeyError, TypeError, ValueError) as exc:
        raise SettlementTableError("Некорректная величина в сохранённой таблице осадки") from exc


def settlement_table_rows(snapshot: dict) -> list[tuple]:
    """Return shared boundary columns; averages belong to the layer above it.

    At z=0 the layer height is zero and layer averages do not exist. Missing
    optional stress values remain None rather than becoming numerical zeros.
    """
    layers = (snapshot.get("settlement") or {}).get("layers", [])
    if not layers:
        return []
    fields = (
        "soil", "top_m", "bottom_m", "z_top_m", "z_bottom_m", "xi_top", "xi_bottom",
        "alpha_top", "alpha_bottom", "sigma_zp_top", "sigma_zp_bottom", "sigma_zp",
        "sigma_zy_top", "sigma_zy_bottom", "sigma_zy_average", "stress_difference",
        "sigma_zg_top", "sigma_zg_bottom", "modulus",
    )
    for layer in layers:
        if any(key not in layer for key in fields):
            raise SettlementTableError(
                "Снимок расчёта не содержит полной таблицы осадки. "
                "Выполните расчёт повторно, чтобы получить значения на границах слоёв"
            )
    first = layers[0]
    def half_geostatic(value):
        stress = _quantity(value, "kPa")
        return None if stress is None else stress / 2

    result = [(
        f"ИГЭ-{first['soil']}", _decimal(first["z_top_m"]), Decimal(0),
        _decimal(first["xi_top"]), _decimal(first["alpha_top"]),
        _quantity(first["sigma_zp_top"], "kPa"), None,
        _quantity(first["sigma_zy_top"], "kPa"), None, None,
        _quantity(first["sigma_zg_top"], "kPa"), half_geostatic(first["sigma_zg_top"]),
        _quantity(first["modulus"], "MPa"),
    )]
    for layer in layers:
        result.append((
            f"ИГЭ-{layer['soil']}", _decimal(layer["z_bottom_m"]),
            _decimal(layer["bottom_m"]) - _decimal(layer["top_m"]),
            _decimal(layer["xi_bottom"]), _decimal(layer["alpha_bottom"]),
            _quantity(layer["sigma_zp_bottom"], "kPa"), _quantity(layer["sigma_zp"], "kPa"),
            _quantity(layer["sigma_zy_bottom"], "kPa"), _quantity(layer["sigma_zy_average"], "kPa"),
            _quantity(layer["stress_difference"], "kPa"), _quantity(layer["sigma_zg_bottom"], "kPa"),
            half_geostatic(layer["sigma_zg_bottom"]), _quantity(layer["modulus"], "MPa"),
        ))
    return result


def format_settlement_cell(value, column: int) -> str:
    """Use one display format in the interface and Word table."""
    if value is None:
        return "—"
    if column == 0:
        return str(value)
    return f"{_decimal(value):.{SETTLEMENT_TABLE_PLACES[column]}f}".replace(".", ",")
