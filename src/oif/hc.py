"""Определение Hc по выбранному профилю и явному правилу дискретизации."""

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from .domain import FoundationKind, Profile
from .standards.alpha import alpha
from .settlement import SettlementInputError, elementary_grid
from .units import Quantity


class HcError(ValueError):
    pass


class HcSearchMode(StrEnum):
    FIRST_GRID_POINT = "first_grid_point"
    LINEAR_CROSSING = "linear_crossing"


@dataclass(frozen=True)
class StressLayer:
    soil_number: int
    top_m: Decimal
    bottom_m: Decimal
    gamma_above_water: Quantity | None
    gamma_below_water: Quantity | None = None
    modulus: Quantity | None = None


@dataclass(frozen=True)
class HcPoint:
    z_below_base_m: Decimal
    sigma_zp_kpa: Decimal
    sigma_zg_kpa: Decimal
    ratio: Decimal


@dataclass(frozen=True)
class HcResult:
    depth: Quantity
    threshold: Decimal
    mode: HcSearchMode
    points: tuple[HcPoint, ...]
    source: str
    boundary_rule: str = "stress"

    def as_snapshot(self) -> dict:
        return {"depth": self.depth.as_dict(), "threshold": str(self.threshold),
                "boundary_rule": self.boundary_rule, "mode": self.mode.value, "source": self.source,
                "points": [{"z_m": str(p.z_below_base_m), "sigma_zp_kpa": str(p.sigma_zp_kpa),
                            "sigma_zg_kpa": str(p.sigma_zg_kpa)} for p in self.points]}


def _stress_at(absolute_depth: Decimal, layers: list[StressLayer], groundwater_m: Decimal | None) -> Decimal:
    if absolute_depth < 0:
        raise HcError("Отрицательная глубина")
    total = Decimal(0)
    if absolute_depth == 0:
        return total
    try:
        for layer, current, next_depth in elementary_grid(
                base_m=Decimal(0), end_m=absolute_depth, step_m=absolute_depth,
                layers=layers, groundwater_m=groundwater_m):
            below_water = groundwater_m is not None and current >= groundwater_m
            gamma = layer.gamma_below_water if below_water else layer.gamma_above_water
            if gamma is None:
                location = "ниже УГВ" if below_water else "выше УГВ"
                raise HcError(f"Не задан удельный вес {location} для грунта №{layer.soil_number}")
            value = gamma.to("kN/m3").value
            if value <= 0:
                raise HcError(f"Для грунта №{layer.soil_number} нужен положительный удельный вес")
            total += value * (next_depth - current)
    except SettlementInputError as exc:
        raise HcError(str(exc)) from exc
    return total


def geostatic_stress(absolute_depth: Quantity, layers: list[StressLayer], groundwater_m: Decimal | None) -> Quantity:
    """Эффективное вертикальное напряжение от веса слоёв, кПа."""
    return Quantity(_stress_at(absolute_depth.to("m").value, layers, groundwater_m), "kPa")


def _minimum_sp_hc(b: Decimal) -> Decimal:
    if b <= 10:
        return b / 2
    if b <= 60:
        return Decimal(4) + Decimal("0.1") * b
    return Decimal(10)


def find_hc(*, profile: Profile, mode: HcSearchMode, kind: FoundationKind, width: Quantity, length: Quantity | None, pressure: Quantity, base_depth: Quantity, layers: list[StressLayer], groundwater_m: Decimal | None, grid_step: Quantity, weak_layer_selected: bool = False) -> HcResult:
    # Legacy files may request interpolation. The calculation now always ends
    # at a complete elementary layer, as in the reference settlement table.
    mode = HcSearchMode.FIRST_GRID_POINT
    b = width.to("m").value
    base = base_depth.to("m").value
    p = pressure.to("kPa").value
    step = grid_step.to("m").value
    if b <= 0 or base < 0 or p <= 0 or step <= 0 or step > Decimal("0.4") * b:
        raise HcError("Некорректные входы или шаг больше 0,4b")
    if kind == FoundationKind.PAD:
        if length is None:
            raise HcError("Не задана длина подошвы")
        eta = length.to("m").value / b
        if eta < 1:
            raise HcError("Для таблицы α требуется l≥b")
    else:
        eta = None
    threshold = Decimal("0.2") if profile == Profile.LECTURE_HC_02 else Decimal("0.5")
    source = "Лекция № 5, PDF с. 4" if profile == Profile.LECTURE_HC_02 else "СП 22.13330.2016, п. 5.6.41"
    minimum = _minimum_sp_hc(b) if profile == Profile.SP_HC_05_LECTURE_SETTLEMENT else Decimal(0)
    max_depth = Decimal(6) * b  # ξ=2z/b не выходит за предел 12 таблицы 5.8.
    def candidates():
        yield Decimal(0)
        try:
            for _, _, bottom in elementary_grid(base_m=base, end_m=base + max_depth, step_m=step,
                                                layers=layers, groundwater_m=groundwater_m, clip_end=False):
                yield bottom - base
        except SettlementInputError as exc:
            raise HcError(str(exc)) from exc
    points: list[HcPoint] = []
    weak_bottom: Decimal | None = None
    for z in candidates():
        xi = 2 * z / b
        a = alpha(xi, kind, eta=eta)
        sigma_zp = a * p
        sigma_zg = _stress_at(base + z, layers, groundwater_m)
        ratio = sigma_zp / sigma_zg if sigma_zg > 0 else Decimal("Infinity")
        point = HcPoint(z, sigma_zp, sigma_zg, ratio)
        points.append(point)
        if weak_bottom is not None:
            if z >= weak_bottom or sigma_zp <= threshold * sigma_zg:
                rule = "weak_layer_bottom" if z >= weak_bottom else "stress"
                return HcResult(Quantity(z, "m"), threshold, mode, tuple(points), source, rule)
            continue
        if z >= minimum and sigma_zp <= threshold * sigma_zg:
            if profile != Profile.LECTURE_HC_02 and threshold == Decimal("0.5"):
                stiff = [layer for layer in layers if layer.top_m >= base
                         and layer.top_m - base <= z and layer.bottom_m - layer.top_m >= 3
                         and layer.modulus is not None and layer.modulus.to("MPa").value > 100]
                if stiff:
                    top = min(layer.top_m - base for layer in stiff)
                    return HcResult(Quantity(top, "m"), threshold, mode, tuple(points), source + "; кровля слоя E>100 МПа", "stiff_layer_top")
                absolute_boundary = base + z
                weak = [layer for layer in layers if layer.top_m <= absolute_boundary <= layer.bottom_m
                        and layer.modulus is not None and layer.modulus.to("MPa").value <= 7]
                if weak:
                    weak_bottom = max(layer.bottom_m - base for layer in weak)
                    threshold = Decimal("0.2")
                    source += "; слой E≤7 МПа: минимум из подошвы слоя и границы 0,2σzg"
                    if z >= weak_bottom or sigma_zp <= threshold * sigma_zg:
                        rule = "weak_layer_bottom" if z >= weak_bottom else "stress"
                        return HcResult(Quantity(z, "m"), threshold, mode, tuple(points), source, rule)
                    continue
            return HcResult(Quantity(z, "m"), threshold, mode, tuple(points), source)
    raise HcError("Условие Hc не достигнуто в пределах таблицы α; экстраполяция запрещена")
