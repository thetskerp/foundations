"""Параметры условного свайного фундамента для общей таблицы осадки."""

from decimal import Decimal, InvalidOperation
from math import radians, tan

from .catalog import Catalog
from .domain import FoundationKind, Project
from .hc import HcError, HcSearchMode, StressLayer, find_hc, geostatic_stress
from .pile_mass import build_weight_breakdown, concrete_unit_weight
from .settlement import SettlementSoilLayer, calculate_settlement, elementary_grid
from .soil_properties import SOURCE as SOIL_PROPERTIES_SOURCE
from .standards.alpha import ROWS, alpha
from .units import Quantity, unit_weight_from_density

MODE_LECTURE = "lecture5"
MODE_MASS = "mass_balance"
STRESS_MODES = (MODE_LECTURE, MODE_MASS)
STRESS_SOURCE = ("Лекция 005 «Расчёт осадок фундаментов энергообъектов», PDF с. 6: "
                 "σzp=α·N/Aу; s=0,8·Σ(σzp ср·h/E). Разгрузка котлована отдельно не рассматривается")
GEOMETRY_SOURCE = ("Лекция 008, PDF с. 32 и ПЗ, раздел 4: c=L·tg(φII,mt/4), bу=2c+a, Aу=bу·lу, p=N/Aу. "
                   "Осадка основания условного фундамента. ")
MASS_GEOMETRY_SOURCE = ("Геометрия по лекции 008, PDF с. 32 и ПЗ, раздел 4: "
                        "c=L·tg(φII,mt/4), bу=2c+a, Aу=bу·lу. ")
SOURCE = GEOMETRY_SOURCE + STRESS_SOURCE
METHOD = "conditional-lecture5-full-layers-v5"
METHOD_MASS = "conditional-mass-balance-full-layers-v1"
STRESS_LABELS = {MODE_LECTURE: "Лекция № 5", MODE_MASS: "Сравнительный вариант с весом условного массива"}
STRESS_SOURCES = {
    MODE_LECTURE: STRESS_SOURCE,
    MODE_MASS: ("Сравнительный вариант по заданным формулам: pfull=(N+Gусл)/Aусл; "
                "σzp=α·pfull, σzy=α·σzg,0, Δs=0,8·(σzp ср−σzy ср)·h/E; Hc по α·pnet. "
                "Фактическая разгрузка котлована и второе слагаемое с Eе не учитываются. "
                "Это не нормативный расчёт по СП 24: п. 7.4.9 исключает вес грунта из σzp"),
}


def settlement_mode(settings: dict) -> str:
    value = settings.get("pile_settlement_stress_mode", MODE_LECTURE)
    return value if value in STRESS_MODES else MODE_LECTURE


def settlement_method(mode: str) -> str:
    if mode not in STRESS_MODES:
        raise ValueError(f"Неизвестный режим напряжений свайного фундамента: {mode!r}")
    return METHOD_MASS if mode == MODE_MASS else METHOD


def stress_formulas(mode=MODE_LECTURE):
    settlement_method(mode)
    if mode == MODE_MASS:
        return {
            "pressure": "pfull = (N+Gусл)/Aусл; pnet = pfull−σzg,0",
            "soil_weight": "Gгрунта = Aусл·σzg,0",
            "pile_weight": "ΔGсвай = n·a²·Σ(γбетона,эфф−γгрунта,эфф)·h",
            "cap_weight": "ΔGростверка = Aростверка·Σ(γбетона,эфф−γгрунта,эфф)·h",
            "sigma_zp": "σzp,i = αᵢ·pfull",
            "sigma_zy": "σzy,i = αᵢ·σzg,0",
            "delta_s": "Δsᵢ = 0,8·(σzp,i ср − σzy,i ср)·hᵢ/Eᵢ",
            "total": "s = 0,8·Σ((σzp,i ср−σzy,i ср)·hᵢ/Eᵢ)",
            "hc": "Для Hc: σzp,Hc = α·pnet",
        }
    return {
        "sigma_zp": "σzp,i = αᵢ·N/Aусл",
        "delta_s": "Δsᵢ = 0,8·σzp,i ср·hᵢ/Eᵢ",
        "total": "s = 0,8·Σ(σzp,i ср·hᵢ/Eᵢ)",
    }


