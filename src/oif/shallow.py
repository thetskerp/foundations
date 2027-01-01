"""Сценарий расчёта фундамента мелкого заложения без зависимостей от GUI."""

from dataclasses import dataclass, replace
from decimal import Decimal

from .catalog import Catalog
from .domain import FoundationKind, GeologyLayer, Project
from .hc import HcResult, HcSearchMode, StressLayer, find_hc, geostatic_stress
from .project_io import SHALLOW_CALCULATION_METHOD
from .settlement import EXCEL_SOURCE, SettlementResult, SettlementSoilLayer, calculate_settlement
from .soil_properties import calculate_soil_properties
from .sizing import preliminary_geometry
from .standards.resistance import SOURCE_M, PressureResult, ResistanceInputs, base_pressure, basement_reduced_depth, m_coefficients, resistance
from .standards.r0 import preliminary_area, select_r0
from .standards.working_conditions import WorkingConditions, select_working_conditions
from .units import Quantity, unit_weight_from_density


class ShallowInputError(ValueError):
    pass


def _soil_quantity(data: dict, key: str, unit: str, *, positive: bool = False) -> Quantity:
    raw = data.get(key)
    if raw in (None, "", "—", "-"):
        raise ShallowInputError(f"Не задана характеристика {key}")
    try:
        result = Quantity.of(str(raw).replace(",", "."), unit)
    except (ValueError, ArithmeticError, TypeError) as exc:
        raise ShallowInputError(f"Некорректная характеристика {key}: {raw}") from exc
    if positive and result.value <= 0:
        raise ShallowInputError(f"Характеристика {key} должна быть положительной")
    return result


def _submerged_weight(data: dict, conversions) -> Quantity:
    rho = _soil_quantity(data, "rho_ii_g_cm3", "g/cm3", positive=True).value
    rho_s = _soil_quantity(data, "rho_s_g_cm3", "g/cm3", positive=True).value
    water = _soil_quantity(data, "w", "1").value
    if rho_s <= 1 or water < 0:
        raise ShallowInputError("Для удельного веса ниже УГВ нужны ρs>1 и W≥0")
    rho_d = rho / (1 + water)
    void_ratio = (rho_s - rho_d) / rho_d
    if void_ratio <= 0:
        raise ShallowInputError("Для удельного веса ниже УГВ нужен положительный коэффициент пористости")
    factor = conversions.g_cm3_to_kg_m3 * conversions.gravity_m_s2 / 1000
    return Quantity((rho_s - 1) * factor / (1 + void_ratio), "kN/m3")


@dataclass(frozen=True)
class ShallowOptions:
    combination: int
    rigid_scheme: bool | None
    length_height_ratio: Decimal | None
    sand_moisture: str | None
    loose_sand: bool
    strength_from_tests: bool | None
    moment_at_base: Quantity
    moment_basis: str
    foundation_unit_weight: Quantity
    gamma_below_base: Quantity | None
    groundwater_absent: bool
    submerged_gamma_by_soil: dict[int, Quantity]
    basement_depth: Quantity = Quantity.of(0, "m")
    basement_soil_height: Quantity | None = None
    basement_floor_thickness: Quantity | None = None
    basement_floor_unit_weight: Quantity | None = None
    hc_mode: HcSearchMode = HcSearchMode.FIRST_GRID_POINT
    hc_step_fraction: Decimal = Decimal("0.2")
    weak_layer_selected: bool = False


