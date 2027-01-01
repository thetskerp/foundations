"""Проверка среднего давления под условной подошвой по учебной схеме ПЗ."""

from decimal import Decimal, InvalidOperation

from .hc import StressLayer, geostatic_stress
from .standards.resistance import ResistanceInputs, basement_reduced_depth, m_coefficients, resistance
from .standards.working_conditions import select_working_conditions
from .units import Quantity, unit_weight_from_density

METHOD = "conditional-base-sp22-pz-v1"
SOURCE = "ПЗ, раздел 4; СП 22.13330.2016, формулы (5.7), (5.8), п. 5.6.10, таблицы 5.4 и 5.5"


def _number(value, name):
    try:
        value = Decimal(str(value).strip().replace(",", "."))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"Для R условной подошвы укажите {name}") from exc
    if not value.is_finite():
        raise ValueError(f"Для R условной подошвы {name} должно быть конечным числом")
    return value


def build_conditional_resistance(project, catalog, snapshot):
    result = {"method": METHOD, "status": "not_calculated", "reason": "", "source": SOURCE,
              "R": None, "pressure": None, "parameters": [], "formulas": {}}
    try:
        _populate(project, catalog, snapshot, result)
    except (ValueError, KeyError, TypeError, ArithmeticError, StopIteration) as exc:
        result["reason"] = str(exc) or "Недостаточно данных для R условной подошвы"
    return result