def _number(value, name):
    try:
        value = Decimal(str(value).strip().replace(",", "."))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"Для таблицы осадки укажите {name}") from exc
    if not value.is_finite():
        raise ValueError(f"Для таблицы осадки {name} должно быть конечным числом")
    return value


def _q(value, unit):
    return {"value": str(value), "unit": unit} if value is not None else None


def _submerged_gamma(data, rho, conversions):
    """γsb=(ρs−1)g/(1+e), e=ρs(1+W)/ρII−1; E is not involved."""
    rho_s = _number(data.get("rho_s_g_cm3"), "ρs ниже УГВ")
    water = _number(data.get("w"), "W ниже УГВ")
    if rho_s <= 1 or water < 0:
        raise ValueError("Для удельного веса ниже УГВ нужны ρs>1 и W≥0")
    void_ratio = rho_s * (1 + water) / rho - 1
    if void_ratio <= 0:
        raise ValueError("Для удельного веса ниже УГВ нужен положительный коэффициент пористости")
    factor = conversions.g_cm3_to_kg_m3 * conversions.gravity_m_s2 / 1000
    return Quantity((rho_s - 1) * factor / (1 + void_ratio), "kN/m3")


def build_pz_settlement_table(project: Project, catalog: Catalog, snapshot: dict) -> dict:
    mode = settlement_mode(project.calculation_settings)
    result = {"method": settlement_method(mode), "status": "not_calculated", "reason": "", "geometry": {}, "hc": None,
              "settlement": {"total": None, "raw_total": None, "layers": []},
              "source": (MASS_GEOMETRY_SOURCE if mode == MODE_MASS else GEOMETRY_SOURCE) + STRESS_SOURCES[mode],
              "stress_mode": mode, "formulas": stress_formulas(mode),
              "stress_source": STRESS_SOURCES[mode],
              "soil_properties_source": SOIL_PROPERTIES_SOURCE}
    try:
        _populate(project, catalog, snapshot, result)
    except (ValueError, KeyError, TypeError, ArithmeticError, StopIteration) as exc:
        result["status"] = "not_calculated"
        result["reason"] = str(exc) or "Недостаточно данных для таблицы условного фундамента"
    return result