@dataclass(frozen=True)
class ShallowResult:
    foundation_number: int
    combination: int
    load_key: str
    resistance: Quantity
    pressure: PressureResult
    net_pressure: Quantity
    mean_pressure_ok: bool
    working_conditions: WorkingConditions
    hc: HcResult | None
    settlement: SettlementResult | None
    warnings: tuple[str, ...]
    sources: dict[str, str]
    inputs: dict
    substitutions: dict[str, str]
    soil_calculations: dict
    preliminary: dict

    def as_snapshot(self) -> dict:
        def q(value: Quantity | None):
            return value.as_dict() if value is not None else None
        return {
            "calculation_method": SHALLOW_CALCULATION_METHOD,
            "foundation_number": self.foundation_number,
            "combination": self.combination,
            "load_key": self.load_key,
            "R": q(self.resistance),
            "pressure": {"mean": q(self.pressure.mean), "eccentricity": q(self.pressure.eccentricity), "edge_min": q(self.pressure.edge_min), "edge_max": q(self.pressure.edge_max), "uplift": self.pressure.uplift, "edge_limit_ok": self.pressure.edge_limit_ok, "kern_dimension": q(self.pressure.kern_dimension), "kern_limit": q(self.pressure.kern_limit)},
            "net_pressure": q(self.net_pressure),
            "mean_pressure_ok": self.mean_pressure_ok,
            "working_conditions": {"gamma_c1": str(self.working_conditions.gamma_c1), "gamma_c2": str(self.working_conditions.gamma_c2), "category": self.working_conditions.category},
            "hc": None if self.hc is None else self.hc.as_snapshot(),
            "settlement": None if self.settlement is None else self.settlement.as_snapshot(),
            "warnings": list(self.warnings),
            "sources": self.sources,
            "inputs": self.inputs,
            "substitutions": self.substitutions,
            "soil_calculations": self.soil_calculations,
            "preliminary": self.preliminary,
            "formulas": {"R": "γc1·γc2/k·(Mγ·kz·b·γII + Mq·d1·γ′II + (Mq−1)·db·γ′II + Mc·cII)",
                         "p": "(N+γf·d·b·l)/(b·l)", "σzp": "α·p (полное давление)",
                         "σzy": "α·σzg(z)", "s": "Σ 0,8·(σzp,i ср−σzy,i ср)·hi/Ei"},
        }


