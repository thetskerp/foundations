"""Послойная осадка для заданной Hc.

Активный расчёт мелкого заложения использует разность средних напряжений
по исходному Excel. Свайный расчёт использует σzp по лекции № 5.
Автоматический поиск Hc находится в hc.py.
"""

from dataclasses import dataclass
from decimal import Decimal
from collections.abc import Callable

from .domain import FoundationKind
from .standards.alpha import alpha
from .units import Quantity, UnitConversions

SOURCE = "Лекция 005 «Расчёт осадок фундаментов энергообъектов», PDF с. 4–6"
EXCEL_SOURCE = "Расчет (3).xlsx, листы «Фундамент 1–3»: σzp=αp, σzy=α·σzg(z), Δs=0,8(σzp ср−σzy ср)h/E"


class SettlementInputError(ValueError):
    pass


def elementary_grid(*, base_m: Decimal, end_m: Decimal, step_m: Decimal,
                    layers: list, groundwater_m: Decimal | None = None, clip_end: bool = True):
    """Split from the base by step, geology and groundwater, in that order."""
    if any(not value.is_finite() for value in (base_m, end_m, step_m)):
        raise SettlementInputError("Глубины и шаг элементарных слоёв должны быть конечными")
    if groundwater_m is not None and (not groundwater_m.is_finite() or groundwater_m < 0):
        raise SettlementInputError("Некорректная глубина УГВ")
    if step_m <= 0 or end_m <= base_m:
        raise SettlementInputError("Некорректный диапазон или шаг элементарных слоёв")
    if any(not layer.top_m.is_finite() or not layer.bottom_m.is_finite()
           or layer.bottom_m <= layer.top_m for layer in layers):
        raise SettlementInputError("Некорректные границы геологического слоя")
    ordered = sorted(layers, key=lambda item: item.top_m)
    if any(right.top_m < left.bottom_m for left, right in zip(ordered, ordered[1:])):
        raise SettlementInputError("В геологическом разрезе есть пересечение слоёв")
    current = base_m
    while current < end_m:
        matches = [layer for layer in ordered if layer.top_m <= current < layer.bottom_m]
        if len(matches) != 1:
            raise SettlementInputError(f"Нет единственного ИГЭ на глубине {current} м")
        layer = matches[0]
        bottom = min(layer.bottom_m, current + step_m)
        if groundwater_m is not None and current < groundwater_m < bottom:
            bottom = groundwater_m
        if bottom > end_m:
            if not clip_end:
                return
            bottom = end_m
        if bottom <= current:
            raise SettlementInputError("Нулевой элементарный слой")
        yield layer, current, bottom
        current = bottom


@dataclass(frozen=True)
class SettlementSoilLayer:
    soil_number: int
    top_m: Decimal
    bottom_m: Decimal
    modulus: Quantity | None


@dataclass(frozen=True)
class ElementaryLayer:
    soil_number: int
    top_m: Decimal
    bottom_m: Decimal
    midpoint_m: Decimal
    xi: Decimal
    alpha_value: Decimal
    sigma_zp: Quantity
    modulus: Quantity | None
    settlement: Quantity | None
    z_top_m: Decimal
    z_bottom_m: Decimal
    xi_top: Decimal
    xi_bottom: Decimal
    alpha_top: Decimal
    alpha_bottom: Decimal
    sigma_zp_top: Quantity
    sigma_zp_bottom: Quantity
    sigma_zg_top: Quantity | None
    sigma_zg_bottom: Quantity | None
    sigma_zy_top: Quantity | None
    sigma_zy_bottom: Quantity | None
    sigma_zy_average: Quantity | None
    stress_difference: Quantity | None


@dataclass(frozen=True)
class SettlementResult:
    total: Quantity | None
    layers: tuple[ElementaryLayer, ...]
    source: str = SOURCE

    def as_snapshot(self) -> dict:
        def q(value):
            return value.as_dict() if value is not None else None

        accepted = self.total is not None and self.total.value >= 0
        return {
            "source": self.source,
            "status": "calculated" if accepted else "not_calculated",
            "total": q(self.total) if accepted else None,
            "raw_total": q(self.total),
            "reason": ("Формула Excel дала отрицательную алгебраическую сумму; она не принята как осадка"
                       if self.total is not None and self.total.value < 0 else ""),
            "layers": [{
                "soil": x.soil_number,
                "top_m": str(x.top_m), "bottom_m": str(x.bottom_m),
                "z_top_m": str(x.z_top_m), "z_bottom_m": str(x.z_bottom_m),
                "xi_top": str(x.xi_top), "xi_bottom": str(x.xi_bottom),
                "alpha_top": str(x.alpha_top), "alpha_bottom": str(x.alpha_bottom),
                "alpha": str(x.alpha_value),
                "sigma_zp_top": q(x.sigma_zp_top), "sigma_zp_bottom": q(x.sigma_zp_bottom),
                "sigma_zp": q(x.sigma_zp),
                "sigma_zg_top": q(x.sigma_zg_top), "sigma_zg_bottom": q(x.sigma_zg_bottom),
                "sigma_zy_top": q(x.sigma_zy_top), "sigma_zy_bottom": q(x.sigma_zy_bottom),
                "sigma_zy_average": q(x.sigma_zy_average), "stress_difference": q(x.stress_difference),
                "modulus": q(x.modulus), "settlement": q(x.settlement),
            } for x in self.layers],
        }


