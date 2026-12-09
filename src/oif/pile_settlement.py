"""Осадка малого куста по СП 24, приложению Е, и СП 22, п. 5.6.31.

Приложение Е (Изменение № 2) задаёт условный фундамент для малой группы
висячих свай длиной до 14 м. Формула (Е.5) относится только к ленточному
ростверку; для куста ниже используется послойное суммирование СП 22.
"""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from math import radians, tan

from .domain import FoundationKind
from .hc import StressLayer, geostatic_stress
from .settlement import SettlementInputError, SettlementSoilLayer, calculate_settlement
from .standards.alpha import ROWS, AlphaSelectionError, alpha
from .units import Quantity

SOURCE = (
    "СП 24.13330.2021, Изменение № 2, приложение Е, Е.1–Е.4; "
    "СП 22.13330.2016, п. 5.6.31–5.6.35, табл. 5.8"
)


class PileSettlementInputError(ValueError):
    """Вход вне проверенной области расчёта или неполный."""


def _number(value: Decimal | str | int | float, name: str) -> Decimal:
    if isinstance(value, bool):
        raise PileSettlementInputError(f"{name}: требуется конечное число")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise PileSettlementInputError(f"{name}: требуется конечное число") from exc
    if not result.is_finite():
        raise PileSettlementInputError(f"{name}: требуется конечное число")
    return result


@dataclass(frozen=True)
class PileSettlementSoilLayer:
    """Геология; ниже УГВ задаётся эффективный γ′ с учётом порового давления."""

    soil_number: int
    top_m: Decimal
    bottom_m: Decimal
    phi_ii_deg: Decimal
    modulus_kpa: Decimal
    unit_weight_kn_m3: Decimal
    unit_weight_below_water_kn_m3: Decimal | None = None


@dataclass(frozen=True)
class PileGroupSettlementResult:
    pile_count: int
    pile_length_m: Decimal
    pile_tip_depth_m: Decimal
    phi_ii_mean_deg: Decimal
    spread_each_side_m: Decimal
    equivalent_width_m: Decimal
    equivalent_length_m: Decimal
    equivalent_area_m2: Decimal
    external_pressure_ii_kpa: Decimal
    gross_pressure_ii_kpa: Decimal | None
    resistance_ii_kpa: Decimal | None
    resistance_ok: bool | None
    compression_depth_m: Decimal
    compression_boundary_stress_kpa: Decimal
    settlement_m: Decimal
    elementary_layers: tuple[dict, ...]
    excavation_width_m: Decimal | None = None
    excavation_length_m: Decimal | None = None
    excavation_depth_m: Decimal = Decimal(0)
    excavated_stress_0_kpa: Decimal = Decimal(0)
    source: str = SOURCE

    def as_dict(self) -> dict:
        """JSON-снимок без Decimal и предметных объектов проекта."""
        return {
            key: ([{k: str(v) if isinstance(v, Decimal) else v for k, v in row.items()}
                   for row in value] if key == "elementary_layers"
                  else str(value) if isinstance(value, Decimal) else value)
            for key, value in vars(self).items()
        }


def _regular_grid(positions: list[tuple[Decimal, Decimal]]) -> tuple[Decimal, Decimal]:
    if not 2 <= len(positions) <= 6 or len(set(positions)) != len(positions):
        raise PileSettlementInputError("Нужны 2–6 различных осей свай")
    xs = sorted({point[0] for point in positions})
    ys = sorted({point[1] for point in positions})
    if len(xs) * len(ys) != len(positions):
        raise PileSettlementInputError("Формулы Е.3–Е.4 требуют полной прямоугольной сетки")
    for axis in (xs, ys):
        steps = [right - left for left, right in zip(axis, axis[1:])]
        if steps and (steps[0] <= 0 or any(step != steps[0] for step in steps)):
            raise PileSettlementInputError("Расстояния между осями в каждом направлении должны быть равны")
    return xs[-1] - xs[0], ys[-1] - ys[0]


def _compression_depth_10_kpa(
    *, width: Decimal, length: Decimal, pressure: Decimal, grid_step: Decimal,
) -> Decimal:
    """Первая граница σzp≤10 кПа, без экстраполяции таблицы 5.8."""
    max_depth = ROWS[-1][0] * width / 2
    candidates = {row[0] * width / 2 for row in ROWS}
    depth = Decimal(0)
    while depth < max_depth:
        depth = min(max_depth, depth + grid_step)
        candidates.add(depth)
    previous_depth = previous_stress = None
    for depth in sorted(candidates):
        stress = alpha(2 * depth / width, FoundationKind.PAD, eta=length / width) * pressure
        if stress <= 10:
            if previous_depth is None:
                raise PileSettlementInputError("σzp≤10 кПа уже на уровне острия; Hc=0")
            return (previous_depth + (depth - previous_depth) * (previous_stress - 10)
                    / (previous_stress - stress))
        previous_depth, previous_stress = depth, stress
    raise PileSettlementInputError("σzp не достигло 10 кПа в таблице 5.8 (ξ≤12); экстраполяция запрещена")