class ShallowFoundationCalculator:
    id = "shallow"
    name = "Фундаменты мелкого заложения"
    input_schema = "Project + ShallowOptions"
    result_schema = "ShallowResult"
    screens = ("Геометрия", "Расчётное сопротивление", "Осадка", "Проверки", "Результат")
    report_sections = ("input", "R", "pressure", "settlement", "checks", "trace")

    def __init__(self, catalog: Catalog):
        self.catalog = catalog

    def calculate(self, project: Project, foundation_number: int, options: ShallowOptions) -> ShallowResult:
        options = replace(options, hc_mode=HcSearchMode.FIRST_GRID_POINT)
        if len({foundation.number for foundation in project.foundations}) != len(project.foundations):
            raise ShallowInputError("Номера фундаментов в проекте повторяются")
        if len(set(project.selected_soils)) != len(project.selected_soils):
            raise ShallowInputError("Номера выбранных грунтов повторяются")
        foundation = next((f for f in project.foundations if f.number == foundation_number), None)
        if foundation is None or foundation.width is None or foundation.length is None or foundation.depth is None:
            raise ShallowInputError(
                "Для фундамента укажите тип, ширину подошвы (b), длину подошвы (l) и глубину заложения (d)"
            )
        b = foundation.width.to("m").value
        l = foundation.length.to("m").value
        d = foundation.depth.to("m").value
        if b <= 0 or l <= 0 or d < 0:
            raise ShallowInputError("Некорректная геометрия подошвы")
        if options.strength_from_tests is None:
            raise ShallowInputError(
                "Укажите происхождение характеристик прочности: угла внутреннего трения (φII) и удельного сцепления (cII)"
            )
        if options.rigid_scheme is None:
            raise ShallowInputError("Укажите конструктивную схему здания: гибкая или жёсткая")
        if not options.moment_basis.strip():
            raise ShallowInputError("Укажите обоснование изгибающего момента на уровне подошвы (M)")
        if project.groundwater_m is None and not options.groundwater_absent:
            raise ShallowInputError(
                "Уровень грунтовых вод (УГВ) неизвестен: задайте его глубину или подтвердите отсутствие воды"
            )
        if project.groundwater_m is not None and options.groundwater_absent:
            raise ShallowInputError("УГВ задан и одновременно отмечен отсутствующим")
        key = f"{project.scheme_number}:{project.scheme_variant}:{foundation_number}:{options.combination}"
        load = self.catalog.get("load", key)
        if load is None:
            raise ShallowInputError(f"Нет сочетания нагрузок {key}")
        replacement_number = int(project.calculation_settings.get("technogenic_replacement_soil_number", 0))
        if replacement_number < 0:
            raise ShallowInputError("Номер грунта для замены техногенного слоя должен быть неотрицательным")
        has_technogenic = any(layer.soil_number == -1 for layer in project.layers)
        layers = sorted((GeologyLayer(layer.id, replacement_number if layer.soil_number == -1 else layer.soil_number,
                                      layer.top_m, layer.bottom_m) for layer in project.layers), key=lambda x: x.top_m)
        if not layers or layers[0].top_m != 0:
            raise ShallowInputError("Геология должна начинаться от поверхности")
        for left, right in zip(layers, layers[1:]):
            if left.bottom_m != right.top_m:
                raise ShallowInputError("В геологическом разрезе есть разрыв или пересечение")
        base_layers = [x for x in layers if x.top_m <= d < x.bottom_m]
        if len(base_layers) != 1:
            raise ShallowInputError("Подошва не привязана к единственному слою")
        soil_records = {}
        soil_calculations = {}
        stress_layers = []
        settlement_layers = []
        for layer in layers:
            if layer.soil_number not in project.selected_soils and not (has_technogenic and layer.soil_number == replacement_number):
                raise ShallowInputError(f"Грунт №{layer.soil_number} в разрезе не включён в выбранные грунты")
            record = self.catalog.get("soil", str(layer.soil_number))
            if record is None:
                raise ShallowInputError(f"Грунта №{layer.soil_number} нет в каталоге")
            soil_records[layer.soil_number] = record
            data = record["data"]
            is_rock = data.get("material_class") == "rock"
            derived = None
            derived_reason = ""
            if not is_rock:
                try:
                    derived = calculate_soil_properties(data, project.unit_conversions)
                except (ValueError, ArithmeticError, TypeError) as exc:
                    derived_reason = str(exc)
            property_reasons = {}
            gamma = submerged = modulus = None
            try:
                gamma = unit_weight_from_density(
                    _soil_quantity(data, "rho_ii_g_cm3", "g/cm3", positive=True),
                    conversions=project.unit_conversions)
            except ShallowInputError as exc:
                property_reasons["gamma_above_water"] = str(exc)
            if layer.soil_number in options.submerged_gamma_by_soil:
                submerged = options.submerged_gamma_by_soil[layer.soil_number]
            elif derived is not None:
                submerged = Quantity.of(derived.submerged_unit_weight_kn_m3, "kN/m3")
            elif not is_rock:
                try:
                    submerged = _submerged_weight(data, project.unit_conversions)
                except ShallowInputError as exc:
                    property_reasons["gamma_below_water"] = str(exc)
            try:
                modulus = _soil_quantity(data, "e_mpa", "MPa", positive=True)
            except ShallowInputError as exc:
                property_reasons["modulus"] = str(exc)
            soil_calculations[str(layer.soil_number)] = {
                "number": layer.soil_number,
                "name": data["name"],
                "geological_index": data["geological_index"],
                "raw": {key: data.get(key) for key in (
                    "rho_ii_g_cm3", "phi_ii_deg", "c_ii_kpa", "rho_i_g_cm3", "phi_i_deg", "c_i_kpa",
                    "e_mpa", "rho_s_g_cm3", "w", "wl", "wp", "filtration_m_day", "rc_mpa")},
                "derived": {} if derived is None else derived.as_dict(),
                "reason": derived_reason,
                "property_reasons": property_reasons,
                "source": record["source"],
                "version": record["version"],
            }
            stress_layers.append(StressLayer(layer.soil_number, layer.top_m, layer.bottom_m, gamma, submerged, modulus))
            settlement_layers.append(SettlementSoilLayer(layer.soil_number, layer.top_m, layer.bottom_m, modulus))
        data = dict(soil_records[base_layers[0].soil_number]["data"])
        if data.get("material_class") == "rock":
            raise ShallowInputError(
                f"Подошва находится на скальном грунте №{base_layers[0].soil_number}. "
                "Формула (5.7) для дисперсных грунтов здесь неприменима; нужен отдельный расчёт по скальному основанию."
            )
        if data.get("c_ii_kpa") is None and data.get("service_role") == "replacement_for_technogenic_top_layer":
            void_ratio = calculate_soil_properties(data, project.unit_conversions).void_ratio
            if not Decimal("0.45") <= void_ratio <= Decimal("0.65"):
                raise ShallowInputError("Для песка-замены e вне диапазона сцепления таблицы А.1 СП 22; требуются испытания")
            nodes = ((Decimal("0.45"), Decimal(6)), (Decimal("0.55"), Decimal(4)),
                     (Decimal("0.65"), Decimal(2)))
            for (e0, c0), (e1, c1) in zip(nodes, nodes[1:]):
                if e0 <= void_ratio <= e1:
                    data["c_ii_kpa"] = str(c0 + (void_ratio - e0) * (c1 - c0) / (e1 - e0))
                    break
            data["c_ii_source"] = (
                f"СП 22.13330.2016, таблица А.1; интерполяция cn по e={void_ratio:.5f}; "
                "γg(c)=1 для II группы. Применимость таблицы предполагает подтверждение "
                "минералогического состава песка по п. А.2"
            )
            soil_calculations[str(base_layers[0].soil_number)]["derived"]["c_ii_kpa"] = data["c_ii_kpa"]
            soil_calculations[str(base_layers[0].soil_number)]["derived"]["c_ii_source"] = data["c_ii_source"]
        if data.get("c_ii_kpa") is None:
            raise ShallowInputError(
                f"Для грунта №{base_layers[0].soil_number} отсутствует расчётное удельное сцепление (cII); ноль не подставляется"
            )
        phi_ii = _soil_quantity(data, "phi_ii_deg", "deg")
        cohesion_ii = _soil_quantity(data, "c_ii_kpa", "kPa")
        name = data["name"]
        wl, wp = data.get("wl"), data.get("wp")
        il = None
        if wl is not None or wp is not None:
            liquid = _soil_quantity(data, "wl", "1").value
            plastic = _soil_quantity(data, "wp", "1").value
            water = _soil_quantity(data, "w", "1").value
            if liquid <= plastic or water < 0:
                raise ShallowInputError(
                    f"Для грунта №{base_layers[0].soil_number} нужны WL>WP и W≥0 для определения IL")
            il = (water - plastic) / (liquid - plastic)
        conditions = select_working_conditions(soil_name=name, liquidity_index=il, sand_moisture=options.sand_moisture, rigid_scheme=options.rigid_scheme, length_height_ratio=options.length_height_ratio, loose_sand=options.loose_sand)
        sigma_base = geostatic_stress(foundation.depth, stress_layers, project.groundwater_m)
        gamma_above = Quantity(sigma_base.value / d, "kN/m3") if d else stress_layers[0].gamma_above_water
        if gamma_above is None:
            raise ShallowInputError("Для расчёта R не задан удельный вес грунта у подошвы")
        averaging_depth = b / 2 if b < 10 else Decimal(4) + Decimal("0.1") * b
        gamma_below = options.gamma_below_base
        if gamma_below is None:
            sigma_below_limit = geostatic_stress(Quantity(d + averaging_depth, "m"), stress_layers, project.groundwater_m)
            gamma_below = Quantity((sigma_below_limit.value - sigma_base.value) / averaging_depth, "kN/m3")
        if options.basement_depth.to("m").value:
            if any(item is None for item in (options.basement_soil_height, options.basement_floor_thickness, options.basement_floor_unit_weight)):
                raise ShallowInputError(
                    "Для подвала укажите толщину слоя грунта над подошвой (hs), толщину пола (hcf) "
                    "и удельный вес конструкции пола (γcf) по формуле (5.8)"
                )
            d1, db = basement_reduced_depth(
                base_depth=foundation.depth, floor_depth=options.basement_depth,
                soil_height=options.basement_soil_height, floor_thickness=options.basement_floor_thickness,
                floor_unit_weight=options.basement_floor_unit_weight, gamma_above=gamma_above)
        else:
            d1, db = foundation.depth, Quantity.of(0, "m")
        cohesion_from_appendix = bool(data.get("c_ii_source"))
        k = Decimal("1.1") if cohesion_from_appendix or not options.strength_from_tests else Decimal(1)
        r = resistance(ResistanceInputs(
            phi_ii=phi_ii, cohesion_ii=cohesion_ii,
            width=foundation.width, gamma_below=gamma_below, gamma_above=gamma_above,
            d1=d1, basement_depth=db,
            gamma_c1=conditions.gamma_c1, gamma_c2=conditions.gamma_c2,
            k=k))
        vertical_source = Quantity.from_dict(load["data"]["N"])
        vertical = vertical_source.to("kN", project.unit_conversions)
        moment = options.moment_at_base.to("kN*m", project.unit_conversions)
        m_gamma, m_q, m_c = m_coefficients(phi_ii)
        kz = Decimal(1) if b < 10 else Decimal(8) / b + Decimal("0.2")
        pressure = base_pressure(vertical, moment, foundation.width, foundation.length,
            foundation.depth, options.foundation_unit_weight, r, kind=foundation.kind)
        net = Quantity(pressure.mean.value - sigma_base.value, "kPa")
        warnings = [
            f"Нагрузка в тс преобразована в кН по 1 тс = "
            f"{project.unit_conversions.tf_to_kn} кН (настройка проекта)"
        ]
        if phi_ii.value != phi_ii.value.to_integral_value():
            warnings.append("Mγ, Mq и Mc получены линейной интерполяцией между узлами таблицы 5.5")
        if has_technogenic:
            warnings.append(f"Техногенный слой (-1) заменён в расчёте грунтом №{replacement_number} по настройке проекта")
        if cohesion_from_appendix:
            warnings.append("cII принят по приложению А СП 22; коэффициент k=1,1 независимо от настройки испытаний")
            warnings.append("Для cII песка-замены нужно подтвердить состав песка по п. А.2 СП 22; по исходной таблице он неизвестен")
        if options.gamma_below_base is None:
            warnings.append(f"γII ниже подошвы вычислен автоматически как средневзвешенный на глубине {averaging_depth} м по п. 5.6.10")
        else:
            warnings.append("γII ниже подошвы задан вручную и заменяет автоматическое средневзвешенное значение")
        if options.basement_depth.to("m").value:
            warnings.append("Подвал: γ фундамента и засыпки принимается введённым эквивалентным средним весом с учётом пустоты подвала")
        if load["data"].get("verification", "").startswith("извлечено"):
            warnings.append(f"Нагрузка {key} извлечена из цифрового текста задания и не сверена визуально")
        warnings.extend(load["data"].get("warnings", []))
        for number, record in soil_records.items():
            verification = record["data"].get("verification", "пользовательская запись")
            if verification.startswith("извлечено"):
                warnings.append(f"Грунт №{number} извлечён из цифрового текста задания; строка не сверена визуально")
            warnings.extend(f"Грунт №{number}: {warning}" for warning in soil_calculations[str(number)]["derived"].get("warnings", []))
            if soil_calculations[str(number)]["reason"]:
                warnings.append(f"Грунт №{number}: вспомогательные характеристики не вычислены: "
                                + soil_calculations[str(number)]["reason"])
            if record["data"].get("material_class") == "rock":
                warnings.append(
                    f"Грунт №{number} — скальный; в табл. 1 заданы плотность и Rc, но не E. "
                    "При заходе Hc в скалу расчёт осадки требует E или отдельного обоснованного метода."
                )
        if pressure.uplift:
            limit_symbol = "b" if foundation.kind == FoundationKind.STRIP else "l"
            warnings.append(f"Отрыв подошвы: e>{limit_symbol}/6. Увеличьте подошву автоматически или вручную до исчезновения отрыва")
        if pressure.edge_limit_ok is False:
            warnings.append("Диагностический флаг: pкрай>1,2R; результат расчёта не меняется")
        if pressure.mean.value > r.value:
            warnings.append("Среднее давление p>R")
        hc_result = None
        settlement = None
        if not pressure.uplift and pressure.mean.value > 0:
            hc_result = find_hc(profile=project.profile, mode=options.hc_mode, kind=foundation.kind,
                width=foundation.width, length=foundation.length if foundation.kind == FoundationKind.PAD else None,
                pressure=pressure.mean, base_depth=foundation.depth, layers=stress_layers,
                groundwater_m=project.groundwater_m, grid_step=Quantity(b * options.hc_step_fraction, "m"),
                weak_layer_selected=options.weak_layer_selected)
            rock_in_hc = [layer.soil_number for layer in layers
                          if soil_records[layer.soil_number]["data"].get("material_class") == "rock"
                          and layer.top_m < d + hc_result.depth.value and layer.bottom_m > d]
            if rock_in_hc:
                raise ShallowInputError(
                    f"Hc заходит в скальный грунт №{rock_in_hc[0]}, а модуль E для него в задании отсутствует; "
                    "автоматический расчёт осадки невозможен"
                )
            settlement = calculate_settlement(kind=foundation.kind, width=foundation.width,
                length=foundation.length if foundation.kind == FoundationKind.PAD else None,
                pressure=pressure.mean, base_depth=foundation.depth, h_c=hc_result.depth,
                soils=settlement_layers, groundwater_m=project.groundwater_m,
                step_fraction=options.hc_step_fraction,
                use_stress_difference=True,
                geostatic_stress_at=lambda depth: geostatic_stress(
                    depth, stress_layers, project.groundwater_m))
            if settlement.total.value < 0:
                warnings.append("Формула Excel дала отрицательную алгебраическую сумму деформаций; "
                                "таблица сохранена, но эта сумма не принята как осадка")
        elif pressure.mean.value <= 0:
            warnings.append("Полное давление p≤0: осадка по формуле Excel не вычислена")
        fmt = lambda value: f"{Decimal(value):.3f}"
        substitutions = {
            "R": f"({conditions.gamma_c1}·{conditions.gamma_c2}/{k})·({m_gamma}·{kz}·{b}·{fmt(gamma_below.value)} + {m_q}·{fmt(d1.value)}·{fmt(gamma_above.value)} + ({m_q}−1)·{fmt(db.value)}·{fmt(gamma_above.value)} + {m_c}·{data['c_ii_kpa']}) = {fmt(r.value)} кПа",
            "p": f"({fmt(vertical.value)} + {fmt(options.foundation_unit_weight.to('kN/m3').value)}·{d}·{b}·{l})/({b}·{l}) = {fmt(pressure.mean.value)} кПа",
            "p0": f"{fmt(pressure.mean.value)} - {fmt(sigma_base.value)} = {fmt(net.value)} кПа",
            "σzp": f"α(z)·{fmt(pressure.mean.value)} кПа; используется полное давление p",
            "σzy": "α(z)·σzg(d+z); природное напряжение на соответствующей глубине",
        }
        if hc_result is not None:
            substitutions["Hc"] = f"Последняя проверенная отметка: z={fmt(hc_result.points[-1].z_below_base_m)} м, σzp={fmt(hc_result.points[-1].sigma_zp_kpa)} кПа, σzg={fmt(hc_result.points[-1].sigma_zg_kpa)} кПа; Hc={fmt(hc_result.depth.value)} м"
        if settlement is not None:
            substitutions["s"] = f"Σ Δsi = {settlement.total.value:.5f} м по {len(settlement.layers)} элементарным слоям"
        preliminary = self._preliminary_snapshot(project, foundation, options)
        return ShallowResult(foundation_number, options.combination, key, r, pressure, net,
            pressure.mean.value <= r.value, conditions, hc_result, settlement, tuple(warnings),
            {"soils": "; ".join(f"№{n} v{record['version']}: {record['source']}" for n, record in soil_records.items()),
             "loads": load["source"], "R": "СП 22.13330.2016, формула (5.7), табл. 5.4–5.5", "M": SOURCE_M,
             "Hc": "Лекция №5, PDF с. 4" if project.profile.value == "lecture_hc_02" else "СП 22.13330.2016, п. 5.6.41",
             "settlement": EXCEL_SOURCE,
             **({"basement": "СП 22.13330.2016, п. 5.6.7, формула (5.8), печ. с. 35"} if options.basement_depth.to("m").value else {})},
            {"moment_at_base": options.moment_at_base.as_dict(), "moment_basis": options.moment_basis,
             "foundation_unit_weight": options.foundation_unit_weight.as_dict(),
             "unit_conversions": project.unit_conversions.as_dict(),
             "settlement_pressure_basis": "полное давление p; p0 приведено справочно",
             "technogenic_replacement_soil_number": replacement_number if has_technogenic else None,
             "gamma_below_base": gamma_below.as_dict(),
             "gamma_below_base_mode": "вручную" if options.gamma_below_base is not None else "автоматически, средневзвешенное по п. 5.6.10",
             "gamma_below_averaging_depth": Quantity(averaging_depth, "m").as_dict(),
             "R_parameters": [
                 {"symbol": "γc1", "value": str(conditions.gamma_c1), "unit": "—", "source": f"таблица 5.4; {conditions.category}", "mode": "автоматически"},
                 {"symbol": "γc2", "value": str(conditions.gamma_c2), "unit": "—", "source": "таблица 5.4; схема здания и L/H", "mode": "автоматически"},
                 {"symbol": "k", "value": str(k), "unit": "—", "source": "источник φII и cII", "mode": "автоматически по приложению А" if cohesion_from_appendix else "по выбору пользователя"},
                 {"symbol": "Mγ", "value": str(m_gamma), "unit": "—", "source": f"таблица 5.5 по φII={data['phi_ii_deg']}°", "mode": "автоматически"},
                 {"symbol": "Mq", "value": str(m_q), "unit": "—", "source": f"таблица 5.5 по φII={data['phi_ii_deg']}°", "mode": "автоматически"},
                 {"symbol": "Mc", "value": str(m_c), "unit": "—", "source": f"таблица 5.5 по φII={data['phi_ii_deg']}°", "mode": "автоматически"},
                 {"symbol": "kz", "value": str(kz), "unit": "—", "source": "1 при b<10 м; 8/b+0,2 при b≥10 м", "mode": "автоматически"},
                 {"symbol": "b", "value": str(b), "unit": "м", "source": "таблица фундаментов", "mode": "автоматически"},
                 {"symbol": "γII", "value": fmt(gamma_below.value), "unit": "кН/м³", "source": f"средневзвешенное ниже подошвы на {averaging_depth} м", "mode": "вручную" if options.gamma_below_base is not None else "автоматически"},
                 {"symbol": "d1", "value": fmt(d1.value), "unit": "м", "source": "глубина подошвы или формула (5.8) при подвале", "mode": "автоматически"},
                 {"symbol": "γ′II", "value": fmt(gamma_above.value), "unit": "кН/м³", "source": "средневзвешенное выше подошвы", "mode": "автоматически"},
                 {"symbol": "db", "value": fmt(db.value), "unit": "м", "source": "глубина подвала, не более 2 м", "mode": "автоматически"},
                 {"symbol": "cII", "value": str(data["c_ii_kpa"]), "unit": "кПа", "source": data.get("c_ii_source") or f"таблица грунтов, грунт №{base_layers[0].soil_number}", "mode": "автоматически"},
             ],
             "strength_from_tests": options.strength_from_tests,
             "rigid_scheme": options.rigid_scheme,
             "length_height_ratio": None if options.length_height_ratio is None else str(options.length_height_ratio),
             "groundwater_absent": options.groundwater_absent,
             "basement_floor_depth": options.basement_depth.as_dict(),
             "basement_soil_height": None if options.basement_soil_height is None else options.basement_soil_height.as_dict(),
             "basement_floor_thickness": None if options.basement_floor_thickness is None else options.basement_floor_thickness.as_dict(),
             "basement_floor_unit_weight": None if options.basement_floor_unit_weight is None else options.basement_floor_unit_weight.as_dict(),
             "d1": d1.as_dict(), "db": db.as_dict(),
             "submerged_gamma_by_soil": {str(n): q.as_dict() for n, q in options.submerged_gamma_by_soil.items()},
             "weak_layer_selected": options.weak_layer_selected}, substitutions, soil_calculations, preliminary)

    def _preliminary_snapshot(self, project, foundation, options) -> dict:
        depth = foundation.depth.to("m").value
        soil_number = next(layer.soil_number for layer in project.layers
                           if layer.top_m <= depth < layer.bottom_m)
        if soil_number == -1:
            soil_number = int(project.calculation_settings.get("technogenic_replacement_soil_number", 0))
        load_key = f"{project.scheme_number}:{project.scheme_variant}:{foundation.number}:{options.combination}"
        result = {
            "status": "not_calculated", "reason": "",
            "soil_number": soil_number, "load_key": load_key,
            "r0": None, "area": None, "r0_table": "",
            "r0_parameters": {}, "r0_explanation": "",
        }
        try:
            selection = select_r0(self.catalog.get("soil", str(soil_number))["data"])
            result.update(r0=selection.value.as_dict(), r0_table=selection.table,
                          r0_parameters=selection.parameters, r0_explanation=selection.explanation)
            vertical = Quantity.from_dict(self.catalog.get("load", load_key)["data"]["N"]).to(
                "kN", project.unit_conversions)
            area = preliminary_area(vertical, selection.value, foundation.depth, options.foundation_unit_weight)
            geometry = preliminary_geometry(area, foundation.kind)
            result.update(status="calculated", area=area.as_dict())
            result["geometry"] = {
                "width": geometry.width.as_dict(), "length": geometry.length.as_dict(),
                "area": geometry.area.as_dict(), "rule": geometry.rule,
            }
        except ValueError as exc:
            result["reason"] = str(exc)
        return result