def _populate(project, catalog, snapshot, result):
    geometry = (snapshot.get("settlement_table") or {}).get("geometry") or {}
    b = _number(geometry.get("width_m"), "ширину условной подошвы")
    depth = _number(geometry.get("base_depth_m"), "глубину условной подошвы")
    pressure = _number(geometry.get("pressure_kpa"), "среднее давление")
    if b <= 0 or depth <= 0:
        raise ValueError("Для R условной подошвы нужны положительные b и D")
    settings = project.calculation_settings
    if project.groundwater_m is not None and settings.get("water_absent"):
        raise ValueError("Одновременно заданы УГВ и его отсутствие")
    if project.groundwater_m is None and not settings.get("water_absent"):
        raise ValueError("Укажите УГВ или подтвердите его отсутствие")
    averaging = b / 2 if b < 10 else Decimal(4) + b / 10
    bottom = depth + averaging
    layers, base_soil, base_number = [], None, None
    cursor = Decimal(0)
    for layer in sorted(project.layers, key=lambda x: x.top_m):
        if cursor >= bottom:
            break
        if layer.top_m != cursor or layer.bottom_m <= layer.top_m:
            raise ValueError("Для R нужен непрерывный разрез от поверхности до D + z осреднения")
        number = settings.get("technogenic_replacement_soil_number", 0) if layer.soil_number == -1 else layer.soil_number
        record = catalog.get("soil", str(number))
        if record is None:
            raise ValueError(f"Грунт №{number} отсутствует в справочнике")
        soil = record["data"]
        rho = _number(soil.get("rho_ii_g_cm3"), f"ρII грунта №{number}")
        if rho <= 0:
            raise ValueError("Плотность грунта должна быть положительной")
        gamma = unit_weight_from_density(Quantity(rho, "g/cm3"), conversions=project.unit_conversions)
        submerged = None
        if project.groundwater_m is not None and min(layer.bottom_m, bottom) > project.groundwater_m:
            rho_s = _number(soil.get("rho_s_g_cm3"), f"ρs грунта №{number}")
            water = _number(soil.get("w"), f"W грунта №{number}")
            e = rho_s * (1 + water) / rho - 1
            if rho_s <= 1 or water < 0 or e <= 0:
                raise ValueError(f"Некорректные данные для взвешивания грунта №{number}")
            factor = project.unit_conversions.g_cm3_to_kg_m3 * project.unit_conversions.gravity_m_s2 / 1000
            submerged = Quantity((rho_s - 1) * factor / (1 + e), "kN/m3")
        layers.append(StressLayer(int(number), layer.top_m, layer.bottom_m, gamma, submerged))
        if layer.top_m <= depth < layer.bottom_m:
            base_soil, base_number = soil, number
        cursor = layer.bottom_m
    if cursor < bottom or base_soil is None:
        raise ValueError(f"Разрез должен покрывать осреднение ниже условной подошвы до {bottom} м")
    if base_soil.get("material_class") == "rock":
        raise ValueError("Формула (5.7) не применяется к скальному грунту под условной подошвой")
    phi = _number(base_soil.get("phi_ii_deg"), "φII под условной подошвой")
    cohesion = _number(base_soil.get("c_ii_kpa"), "cII под условной подошвой")
    wl, wp = base_soil.get("wl"), base_soil.get("wp")
    il = None
    if wl is not None and wp is not None:
        denominator = _number(wl, "WL") - _number(wp, "WP")
        if denominator <= 0:
            raise ValueError("Для IL требуется WL > WP")
        il = (_number(base_soil.get("w"), "W") - _number(wp, "WP")) / denominator
    moisture = settings.get("moisture")
    name = str(base_soil.get("name", ""))
    if "пылеват" in name.lower() and "пес" in name.lower():
        if project.groundwater_m is not None and depth >= project.groundwater_m:
            moisture = "saturated"
        elif moisture is None:
            rho_s = _number(base_soil.get("rho_s_g_cm3"), "ρs песка")
            water = _number(base_soil.get("w"), "W песка")
            e = rho_s * (1 + water) / _number(base_soil.get("rho_ii_g_cm3"), "ρII песка") - 1
            if e <= 0:
                raise ValueError("Для состояния песка нужен положительный e")
            sr = water * rho_s / e
            moisture = "low" if sr <= Decimal("0.5") else "wet" if sr <= Decimal("0.8") else "saturated"
    conditions = select_working_conditions(
        soil_name=name, liquidity_index=il, sand_moisture=moisture,
        rigid_scheme=bool(settings.get("rigid", False)),
        length_height_ratio=None if not settings.get("ratio") else _number(settings["ratio"], "L/H"),
        loose_sand=bool(settings.get("loose", False)))
    sigma = geostatic_stress(Quantity(depth, "m"), layers, project.groundwater_m).value
    gamma_above = sigma / depth
    gamma_below = (geostatic_stress(Quantity(bottom, "m"), layers, project.groundwater_m).value - sigma) / averaging
    hs, hcf, gamma_cf = None, None, None
    if project.basement_enabled:
        floor = _number(settings.get("basement_depth", project.basement_height_m), "глубину пола подвала")
        hcf = _number(settings.get("basement_hcf"), "толщину пола подвала")
        gamma_cf = _number(settings.get("basement_gamma_cf"), "удельный вес пола подвала")
        hs = depth - floor - hcf
        d1, db = basement_reduced_depth(base_depth=Quantity(depth, "m"), floor_depth=Quantity(floor, "m"),
                                       soil_height=Quantity(hs, "m"), floor_thickness=Quantity(hcf, "m"),
                                       floor_unit_weight=Quantity(gamma_cf, "kN/m3"), gamma_above=Quantity(gamma_above, "kN/m3"))
    else:
        d1, db = Quantity(depth, "m"), Quantity(Decimal(0), "m")
    k = Decimal(1) if settings.get("strength_tests", False) else Decimal("1.1")
    kz = Decimal(1) if b < 10 else Decimal(8) / b + Decimal("0.2")
    mg, mq, mc = m_coefficients(Quantity(phi, "deg"))
    r = resistance(ResistanceInputs(Quantity(phi, "deg"), Quantity(cohesion, "kPa"), Quantity(b, "m"),
                                   Quantity(gamma_below, "kN/m3"), Quantity(gamma_above, "kN/m3"), d1, db,
                                   conditions.gamma_c1, conditions.gamma_c2, k, kz))
    result.update(status="pass" if pressure <= r.value else "fail", R=r.as_dict(),
                  pressure=Quantity(pressure, "kPa").as_dict(), base_soil_number=int(base_number),
                  reason="Проверка среднего давления по схеме ПЗ; сопротивление острия сваи относится к Fd")
    units = {"bу": "м", "D": "м", "z осреднения": "м", "φII": "°", "cII": "кПа", "γII": "кН/м³",
             "γ′II": "кН/м³", "d1": "м", "db": "м", "hs": "м", "hcf": "м", "γcf": "кН/м³"}
    values = {"bу": b, "D": depth, "z осреднения": averaging, "φII": phi, "cII": cohesion,
              "γII": gamma_below, "γ′II": gamma_above, "d1": d1.value, "db": db.value,
              "γc1": conditions.gamma_c1, "γc2": conditions.gamma_c2, "k": k, "kz": kz,
              "Mγ": mg, "Mq": mq, "Mc": mc, "hs": hs, "hcf": hcf, "γcf": gamma_cf}
    result["parameters"] = [{"symbol": key, "value": str(value), "unit": units.get(key, "—")}
                            for key, value in values.items() if value is not None]
    result["formulas"] = {
        "general": "R=(γc1·γc2/k)[Mγ·kz·bу·γII+Mq·d1·γ′II+(Mq−1)·db·γ′II+Mc·cII]",
        "gamma_above": f"γ′II = σzg,0/D = {sigma}/{depth} = {gamma_above} кН/м³",
        "gamma_below": f"γII = (σzg(D+z)−σzg(D))/z = {gamma_below} кН/м³; z={averaging} м",
        "d1": (f"d1 = {hs}+{hcf}·{gamma_cf}/{gamma_above} = {d1.value} м" if hs is not None else f"d1 = D = {depth} м"),
        "R": f"R=({conditions.gamma_c1}·{conditions.gamma_c2}/{k})[{mg}·{kz}·{b}·{gamma_below}+{mq}·{d1.value}·{gamma_above}+({mq}−1)·{db.value}·{gamma_above}+{mc}·{cohesion}] = {r.value} кПа",
        "check": f"p={pressure} кПа {'≤' if pressure <= r.value else '>'} R={r.value} кПа",
    }