def calculate_pile_group_settlement(
    *,
    pile_positions_m: list[tuple[Decimal | str | int | float, Decimal | str | int | float]],
    pile_side_m: Decimal | str | int | float,
    pile_length_m: Decimal | str | int | float,
    cap_base_depth_m: Decimal | str | int | float,
    soils: list[PileSettlementSoilLayer],
    external_load_ii_kn: Decimal | str | int | float,
    equivalent_soil_weight_ii_kn: Decimal | str | int | float | None = None,
    resistance_ii_kpa: Decimal | str | int | float | None = None,
    excavation_width_m: Decimal | str | int | float | None = None,
    excavation_length_m: Decimal | str | int | float | None = None,
    excavation_depth_m: Decimal | str | int | float | None = None,
    groundwater_depth_m: Decimal | str | int | float | None = None,
    grid_step_m: Decimal | str | int | float = Decimal("0.1"),
) -> PileGroupSettlementResult:
    """Рассчитать осадку прямоугольного куста 2–6 вертикальных висячих свай.

    `pile_length_m` отсчитывается от подошвы ростверка. `external_load_ii_kn`
    включает сооружение, фактический ростверк и постоянные нагрузки, но не
    фиктивный вес грунта внутри условного фундамента. Последний можно задать
    вместе с R для дополнительного индикатора давления на условной подошве.
    Расчёт дополнительных напряжений использует внешнюю нагрузку. Для
    заглублённого ростверка размеры и глубина выемки задаются явно; второе
    слагаемое (5.16) опускается только для котлована глубиной менее 5 м.
    Пятно выемки считается прямоугольным и соосным условному фундаменту.
    Нормативные характеристики грунта здесь не оцениваются автоматически.
    Удельный вес ниже УГВ задаётся эффективным (взвешенным), а не как γsat.
    """
    side = _number(pile_side_m, "Сторона/диаметр сваи")
    length = _number(pile_length_m, "Длина сваи")
    cap_depth = _number(cap_base_depth_m, "Глубина подошвы ростверка")
    external_load = _number(external_load_ii_kn, "Нагрузка II группы")
    soil_weight = (None if equivalent_soil_weight_ii_kn is None else
                   _number(equivalent_soil_weight_ii_kn, "Вес грунта условного фундамента"))
    resistance = (None if resistance_ii_kpa is None else
                  _number(resistance_ii_kpa, "Расчётное сопротивление"))
    grid_step = _number(grid_step_m, "Шаг поиска Hc")
    groundwater = (None if groundwater_depth_m is None
                   else _number(groundwater_depth_m, "Уровень грунтовых вод"))
    if side <= 0 or not 0 < length <= 12 or cap_depth < 0:
        raise PileSettlementInputError("Требуются положительное сечение, длина ≤12 м и глубина ≥0")
    if (external_load <= 0 or (soil_weight is not None and soil_weight < 0) or
            (resistance is not None and resistance <= 0) or grid_step <= 0):
        raise PileSettlementInputError("Нагрузки, сопротивление и шаг Hc заданы неверно")
    if groundwater is not None and groundwater < 0:
        raise PileSettlementInputError("Уровень грунтовых вод не может быть выше поверхности")
    positions = [(_number(x, "Координата x"), _number(y, "Координата y"))
                 for x, y in pile_positions_m]
    span_x, span_y = _regular_grid(positions)
    if cap_depth > 0:
        if None in (excavation_width_m, excavation_length_m, excavation_depth_m):
            raise PileSettlementInputError("Для заглублённого ростверка нужны размеры и глубина котлована")
        excavation_width = _number(excavation_width_m, "Ширина котлована")
        excavation_length = _number(excavation_length_m, "Длина котлована")
        excavation_depth = _number(excavation_depth_m, "Глубина котлована")
        if not 0 < excavation_depth <= cap_depth or excavation_depth >= 5:
            raise PileSettlementInputError("Для формулы (5.16) без Ee требуется котлован глубиной 0–5 м не ниже подошвы ростверка")
        if excavation_width <= 0 or excavation_length <= 0:
            raise PileSettlementInputError("Размеры котлована должны быть положительными")
        if excavation_width > excavation_length:
            excavation_width, excavation_length = excavation_length, excavation_width
        if (excavation_width < min(span_x, span_y) + side
                or excavation_length < max(span_x, span_y) + side):
            raise PileSettlementInputError("Пятно выемки должно покрывать оси и сечения свай")
    else:
        if any(value is not None for value in (excavation_width_m, excavation_length_m, excavation_depth_m)):
            raise PileSettlementInputError("Котлован задан при незаглублённом ростверке")
        excavation_width = excavation_length = None
        excavation_depth = Decimal(0)
    tip_depth = cap_depth + length
    if not soils:
        raise PileSettlementInputError("Требуется разрез грунтов")
    ordered = sorted(soils, key=lambda layer: _number(layer.top_m, "Кровля слоя"))
    stress_layers: list[StressLayer] = []
    settlement_layers: list[SettlementSoilLayer] = []
    previous_bottom = Decimal(0)
    weighted_phi = Decimal(0)
    for layer in ordered:
        top = _number(layer.top_m, "Кровля слоя")
        bottom = _number(layer.bottom_m, "Подошва слоя")
        phi = _number(layer.phi_ii_deg, "Угол трения II")
        modulus = _number(layer.modulus_kpa, "Модуль деформации")
        gamma = _number(layer.unit_weight_kn_m3, "Удельный вес")
        gamma_water = (None if layer.unit_weight_below_water_kn_m3 is None else
                       _number(layer.unit_weight_below_water_kn_m3, "Удельный вес ниже УГВ"))
        if top != previous_bottom or bottom <= top or not 0 <= phi < 90 or modulus <= 0 or gamma <= 0:
            raise PileSettlementInputError("Слои должны непрерывно покрывать разрез и иметь корректные φII, E, γ")
        if groundwater is not None and bottom > groundwater and gamma_water is None:
            raise PileSettlementInputError(f"Для грунта №{layer.soil_number} нужен вес ниже УГВ")
        if gamma_water is not None and gamma_water <= 0:
            raise PileSettlementInputError("Удельный вес ниже УГВ должен быть положительным")
        overlap = max(Decimal(0), min(bottom, tip_depth) - max(top, cap_depth))
        weighted_phi += phi.copy_abs() * overlap
        stress_layers.append(StressLayer(
            layer.soil_number, top, bottom, Quantity(gamma, "kN/m3"),
            None if gamma_water is None else Quantity(gamma_water, "kN/m3"),
            Quantity(modulus, "kPa"),
        ))
        settlement_layers.append(SettlementSoilLayer(
            layer.soil_number, top, bottom, Quantity(modulus, "kPa"),
        ))
        previous_bottom = bottom
    if previous_bottom <= tip_depth:
        raise PileSettlementInputError("Геология должна продолжаться ниже острия сваи")
    phi_mean = weighted_phi / length
    spread = length * Decimal(str(tan(radians(float(phi_mean / 4)))))
    width = span_x + side + 2 * spread
    plan_length = span_y + side + 2 * spread
    if width > plan_length:
        width, plan_length = plan_length, width
    area = width * plan_length
    external_pressure = external_load / area
    gross_pressure = ((external_load + soil_weight) / area if soil_weight is not None else None)
    resistance_ok = (gross_pressure <= resistance if gross_pressure is not None and resistance is not None else None)
    sigma_zg_0 = geostatic_stress(Quantity(tip_depth, "m"), stress_layers, groundwater).to("kPa").value
    if external_pressure <= sigma_zg_0:
        raise PileSettlementInputError("p≤σzg,0: для формулы (5.19) нужен модуль вторичного нагружения Ee")
    excavated_stress = (geostatic_stress(Quantity(excavation_depth, "m"), stress_layers, groundwater).to("kPa").value
                        if excavation_depth else Decimal(0))

    def unloading_stress_at(depth: Quantity) -> Quantity:
        z = depth.to("m").value - excavation_depth
        xi = 2 * z / excavation_width
        return Quantity(alpha(xi, FoundationKind.PAD, eta=excavation_length / excavation_width)
                        * excavated_stress, "kPa")

    def geostatic_at(depth: Quantity) -> Quantity:
        return geostatic_stress(depth, stress_layers, groundwater)
    if grid_step > Decimal("0.4") * width:
        raise PileSettlementInputError("Шаг поиска Hc должен быть не больше 0,4b")
    try:
        h_c = _compression_depth_10_kpa(
            width=width, length=plan_length, pressure=external_pressure,
            grid_step=grid_step,
        )
        boundary_stress = alpha(2 * h_c / width, FoundationKind.PAD,
                                eta=plan_length / width) * external_pressure
        settlement = calculate_settlement(
            kind=FoundationKind.PAD,
            width=Quantity(width, "m"), length=Quantity(plan_length, "m"),
            pressure=Quantity(external_pressure, "kPa"),
            base_depth=Quantity(tip_depth, "m"), h_c=Quantity(h_c, "m"),
            soils=settlement_layers, groundwater_m=groundwater,
            geostatic_stress_at=geostatic_at,
            unloading_stress_at=unloading_stress_at if excavation_depth else None,
        )
    except (SettlementInputError, AlphaSelectionError) as exc:
        raise PileSettlementInputError(str(exc)) from exc
    elementary = tuple({
        "soil_number": row.soil_number,
        "top_m": row.top_m,
        "bottom_m": row.bottom_m,
        "sigma_zp_kpa": row.sigma_zp.value,
        "sigma_zy_kpa": row.sigma_zy_average.value if excavation_depth else Decimal(0),
        "net_stress_kpa": row.stress_difference.value if excavation_depth else row.sigma_zp.value,
        "modulus_kpa": row.modulus.value,
        "settlement_m": row.settlement.value,
    } for row in settlement.layers)
    return PileGroupSettlementResult(
        len(positions), length, tip_depth, phi_mean, spread, width, plan_length,
        area, external_pressure, gross_pressure, resistance, resistance_ok,
        h_c, boundary_stress, settlement.total.value, elementary,
        excavation_width, excavation_length, excavation_depth, excavated_stress,
    )
