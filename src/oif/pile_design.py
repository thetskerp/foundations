"""Учебный подбор куста забивных свай под заданным ростверком.

Формула распределения усилий по сваям применяется как предварительная
модель жёсткого ростверка. Непроверенные предельные состояния явно
отмечаются в результате и не считаются выполненными.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING
from itertools import count

from .catalog import Catalog
from .domain import FoundationKind, Project
from .piles import MAX_PILES_PER_CAP, PileInputError, PileSettings, driven_hanging_pile_capacity
from .soil_properties import calculate_soil_properties
from .units import Quantity, unit_weight_from_density


@dataclass(frozen=True)
class PileGroupSettings:
    pile_type: str = "driven_hanging"
    capacity_method: str = "tables"
    target_tip_soil_number: int | None = None
    initial_length_m: Decimal = Decimal("6")
    max_length_m: Decimal = Decimal("12")
    length_step_m: Decimal = Decimal("1")
    cap_thickness_m: Decimal = Decimal("0.5")
    cap_unit_weight_kn_m3: Decimal = Decimal("25")
    cap_weight_factor_i: Decimal = Decimal("1.1")
    backfill_weight_factor_i: Decimal = Decimal("1.15")
    pile_weight_factor_i: Decimal = Decimal("1.1")
    gamma_cg: Decimal = Decimal("1.4")
    gamma_n: Decimal = Decimal("1")


def _number(value: object, title: str) -> Decimal:
    try:
        result = Decimal(str(value).strip().replace(",", "."))
    except Exception as exc:
        raise PileInputError(f"Введите {title}") from exc
    if not result.is_finite():
        raise PileInputError(f"{title}: число должно быть конечным")
    return result


def _load_cases(project: Project, catalog: Catalog, foundation_number: int,
                design_loads: dict[int, dict]) -> list[dict]:
    if project.scheme_number is None or project.scheme_variant is None:
        raise PileInputError("Выберите схему и вариант нагрузок")
    cases = []
    for combination in (1, 2):
        key = f"{project.scheme_number}:{project.scheme_variant}:{foundation_number}:{combination}"
        record = catalog.get("load", key)
        if record is None:
            raise PileInputError(f"Нет нагрузки для сочетания {combination}")
        data = record["data"]
        given = design_loads.get(combination)
        if not given:
            raise PileInputError(f"Введите нагрузки I группы для сочетания {combination}; в задании даны только NII, MII, TII")
        first = {
            "N_I_kn": _number(given.get("N_I_kn"), f"NI сочетания {combination}"),
            "M_I_knm": _number(given.get("M_I_knm", 0), f"MI сочетания {combination}"),
            "Mx_I_knm": _number(given.get("Mx_I_knm", 0), f"MxI сочетания {combination}"),
            "T_I_kn": _number(given.get("T_I_kn", 0), f"TI сочетания {combination}"),
        }
        if first["N_I_kn"] <= 0:
            raise PileInputError(f"NI сочетания {combination} должна быть положительной")
        second = {}
        for symbol, field, unit in (("N", "N_II_kn", "kN"), ("M", "M_II_knm", "kN*m"), ("T", "T_II_kn", "kN")):
            second[field] = (Quantity.from_dict(data[symbol]).to(unit, project.unit_conversions).value
                             if data.get(symbol) else Decimal(0))
        cases.append({"combination": combination, "load_key": key, **first, **second})
    return cases


def _layouts(width: Decimal, length: Decimal, side: Decimal) -> list[list[tuple[Decimal, Decimal]]]:
    """Прямоугольные сетки 2, 4 и 6 свай; x направлена вдоль длины."""
    half_x, half_y = length / 2 - side, width / 2 - side
    s = side
    candidates = [
        [(-s * Decimal("1.5"), Decimal(0)), (s * Decimal("1.5"), Decimal(0))],
        [(Decimal(0), -s * Decimal("1.5")), (Decimal(0), s * Decimal("1.5"))],
        [(-s * Decimal("1.5"), -s * Decimal("1.5")), (s * Decimal("1.5"), -s * Decimal("1.5")),
         (-s * Decimal("1.5"), s * Decimal("1.5")), (s * Decimal("1.5"), s * Decimal("1.5"))],
        [(-s * 3, -s * Decimal("1.5")), (Decimal(0), -s * Decimal("1.5")),
         (s * 3, -s * Decimal("1.5")), (-s * 3, s * Decimal("1.5")),
         (Decimal(0), s * Decimal("1.5")), (s * 3, s * Decimal("1.5"))],
        [(-s * Decimal("1.5"), -s * 3), (s * Decimal("1.5"), -s * 3),
         (-s * Decimal("1.5"), Decimal(0)), (s * Decimal("1.5"), Decimal(0)),
         (-s * Decimal("1.5"), s * 3), (s * Decimal("1.5"), s * 3)],
    ]
    valid = []
    for points in candidates:
        if len(points) > MAX_PILES_PER_CAP or any(abs(x) > half_x or abs(y) > half_y for x, y in points):
            continue
        if any((x1 - x2) ** 2 + (y1 - y2) ** 2 < (3 * s) ** 2
               for i, (x1, y1) in enumerate(points) for x2, y2 in points[i + 1:]):
            continue
        if points not in valid:
            valid.append(points)
    return sorted(valid, key=len)


def _required_tip_embedment(soil: dict) -> Decimal:
    name = soil["name"]
    if name in ("Песок гравелистый", "Песок крупный"):
        return Decimal("0.5")
    if name in ("Супесь", "Суглинок", "Глина"):
        from .soil_properties import calculate_soil_properties
        il = calculate_soil_properties(soil).liquidity_index
        if il is not None and il <= Decimal("0.1"):
            return Decimal("0.5")
    return Decimal(1)


def _soil_cover_weight(project: Project, catalog: Catalog, top_of_cap: Decimal,
                       cap_area: Decimal) -> Decimal:
    """Консервативный вес засыпки над всей площадью ростверка без вычета колонны."""
    cover_top = Decimal(0)
    if project.basement_enabled:
        basement_depth = project.calculation_settings.get("basement_depth")
        if basement_depth in (None, ""):
            raise PileInputError("Для подвала задайте глубину пола, чтобы определить грунт над ростверком")
        cover_top = _number(basement_depth, "глубину пола подвала")
        if cover_top < 0:
            raise PileInputError("Глубина пола подвала не может быть отрицательной")
    if project.groundwater_m is None and not project.calculation_settings.get("water_absent"):
        raise PileInputError("Для веса грунта над ростверком задайте УГВ или подтвердите его отсутствие")
    if top_of_cap <= cover_top:
        return Decimal(0)
    layers = sorted(project.layers, key=lambda layer: layer.top_m)
    depth = cover_top
    weight_per_area = Decimal(0)
    while depth < top_of_cap:
        matching = [layer for layer in layers if layer.top_m <= depth < layer.bottom_m]
        if len(matching) != 1:
            raise PileInputError(f"Нет единственного грунтового слоя над ростверком на глубине {depth} м")
        layer = matching[0]
        number = layer.soil_number
        if number == -1:
            number = int(project.calculation_settings.get("technogenic_replacement_soil_number", 0))
        record = catalog.get("soil", str(number))
        if record is None:
            raise PileInputError(f"Грунт засыпки №{number} отсутствует в каталоге")
        soil = record["data"]
        gamma = unit_weight_from_density(
            Quantity.of(soil["rho_ii_g_cm3"], "g/cm3"),
            conversions=project.unit_conversions).value
        end = min(top_of_cap, layer.bottom_m)
        water = project.groundwater_m
        if water is not None and depth < water < end:
            end = water
        if water is not None and depth >= water:
            gamma = calculate_soil_properties(soil, project.unit_conversions).submerged_unit_weight_kn_m3
            if gamma is None or gamma <= 0:
                raise PileInputError(f"Для грунта №{number} нужен удельный вес с учётом УГВ")
        weight_per_area += gamma * (end - depth)
        depth = end
    return cap_area * weight_per_area


def _evaluate_layout(points: list[tuple[Decimal, Decimal]], cases: list[dict],
                     cap_weight: Decimal, cover_weight: Decimal, pile_self_weight: Decimal,
                     cap_thickness: Decimal,
                     allowable: Decimal) -> list[dict] | None:
    sum_x2 = sum((x * x for x, _ in points), Decimal(0))
    sum_y2 = sum((y * y for _, y in points), Decimal(0))
    if (sum_x2 == 0 and any(case["M_I_knm"] + case["T_I_kn"] * cap_thickness != 0 for case in cases)
            or sum_y2 == 0 and any(case["Mx_I_knm"] != 0 for case in cases)):
        return None
    results = []
    for case in cases:
        cap_base_total = case["N_I_kn"] + cap_weight + cover_weight
        total = cap_base_total + len(points) * pile_self_weight
        my = case["M_I_knm"] + case["T_I_kn"] * cap_thickness
        mx = case["Mx_I_knm"]
        forces = [total / len(points) + (my * x / sum_x2 if sum_x2 else Decimal(0))
                  + (mx * y / sum_y2 if sum_y2 else Decimal(0)) for x, y in points]
        results.append({**case, "N_cap_base_I_kn": cap_base_total,
                        "N_total_I_kn": total, "M_base_I_knm": my,
                        "Mx_base_I_knm": mx, "My_base_I_knm": my,
                        "pile_forces": [{"id": i, "N_kn": force, "ok": Decimal(0) <= force <= allowable}
                                        for i, force in enumerate(forces, 1)],
                        "max_N_kn": max(forces), "min_N_kn": min(forces),
                        "axial_ok": all(Decimal(0) <= force <= allowable for force in forces)})
    return results


def design_pile_group(project: Project, catalog: Catalog, foundation_number: int,
                      design_loads: dict[int, dict], settings: PileGroupSettings = PileGroupSettings(),
                      *, pile_gamma_c: Decimal = Decimal("1.2")) -> dict:
    if settings.pile_type != "driven_hanging":
        raise PileInputError("Для выбранного типа сваи расчёт ещё не реализован; сейчас доступна забивная висячая свая")
    if settings.capacity_method != "tables":
        raise PileInputError("Для выбранного метода несущей способности ещё нет исходных данных; сейчас доступны таблицы")
    if settings.target_tip_soil_number is not None and settings.target_tip_soil_number not in {
            layer.soil_number for layer in project.layers}:
        raise PileInputError("Выбранный слой для острия отсутствует в геологическом разрезе")
    foundation = next((f for f in project.foundations if f.number == foundation_number), None)
    if foundation is None or any(value is None for value in (foundation.width, foundation.length, foundation.depth)):
        raise PileInputError("Для свайного ростверка нужны ширина, длина и глубина выбранного фундамента")
    width, length, depth = (item.to("m").value for item in
                            (foundation.width, foundation.length, foundation.depth))
    if foundation.kind == FoundationKind.STRIP:
        raise PileInputError("Для ленточного ростверка нужен отдельный расчёт шага свай на погонный метр")
    numbers = {name: _number(getattr(settings, name), name) for name in (
        "initial_length_m", "max_length_m", "length_step_m", "cap_thickness_m",
        "cap_unit_weight_kn_m3", "cap_weight_factor_i", "backfill_weight_factor_i", "pile_weight_factor_i",
        "gamma_cg", "gamma_n")}
    if any(value <= 0 for name, value in numbers.items() if name != "initial_length_m"):
        raise PileInputError("Коэффициенты и размеры свайного расчёта должны быть положительными")
    if settings.gamma_n < 1 or settings.gamma_cg != Decimal("1.4"):
        raise PileInputError("Для табличной несущей способности γc,g=1,4, а γn должен быть не меньше 1")
    if min(width, length) <= 0 or depth < settings.cap_thickness_m:
        raise PileInputError("Проверьте размеры ростверка и его глубину")
    if settings.initial_length_m < 6 or settings.max_length_m < settings.initial_length_m or settings.max_length_m > 12:
        raise PileInputError("Проверьте диапазон длин свай: 6–12 м; для большей длины нужна подтверждённая марка сваи")
    side = _number(project.calculation_settings.get("pile_side_m", "0.3"), "сечение сваи")
    if side <= 0 or _number(pile_gamma_c, "γc") <= 0:
        raise PileInputError("Сечение сваи и γc должны быть положительными")
    layouts = _layouts(width, length, side)
    if not layouts:
        raise PileInputError("В заданных размерах ростверка не размещается прямоугольная сетка 2–6 свай с отступом от края")
    cases = _load_cases(project, catalog, foundation_number, design_loads)
    cap_weight = width * length * settings.cap_thickness_m * settings.cap_unit_weight_kn_m3 * settings.cap_weight_factor_i
    cover_weight = (_soil_cover_weight(project, catalog, depth - settings.cap_thickness_m, width * length)
                    * settings.backfill_weight_factor_i)
    trace = []
    chosen = None
    for step in count():
        pile_length = settings.initial_length_m + step * settings.length_step_m
        if pile_length > settings.max_length_m:
            break
        try:
            single = driven_hanging_pile_capacity(
                project, catalog, foundation_number,
                PileSettings(side_m=side, length_m=pile_length, gamma_c=pile_gamma_c))
            if (settings.target_tip_soil_number is not None
                    and single.tip_soil_number != settings.target_tip_soil_number):
                trace.append({"length_m": pile_length, "tip_depth_m": single.tip_depth_m,
                              "tip_soil_number": single.tip_soil_number,
                              "Fd_kn": single.capacity_kn, "status": "rejected",
                              "reason": f"Острие находится в грунте №{single.tip_soil_number}, выбран грунт №{settings.target_tip_soil_number}"})
                continue
            layer = next(layer for layer in project.layers
                         if layer.top_m <= single.tip_depth_m < layer.bottom_m)
            soil_number = single.effective_tip_soil_number
            soil_record = catalog.get("soil", str(soil_number))
            if soil_record is None:
                raise PileInputError(f"Грунт №{soil_number} под остриём не найден")
            embedment = single.tip_depth_m - layer.top_m
            required = _required_tip_embedment(soil_record["data"])
            if embedment < required:
                trace.append({"length_m": pile_length, "tip_depth_m": single.tip_depth_m,
                              "tip_soil_number": single.tip_soil_number,
                              "Fd_kn": single.capacity_kn, "allowable_kn": single.capacity_kn / (settings.gamma_cg * settings.gamma_n),
                              "status": "rejected", "reason": f"Острие заглублено в слой на {embedment} м; требуется {required} м"})
                continue
            allowable = single.capacity_kn / (settings.gamma_cg * settings.gamma_n)
            most_loaded = max(cases, key=lambda case: case["N_I_kn"])
            eccentric = any(case["Mx_I_knm"] or case["M_I_knm"] or case["T_I_kn"] for case in cases)
            eta_m = Decimal("1.2") if eccentric else Decimal(1)
            preliminary_count = int((eta_m * (most_loaded["N_I_kn"] + cap_weight + cover_weight)
                                     / allowable).to_integral_value(rounding=ROUND_CEILING))
            pile_self_weight = side * side * pile_length * settings.cap_unit_weight_kn_m3 * settings.pile_weight_factor_i
            for points in layouts:
                loads = _evaluate_layout(points, cases, cap_weight, cover_weight, pile_self_weight,
                                         settings.cap_thickness_m, allowable)
                if loads is None or not all(item["axial_ok"] for item in loads):
                    continue
                chosen = single, points, loads, embedment
                break
            mean_six = max((case["N_I_kn"] + cap_weight + cover_weight) / MAX_PILES_PER_CAP
                           + pile_self_weight for case in cases)
            if chosen:
                reason = "Все сочетания проходят по осевому усилию"
            elif mean_six > allowable:
                reason = (f"Даже средняя нагрузка на {MAX_PILES_PER_CAP} свай "
                          f"{mean_six:.2f} кН превышает допускаемую {allowable:.2f} кН")
            else:
                reason = "Ни одна схема из не более 6 свай не проходит с учётом момента"
            trace.append({"length_m": pile_length, "tip_depth_m": single.tip_depth_m,
                          "tip_soil_number": single.tip_soil_number,
                          "Fd_kn": single.capacity_kn, "allowable_kn": allowable,
                          "preliminary_pile_count": preliminary_count, "eta_m": eta_m,
                          "status": "selected" if chosen else "rejected", "reason": reason})
            if chosen:
                break
        except (PileInputError, StopIteration) as exc:
            trace.append({"length_m": pile_length, "status": "unsupported", "reason": str(exc)})
    if chosen is None:
        reasons = "; ".join(f"{row['length_m']} м: {row['reason']}" for row in trace)
        raise PileInputError(
            f"До {settings.max_length_m} м куст из не более 6 свай не подобран по осевой нагрузке. "
            "Это предел текущей предварительной модели, а не вывод о невозможности свайного фундамента: "
            f"длины свыше {settings.max_length_m} м и другие типы свай не проверялись. {reasons}")
    single, points, loads, embedment = chosen
    pile = single.as_snapshot()
    pile.update({"side_m": side, "length_m": single.tip_depth_m - depth,
                 "Fd_kn": single.capacity_kn, "allowable_kn": single.capacity_kn / (settings.gamma_cg * settings.gamma_n),
                 "gamma_cg": settings.gamma_cg, "gamma_n": settings.gamma_n,
                 "self_weight_design_kn": side * side * (single.tip_depth_m - depth) * settings.cap_unit_weight_kn_m3 * settings.pile_weight_factor_i,
                 "self_weight_factor_i": settings.pile_weight_factor_i,
                 "tip_embedment_m": embedment})
    warnings = [
        "Формула распределения усилий соответствует предварительному расчёту жёсткого ростверка; окончательная совместная модель не выполнена",
        "Fd рассчитано только по сопротивлению грунта; прочность сваи по материалу не проверена",
    ]
    if project.groundwater_m is not None and project.layers and project.groundwater_m > max(layer.bottom_m for layer in project.layers):
        warnings.append("УГВ глубже нижней границы заданного разреза; в рассмотренных слоях вода не влияет на вес грунта. Проверьте систему отметок УГВ")
    result = {
        "kind": "pile", "foundation_number": foundation_number,
        "pile_type": settings.pile_type, "capacity_method": settings.capacity_method,
        "target_tip_soil_number": settings.target_tip_soil_number,
        "preliminary_pile_count": next(row["preliminary_pile_count"] for row in trace if row["status"] == "selected"),
        "foundation_kind": foundation.kind.value,
        "cap": {"width_m": width, "length_m": length, "thickness_m": settings.cap_thickness_m,
                "depth_m": depth, "unit_weight_kn_m3": settings.cap_unit_weight_kn_m3,
                "weight_factor_i": settings.cap_weight_factor_i, "weight_kn": cap_weight,
                "backfill_weight_kn": cover_weight,
                "backfill_weight_factor_i": settings.backfill_weight_factor_i,
                "backfill_assumption": ("Грунт над всей площадью ростверка без вычета колонны" if not project.basement_enabled
                                        else "Для подвала грунт учтён только ниже глубины пола и выше верха ростверка")},
        "pile": pile, "Fd_kn": single.capacity_kn,
        "layout": [{"id": i, "x_m": x, "y_m": y} for i, (x, y) in enumerate(points, 1)],
        "loads": loads, "iterations": trace,
        "checks": {"horizontal": {"status": "not_checked" if any(
                       case[field] for case in loads
                       for field in ("T_I_kn", "M_I_knm", "Mx_I_knm")
                   ) else "not_required"},
                   "cap_strength": {"status": "not_checked"},
                   "pile_material": {"status": "not_checked", "reason": "Нет класса бетона, армирования и характеристик сваи для проверки по материалу"},
                   "overall_stability": {"status": "not_checked", "reason": "Применимость проверки общей устойчивости требует условий площадки и нагрузок"},
                   "special_soils": {"status": "not_checked", "reason": "Применимость расчётов для особых грунтов не установлена"},
                   "neighboring_structures": {"status": "not_checked", "reason": "Влияние соседних сооружений не задано"}},
        "warnings": warnings,
        "source": "Лекция 8, стр. 25–32; СП 24.13330.2021, пп. 7.1.11–7.1.12, 7.2.4, 8.13–8.14",
    }
    return _jsonable(result)


def _jsonable(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value