def calculate_settlement(*, kind: FoundationKind, width: Quantity, length: Quantity | None, pressure: Quantity, base_depth: Quantity, h_c: Quantity, soils: list[SettlementSoilLayer], groundwater_m: Decimal | None = None, step_fraction: Decimal = Decimal("0.4"), geostatic_stress_at: Callable[[Quantity], Quantity] | None = None, unloading_stress_at: Callable[[Quantity], Quantity] | None = None, use_stress_difference: bool = False, compute_unloading_stress: bool = True, diagnostic_only: bool = False, allow_missing_modulus: bool = False, conversions: UnitConversions | None = None) -> SettlementResult:
    b = width.to("m").value
    base = base_depth.to("m").value
    hc = h_c.to("m").value
    p = pressure.to("kPa").value
    if not isinstance(compute_unloading_stress, bool) or not isinstance(use_stress_difference, bool):
        raise SettlementInputError("Флаги расчёта разгрузки и разности напряжений должны быть логическими")
    if not compute_unloading_stress and (use_stress_difference or unloading_stress_at is not None):
        raise SettlementInputError("При отключённом расчёте разгрузки нельзя задавать σzy или использовать разность напряжений")
    if use_stress_difference and geostatic_stress_at is None and unloading_stress_at is None:
        raise SettlementInputError("Для формулы Excel нужны напряжения σzy на границах слоя")
    if (not step_fraction.is_finite() or b <= 0 or base < 0 or hc <= 0 or p <= 0
            or step_fraction <= 0 or step_fraction > Decimal("0.4")):
        raise SettlementInputError("Некорректные размеры, давление или шаг слоёв")
    if kind == FoundationKind.PAD:
        if length is None:
            raise SettlementInputError("Для столбчатого фундамента требуется длина")
        l = length.to("m").value
        if l < b:
            raise SettlementInputError("Для таблицы α требуется l≥b")
        eta = l / b
    else:
        eta = None
    if 2 * hc / b > 12:
        raise SettlementInputError("Нижняя граница вне таблицы α: ξ>12")
    end = base + hc
    generated = []
    max_step = step_fraction * b
    for layer, current, next_boundary in elementary_grid(
            base_m=base, end_m=end, step_m=max_step, layers=soils, groundwater_m=groundwater_m):
        modulus = None if layer.modulus is None else layer.modulus.to("kPa", conversions).value
        if modulus is None and not (diagnostic_only or allow_missing_modulus):
            raise SettlementInputError(f"Для грунта №{layer.soil_number} отсутствует E")
        if modulus is not None and modulus <= 0:
            raise SettlementInputError("Модуль деформации должен быть положительным")
        midpoint = (current + next_boundary) / 2
        z = midpoint - base
        xi = 2 * z / b
        xi_top = 2 * (current - base) / b
        xi_bottom = 2 * (next_boundary - base) / b
        alpha_top = alpha(xi_top, kind, eta=eta)
        alpha_bottom = alpha(xi_bottom, kind, eta=eta)
        # Лекция № 5 задаёт среднее дополнительное напряжение
        # по значениям на кровле и подошве элементарного слоя.
        a = (alpha_top + alpha_bottom) / 2
        sigma_top = alpha_top * p
        sigma_bottom = alpha_bottom * p
        sigma = (sigma_top + sigma_bottom) / 2
        sigma_zg_top = sigma_zg_bottom = None
        sigma_zy_top = sigma_zy_bottom = sigma_zy_average = difference = None
        if geostatic_stress_at is not None:
            sigma_zg_top = geostatic_stress_at(Quantity(current, "m")).to("kPa")
            sigma_zg_bottom = geostatic_stress_at(Quantity(next_boundary, "m")).to("kPa")
        if compute_unloading_stress and unloading_stress_at is not None:
            sigma_zy_top = unloading_stress_at(Quantity(current, "m")).to("kPa")
            sigma_zy_bottom = unloading_stress_at(Quantity(next_boundary, "m")).to("kPa")
        elif compute_unloading_stress and geostatic_stress_at is not None:
            sigma_zy_top = Quantity(alpha_top * sigma_zg_top.value, "kPa")
            sigma_zy_bottom = Quantity(alpha_bottom * sigma_zg_bottom.value, "kPa")
        if sigma_zy_top is not None and sigma_zy_bottom is not None:
            sigma_zy_average = Quantity((sigma_zy_top.value + sigma_zy_bottom.value) / 2, "kPa")
            difference = Quantity(sigma - sigma_zy_average.value, "kPa")
        stress_for_settlement = difference.value if use_stress_difference or unloading_stress_at is not None else sigma
        delta_s = (None if diagnostic_only or modulus is None else
                   Quantity(Decimal("0.8") * stress_for_settlement * (next_boundary - current) / modulus, "m"))
        generated.append(ElementaryLayer(
            layer.soil_number, current, next_boundary, midpoint, xi, a,
            Quantity(sigma, "kPa"), layer.modulus, delta_s,
            current - base, next_boundary - base, xi_top, xi_bottom, alpha_top, alpha_bottom,
            Quantity(sigma_top, "kPa"), Quantity(sigma_bottom, "kPa"),
            sigma_zg_top, sigma_zg_bottom, sigma_zy_top, sigma_zy_bottom,
            sigma_zy_average, difference,
        ))
    total = (None if diagnostic_only or any(entry.settlement is None for entry in generated) else
             Quantity(sum((entry.settlement.value for entry in generated), Decimal(0)), "m"))
    return SettlementResult(total,
                            tuple(generated), EXCEL_SOURCE if use_stress_difference else SOURCE)
