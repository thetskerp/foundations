"""Weight bookkeeping for the user's comparative conditional-mass variant."""

from decimal import Decimal, InvalidOperation

from .hc import StressLayer
from .units import Quantity, UnitConversions, unit_weight_from_density


DEFAULT_CONCRETE_UNIT_WEIGHT = Decimal(25)


def concrete_unit_weight(settings: dict) -> Decimal:
    return _number(settings.get("pile_concrete_unit_weight_kn_m3", DEFAULT_CONCRETE_UNIT_WEIGHT),
                   "удельный вес бетона", positive=True)


def _number(value, name, *, positive=False):
    try:
        result = Decimal(str(value).strip().replace(",", "."))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"Для сравнительного варианта укажите {name}") from exc
    if not result.is_finite() or (positive and result <= 0):
        raise ValueError(f"Для сравнительного варианта {name} должен быть положительным конечным числом")
    return result


def _segments(layers: list[StressLayer], top, bottom, groundwater, area, concrete=None, water=None):
    current = top
    result = []
    while current < bottom:
        matches = [layer for layer in layers if layer.top_m <= current < layer.bottom_m]
        if len(matches) != 1:
            raise ValueError(f"Нет единственного грунтового слоя на глубине {current} м для расчёта веса")
        layer = matches[0]
        end = min(bottom, layer.bottom_m)
        if groundwater is not None and current < groundwater < end:
            end = groundwater
        submerged = groundwater is not None and current >= groundwater
        gamma = layer.gamma_below_water if submerged else layer.gamma_above_water
        if gamma is None:
            raise ValueError(f"Не задан удельный вес грунта №{layer.soil_number} ниже УГВ")
        gamma = _number(gamma.to("kN/m3").value, "удельный вес грунта", positive=True)
        h = end - current
        row = dict(soil_number=layer.soil_number, top_m=str(current), bottom_m=str(end),
                   thickness_m=str(h), submerged=submerged, area_m2=str(area),
                   soil_gamma_kn_m3=str(gamma), soil_weight_kn=str(area * h * gamma))
        if concrete is not None:
            gamma_concrete = concrete - water if submerged else concrete
            row.update(concrete_gamma_kn_m3=str(gamma_concrete),
                       concrete_weight_kn=str(area * h * gamma_concrete),
                       replacement_kn=str(area * h * (gamma_concrete - gamma)))
        result.append(row)
        current = end
    return result


def build_weight_breakdown(snapshot: dict, *, area_m2: Decimal, layers: list[StressLayer],
                           groundwater_m: Decimal | None, concrete_unit_weight_kn_m3: Decimal,
                           conversions: UnitConversions) -> dict:
    """Count original soil once, then replace the volumes occupied by concrete."""
    area = _number(area_m2, "условную площадь", positive=True)
    concrete = _number(concrete_unit_weight_kn_m3, "удельный вес бетона", positive=True)
    pile, cap = snapshot["pile"], snapshot["cap"]
    base = _number(pile["tip_depth_m"], "глубину острия", positive=True)
    head = _number(cap["depth_m"], "глубину ростверка", positive=True)
    length = _number(pile["length_m"], "длину сваи", positive=True)
    side = _number(pile["side_m"], "сечение сваи", positive=True)
    cap_width = _number(cap["width_m"], "ширину ростверка", positive=True)
    cap_length = _number(cap["length_m"], "длину ростверка", positive=True)
    thickness = _number(cap.get("thickness_m", ".5"), "толщину ростверка", positive=True)
    if thickness != Decimal(".5") or head < thickness or base != head + length:
        raise ValueError("Для сравнительного варианта нужны ростверк 0,5 м ниже поверхности и согласованные отметки сваи")
    coordinates = [(_number(row["x_m"], "x сваи"), _number(row["y_m"], "y сваи"))
                   for row in snapshot["layout"]]
    if not coordinates or len(set(coordinates)) != len(coordinates):
        raise ValueError("Для расчёта веса нужны неповторяющиеся координаты свай")
    ordered = sorted(layers, key=lambda layer: layer.top_m)
    previous = Decimal(0)
    for layer in ordered:
        if layer.top_m != previous or layer.bottom_m <= layer.top_m:
            raise ValueError("Для расчёта веса нужен непрерывный разрез без наложений и повторов слоёв")
        previous = layer.bottom_m
    if previous < base:
        raise ValueError("Геология не покрывает условный массив до острия")
    if groundwater_m is not None and (not groundwater_m.is_finite() or groundwater_m < 0):
        raise ValueError("Некорректная глубина УГВ для расчёта веса")
    water = unit_weight_from_density(Quantity.of(1, "g/cm3"), conversions=conversions).value
    soil_segments = _segments(ordered, Decimal(0), base, groundwater_m, area)
    pile_area = len(coordinates) * side ** 2
    pile_segments = _segments(ordered, head, base, groundwater_m, pile_area, concrete, water)
    for row in pile_segments:
        row.update(count=len(coordinates), single_area_m2=str(side ** 2))
    cap_segments = _segments(ordered, head - thickness, head, groundwater_m,
                             cap_width * cap_length, concrete, water)
    sigma_base = sum((Decimal(row["thickness_m"]) * Decimal(row["soil_gamma_kn_m3"])
                      for row in soil_segments), Decimal(0))
    soil_weight = area * sigma_base
    pile_replacement = sum((Decimal(row["replacement_kn"]) for row in pile_segments), Decimal(0))
    cap_replacement = sum((Decimal(row["replacement_kn"]) for row in cap_segments), Decimal(0))
    total_weight = soil_weight + pile_replacement + cap_replacement
    load = _number(snapshot["loads"][0]["N_kn"], "нагрузку N", positive=True)
    full_pressure = (load + total_weight) / area
    net_pressure = full_pressure - sigma_base
    return {
        "concrete_unit_weight_kn_m3": str(concrete), "water_unit_weight_kn_m3": str(water),
        "soil_weight_kn": str(soil_weight), "pile_replacement_kn": str(pile_replacement),
        "cap_replacement_kn": str(cap_replacement), "total_weight_kn": str(total_weight),
        "sigma_zg_base_kpa": str(sigma_base), "full_pressure_kpa": str(full_pressure),
        "net_pressure_kpa": str(net_pressure),
        "soil_segments": soil_segments, "pile_segments": pile_segments, "cap_segments": cap_segments,
    }