def _populate(project, catalog, snapshot, result):
    pile, cap = snapshot["pile"], snapshot["cap"]
    side, length = _number(pile["side_m"], "сечение сваи"), _number(pile["length_m"], "длину сваи")
    head, base = _number(cap["depth_m"], "глубину ростверка"), _number(pile["tip_depth_m"], "глубину острия")
    load = _number(snapshot["loads"][0]["N_kn"], "N")
    if min(side, length, load) <= 0 or base <= head:
        raise ValueError("Некорректные размеры или нагрузка условного фундамента")
    groundwater = project.groundwater_m
    if groundwater is not None and project.calculation_settings.get("water_absent"):
        raise ValueError("Одновременно заданы УГВ и его отсутствие; уточните исходные данные")
    if groundwater is None and not project.calculation_settings.get("water_absent"):
        raise ValueError("Для таблицы осадки укажите УГВ или подтвердите его отсутствие")
    stress_layers, soils = [], []
    weighted_phi = Decimal(0)
    traversed = Decimal(0)
    previous_bottom = Decimal(0)
    for layer in sorted(project.layers, key=lambda x: x.top_m):
        if layer.top_m != previous_bottom or layer.bottom_m <= layer.top_m:
            raise ValueError("Для таблицы осадки нужен непрерывный геологический разрез от поверхности")
        previous_bottom = layer.bottom_m
        number = (int(project.calculation_settings.get("technogenic_replacement_soil_number", 0))
                  if layer.soil_number == -1 else layer.soil_number)
        record = catalog.get("soil", str(number))
        if record is None:
            raise ValueError(f"Грунт №{number} отсутствует в справочнике")
        data = record["data"]
        rho = _number(data.get("rho_ii_g_cm3"), f"ρII грунта №{number}")
        if rho <= 0:
            raise ValueError(f"Для грунта №{number} нужна положительная ρII")
        gamma = unit_weight_from_density(Quantity(rho, "g/cm3"), conversions=project.unit_conversions)
        submerged = None
        if groundwater is not None and layer.bottom_m > groundwater:
            submerged = _submerged_gamma(data, rho, project.unit_conversions)
        modulus = (Quantity(_number(data["e_mpa"], f"E грунта №{number}"), "MPa")
                   if data.get("e_mpa") not in (None, "", "—", "-") else None)
        if modulus is not None and modulus.value <= 0:
            raise ValueError(f"Для грунта №{number} нужен положительный E")
        overlap = max(Decimal(0), min(base, layer.bottom_m) - max(head, layer.top_m))
        if overlap:
            phi = _number(data.get("phi_ii_deg"), f"φII грунта №{number}")
            if not 0 <= phi < 90:
                raise ValueError(f"Некорректный угол φII грунта №{number}")
            weighted_phi += phi * overlap
            traversed += overlap
        stress_layers.append(StressLayer(layer.soil_number, layer.top_m, layer.bottom_m, gamma, submerged, modulus))
        soils.append(SettlementSoilLayer(layer.soil_number, layer.top_m, layer.bottom_m, modulus))
    if traversed != length:
        raise ValueError("Геология не покрывает длину сваи для осреднения φII")
    phi_mean = weighted_phi / length
    spread = length * Decimal(str(tan(radians(float(phi_mean / 4)))))
    xs = [_number(item["x_m"], "x сваи") for item in snapshot["layout"]]
    ys = [_number(item["y_m"], "y сваи") for item in snapshot["layout"]]
    group_width, group_length = max(xs) - min(xs) + side, max(ys) - min(ys) + side
    width, plan_length = sorted((group_width + 2 * spread, group_length + 2 * spread))
    area = width * plan_length
    pressure = load / area
    sigma_base = geostatic_stress(Quantity(base, "m"), stress_layers, groundwater).value
    hc_pressure = pressure
    mode = result["stress_mode"]
    if mode == MODE_MASS:
        result["weight_breakdown"] = build_weight_breakdown(
            snapshot, area_m2=area, layers=stress_layers, groundwater_m=groundwater,
            concrete_unit_weight_kn_m3=concrete_unit_weight(project.calculation_settings),
            conversions=project.unit_conversions)
        pressure = Decimal(result["weight_breakdown"]["full_pressure_kpa"])
        hc_pressure = Decimal(result["weight_breakdown"]["net_pressure_kpa"])
    fraction = _number(project.calculation_settings.get("step", "0.2"), "долю шага таблицы")
    if not 0 < fraction <= Decimal("0.4"):
        raise ValueError("Доля шага таблицы осадки должна быть больше 0 и не больше 0,4b")
    step = fraction * width
    available = min(previous_bottom - base, ROWS[-1][0] * width / 2)
    if available <= 0:
        raise ValueError("Ниже острия отсутствуют данные для таблицы осадки")
    grid = list(elementary_grid(base_m=base, end_m=base + available, step_m=step, layers=soils,
                                groundwater_m=groundwater, clip_end=False))
    if not grid:
        raise ValueError("Ниже острия нет полного элементарного слоя в пределах таблицы α")
    available = grid[-1][2] - base
    raw_hc = project.calculation_settings.get("pile_hc_m")
    hc = None if raw_hc in (None, "") else _number(raw_hc, "принятую Hc")
    manual = hc is not None
    if hc is not None and hc <= 0:
        raise ValueError("Принятая Hc должна быть положительной")
    if hc is not None and hc > available:
        result["reason"] = f"Ручная Hc = {hc} м превышает доступные {available} м; значение не принято"
        hc = None
    requested_hc = hc
    if hc is not None:
        hc = next(bottom - base for _, _, bottom in grid if bottom - base >= hc)
    result["geometry"] = {key: str(value) for key, value in {
        "pile_group_width_m": group_width, "pile_group_length_m": group_length,
        "phi_average_deg": phi_mean, "spread_c_m": spread, "width_m": width,
        "length_m": plan_length, "area_m2": area, "base_depth_m": base,
        "N_kn": load, "pressure_kpa": pressure, "sigma_zg_base_kpa": sigma_base,
        "step_fraction": fraction, "step_m": step,
    }.items()}
    if mode == MODE_MASS:
        result["geometry"].update(net_pressure_kpa=str(hc_pressure), hc_pressure_kpa=str(hc_pressure))
        if hc_pressure <= 0:
            raise ValueError("В сравнительном варианте pnet≤0; положительная Hc и осадка не назначены")
    geometry_args = dict(kind=FoundationKind.PAD, width=Quantity(width, "m"),
                         length=Quantity(plan_length, "m"), pressure=Quantity(pressure, "kPa"),
                         base_depth=Quantity(base, "m"))
    result["hc_origin"] = "manual" if manual else "automatic"
    if not manual:
        try:
            hc_args = {**geometry_args, "pressure": Quantity(hc_pressure, "kPa")}
            boundary = find_hc(**hc_args, profile=project.profile,
                               mode=HcSearchMode(project.calculation_settings.get(
                                   "hc_mode", HcSearchMode.FIRST_GRID_POINT.value)),
                               layers=stress_layers, groundwater_m=groundwater,
                               grid_step=Quantity(step, "m"))
            result["hc_details"] = boundary.as_snapshot()
            if mode == MODE_MASS:
                result["hc_details"].update(pressure_basis="net", pressure_kpa=str(hc_pressure))
                result["hc_details"]["source"] += "; для Hc используется σzp,Hc=α·pnet"
            hc = boundary.depth.to("m").value
            if hc <= 0:
                result["reason"] = ("Условие Hc выполнено уже на подошве условного фундамента; "
                                    "положительная Hc и нулевая осадка не назначаются")
                hc = None
            elif hc > available:
                result["reason"] = "Ниже острия недостаточно геологии для найденной Hc"
                hc = None
        except HcError as exc:
            result["reason"] = f"Автоматическая Hc не определена: {exc}"
    elif hc is not None:
        result["hc_details"] = {"depth": _q(hc, "m"), "source": "Задано пользователем",
                                "requested_depth": _q(requested_hc, "m"),
                                "mode": "manual", "boundary_rule": "full_layer", "points": []}
    extent = hc if hc is not None else available
    result["geometry"]["range_depth_m"] = str(extent)
    def sigma_zy_mass(depth):
        xi = 2 * (depth.to("m").value - base) / width
        return Quantity(alpha(xi, FoundationKind.PAD, eta=plan_length / width) * sigma_base, "kPa")
    table = calculate_settlement(**geometry_args, h_c=Quantity(extent, "m"), soils=soils,
                                 groundwater_m=groundwater, step_fraction=fraction,
                                 geostatic_stress_at=lambda depth: geostatic_stress(depth, stress_layers, groundwater),
                                 compute_unloading_stress=mode == MODE_MASS,
                                 unloading_stress_at=sigma_zy_mass if mode == MODE_MASS else None,
                                 use_stress_difference=mode == MODE_MASS,
                                 diagnostic_only=hc is None,
                                 allow_missing_modulus=True, conversions=project.unit_conversions)
    result["settlement"] = table.as_snapshot()
    result["settlement"]["source"] = result["stress_source"]
    result["hc"] = _q(hc, "m")
    if hc is None:
        result["reason"] += ". Показана диагностическая таблица; итоговая осадка не рассчитана"
    elif table.total is None:
        result["reason"] = "Для части слоёв отсутствует E; итоговая осадка не рассчитана"
    elif table.total.value < 0:
        result["reason"] = "Получена отрицательная сумма; она не принята как осадка по выбранной формуле"
    else:
        result["status"] = "calculated"
        origin = "Hc задана пользователем" if result["hc_origin"] == "manual" else "Hc определена автоматически"
        if mode == MODE_MASS:
            result["reason"] = (origin + "; сравнительный вариант с весом условного массива. "
                                "σzy=α·σzg,0 — условное вычитание постоянного природного напряжения на подошве; "
                                "фактическая разгрузка котлована отдельно не рассматривается, Eе не добавляется. "
                                "Это не нормативный расчёт по СП 24. Проверка допустимой осадки не выполнена")
        else:
            result["reason"] = (origin + "; осадка основания условного фундамента по лекции № 5, PDF с. 6. "
                            "Разгрузка котлована отдельно не рассматривается. "
                            "Сжатие стволов и продавливание свай в эту сумму не входят. "
                            "Проверка допустимой осадки не выполнена")
