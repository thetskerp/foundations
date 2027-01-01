"""Подбор свайного куста по согласованному учебному алгоритму ПЗ."""

from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from itertools import count

from .catalog import Catalog
from .domain import FoundationKind, Project
from .piles import MAX_PILES_PER_CAP, PileInputError, PileSettings, TIP_CLAY, TIP_SAND, driven_hanging_pile_capacity
from .units import Quantity

CALCULATION_METHOD = "pz-assignment-v3"


@dataclass(frozen=True)
class PileGroupSettings:
    pile_type: str = "driven_hanging"
    capacity_method: str = "tables"
    spacing_m: Decimal = Decimal("1")
    initial_length_m: Decimal = Decimal("6")
    length_step_m: Decimal = Decimal("1")
    cap_thickness_m: Decimal = Decimal("0.5")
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


def assignment_load_cases(project: Project, catalog: Catalog, foundation_number: int) -> list[dict]:
    """Первое сочетание задания, оба направления ±M и перевод тс ×10."""
    if project.scheme_number is None or project.scheme_variant is None:
        raise PileInputError("Выберите схему и вариант нагрузок")
    conversions = replace(project.unit_conversions, tf_to_kn=Decimal(10))
    cases = []
    for combination in (1,):
        key = f"{project.scheme_number}:{project.scheme_variant}:{foundation_number}:{combination}"
        record = catalog.get("load", key)
        if record is None:
            raise PileInputError(f"Нет нагрузки задания для фундамента №{foundation_number}, сочетания {combination}")
        data = record["data"]
        values, source, directions = {}, {}, {}
        for symbol, field, unit in (("N", "N_kn", "kN"), ("M", "M_knm", "kN*m"), ("T", "T_kn", "kN")):
            if not data.get(symbol):
                if symbol == "T":
                    values[field], source[symbol] = None, None
                    continue
                raise PileInputError(f"В нагрузке {key} отсутствует {symbol}; заполните таблицу задания")
            raw = data[symbol]
            try:
                text = str(raw["value"]).strip()
                if text.startswith("±"):
                    if symbol == "N":
                        raise PileInputError(f"В нагрузке {key} знак ± для N не поддерживается")
                    quantity = Quantity.of(text.removeprefix("±"), raw["unit"])
                    if quantity.value < 0:
                        raise PileInputError(f"В нагрузке {key} некорректная запись ±{symbol}")
                    directions[symbol] = "±"
                else:
                    quantity = Quantity.from_dict(raw)
            except (InvalidOperation, ValueError, KeyError, TypeError) as exc:
                raise PileInputError(f"В нагрузке {key} некорректная величина {symbol}: {exc}") from exc
            values[field] = quantity.to(unit, conversions).value
            if not values[field].is_finite():
                raise PileInputError(f"В нагрузке {key} величина {symbol} должна быть конечной")
            source[symbol] = dict(raw)
        if values["N_kn"] <= 0:
            raise PileInputError(f"N задания для сочетания {combination} должна быть положительной")
        case = {"combination": combination, "load_key": key, "source_loads": source,
                "load_source": record.get("source", "Таблица задания"),
                "conversion_tf_to_kn": "10", **values}
        if directions:
            case["source_directions"] = directions
        if "M" in directions and values["M_knm"] != 0:
            cases.extend([{**case, "moment_direction": "+"},
                          {**case, "moment_direction": "−", "M_knm": -values["M_knm"]}])
        else:
            cases.append(case)
    return cases


def _layouts(spacing: Decimal) -> list[list[tuple[Decimal, Decimal]]]:
    """Рис. 4.1.1 и 4.2.1 ПЗ: четыре и шесть свай, момент по y."""
    a = spacing / 2
    return [
        [(-a, -a), (a, -a), (-a, a), (a, a)],
        [(x, y) for y in (-spacing, Decimal(0), spacing) for x in (-a, a)],
    ]


def _evaluate_layout(points: list[tuple[Decimal, Decimal]], cases: list[dict],
                     allowable: Decimal) -> list[dict] | None:
    sum_y2 = sum((y * y for _, y in points), Decimal(0))
    if sum_y2 == 0 and any(case["M_knm"] != 0 for case in cases):
        return None
    results = []
    for case in cases:
        forces = [case["N_kn"] / len(points) + (case["M_knm"] * y / sum_y2 if sum_y2 else Decimal(0))
                  for _, y in points]
        results.append({**case, "N_total_kn": case["N_kn"], "M_base_knm": case["M_knm"],
                        "sum_y2_m2": sum_y2,
                        "pile_forces": [{"id": i, "N_kn": force, "ok": Decimal(0) <= force <= allowable}
                                        for i, force in enumerate(forces, 1)],
                        "max_N_kn": max(forces), "min_N_kn": min(forces),
                        "axial_ok": all(Decimal(0) <= force <= allowable for force in forces)})
    return results


def design_pile_group(project: Project, catalog: Catalog, foundation_number: int,
                      settings: PileGroupSettings = PileGroupSettings(),
                      *, pile_gamma_c: Decimal = Decimal("1.2")) -> dict:
    if settings.pile_type != "driven_hanging":
        raise PileInputError("Для выбранного типа сваи расчёт ещё не реализован; сейчас доступна забивная висячая свая")
    if settings.capacity_method != "tables":
        raise PileInputError("Для выбранного метода несущей способности ещё нет исходных данных; сейчас доступны таблицы")
    foundation = next((f for f in project.foundations if f.number == foundation_number), None)
    if foundation is None or any(value is None for value in (foundation.width, foundation.length, foundation.depth)):
        raise PileInputError("Для свайного ростверка нужны ширина, длина и глубина выбранного фундамента")
    width, length, depth = (item.to("m").value for item in
                            (foundation.width, foundation.length, foundation.depth))
    is_strip = foundation.kind == FoundationKind.STRIP
    numbers = {name: _number(getattr(settings, name), name) for name in (
        "initial_length_m", "length_step_m", "cap_thickness_m", "gamma_cg", "gamma_n", "spacing_m")}
    settings = replace(settings, **numbers)
    if any(value <= 0 for value in numbers.values()):
        raise PileInputError("Коэффициенты и размеры свайного расчёта должны быть положительными")
    if settings.gamma_n != 1 or settings.gamma_cg != Decimal("1.4"):
        raise PileInputError("В принятой проверке ПЗ используются γn=1 и делитель 1,4")
    if any(not value.is_finite() for value in (width, length, depth)) or min(width, length) <= 0 or depth < settings.cap_thickness_m:
        raise PileInputError("Проверьте размеры ростверка и его глубину")
    if settings.initial_length_m < 6:
        raise PileInputError("Начальная длина сваи по принятому заданию — не менее 6 м")
    if settings.length_step_m != 1:
        raise PileInputError("Шаг увеличения длины сваи по принятому заданию — 1 м")
    side = _number(project.calculation_settings.get("pile_side_m", "0.3"), "сечение сваи")
    pile_gamma_c = _number(pile_gamma_c, "γc")
    if side <= 0 or pile_gamma_c <= 0:
        raise PileInputError("Сечение сваи и γc должны быть положительными")
    if settings.spacing_m < 3 * side:
        raise PileInputError("Расстояние между осями свай должно быть не меньше 3 сторон сечения")
    layouts = _layouts(settings.spacing_m)
    if not project.layers:
        raise PileInputError("Задайте геологический разрез")
    geo_bottom = max(layer.bottom_m for layer in project.layers)
    table_bottom = Decimal(min(max(TIP_CLAY), max(TIP_SAND)))
    cases = assignment_load_cases(project, catalog, foundation_number)
    trace = []
    chosen = None
    for step in count():
        pile_length = settings.initial_length_m + step * settings.length_step_m
        if depth + pile_length >= geo_bottom or depth + pile_length > table_bottom:
            break
        try:
            single = driven_hanging_pile_capacity(project, catalog, foundation_number,
                PileSettings(side_m=side, length_m=pile_length, gamma_c=pile_gamma_c))
            row = {"length_m": pile_length, "side_m": side,
                   "tip_depth_m": single.tip_depth_m, "tip_soil_number": single.tip_soil_number,
                   "Fd_kn": single.capacity_kn, "status": "rejected"}
            layer = next(layer for layer in project.layers if layer.top_m <= single.tip_depth_m < layer.bottom_m)
            embedment = single.tip_depth_m - layer.top_m
            allowable = single.capacity_kn / (settings.gamma_cg * settings.gamma_n)
            preliminary_cases = [{"combination": case["combination"],
                                  **({"moment_direction": case["moment_direction"]}
                                     if "moment_direction" in case else {}),
                                  "raw": Decimal("1.2") * case["N_kn"] / single.capacity_kn}
                                 for case in cases]
            for item in preliminary_cases:
                item["rounded"] = int(item["raw"].to_integral_value(rounding=ROUND_CEILING))
            preliminary_count = max(item["rounded"] for item in preliminary_cases)
            layout_trials = []
            if is_strip:
                case = cases[0]
                loads = [{**case, "N_total_kn": case["N_kn"], "M_base_knm": case["M_knm"],
                          "sum_y2_m2": Decimal(0),
                          "pile_forces": [{"id": 1, "N_kn": case["N_kn"], "ok": case["N_kn"] <= allowable}],
                          "max_N_kn": case["N_kn"], "min_N_kn": case["N_kn"],
                          "axial_ok": case["N_kn"] <= allowable}]
                partial = case["M_knm"] != 0 or preliminary_count > 1 or not loads[0]["axial_ok"]
                trace.append({**row, "allowable_kn": allowable, "preliminary_pile_count": preliminary_count,
                              "preliminary_cases": preliminary_cases, "layout_trials": [], "status": "partial" if partial else "selected",
                              "reason": "Вертикальная проверка одной сваи по §4.3 ПЗ; окончательная схема ленты требует уточнения" if partial
                                        else "Вертикальная проверка одной сваи по §4.3 ПЗ выполнена; момент задания равен нулю"})
                chosen = single, [(Decimal(0), Decimal(0))], loads, embedment, preliminary_cases
                break
            for plan_number, points in enumerate(layouts, 1):
                if len(points) < preliminary_count:
                    continue
                loads = _evaluate_layout(points, cases, allowable)
                layout_trials.append({"count": len(points), "plan_number": plan_number,
                    "layout": [{"x_m": x, "y_m": y} for x, y in points],
                    "cases": [{"combination": item["combination"], "max_N_kn": item["max_N_kn"],
                               **({"moment_direction": item["moment_direction"]}
                                  if "moment_direction" in item else {}),
                               "min_N_kn": item["min_N_kn"], "ok": item["axial_ok"]} for item in loads or []],
                    "ok": loads is not None and all(item["axial_ok"] for item in loads),
                    "reason": "" if loads is not None else "Момент нельзя распределить по этой схеме"})
                if loads is None or not all(item["axial_ok"] for item in loads):
                    continue
                chosen = single, points, loads, embedment, preliminary_cases
                break
            if chosen:
                reason = "Проверка по грунту выполнена для первого сочетания"
            elif preliminary_count > MAX_PILES_PER_CAP:
                reason = f"Предварительно требуется {preliminary_count} свай, допускается не более 6; увеличиваем длину"
            else:
                reason = "Проверенные планы ПЗ не проходят по усилиям; увеличиваем длину"
            trace.append({**row, "allowable_kn": allowable, "preliminary_pile_count": preliminary_count,
                          "preliminary_cases": preliminary_cases, "layout_trials": layout_trials,
                          "status": "selected" if chosen else "rejected", "reason": reason})
            if chosen:
                break
        except (PileInputError, StopIteration) as exc:
            trace.append({"length_m": pile_length, "side_m": side, "status": "unsupported", "reason": str(exc)})
    if chosen is None:
        reasons = "; ".join(f"{row['length_m']} м: {row['reason']}" for row in trace)
        raise PileInputError("Куст из не более 6 свай не подобран в пределах заданной геологии и таблиц сопротивлений. "
                             f"Нижняя граница разреза {geo_bottom} м, таблица R до {table_bottom} м. "
                             f"Сечение {side} × {side} м сохранялось при удлинении. {reasons}")
    single, points, loads, embedment, preliminary_cases = chosen
    pile = single.as_snapshot()
    pile.update({"side_m": side, "length_m": single.tip_depth_m - depth,
                 "allowable_kn": single.capacity_kn / (settings.gamma_cg * settings.gamma_n),
                 "gamma_cg": settings.gamma_cg, "gamma_n": settings.gamma_n,
                 "tip_embedment_m": embedment})
    checks = {"axial": {"status": "pass" if all(item["axial_ok"] for item in loads) else "fail"}}
    partial = False
    warnings = ["Использованы рисунки четырёх и шести свай ПЗ; схема пяти свай пропущена из-за противоречия текста и рисунка"]
    if is_strip:
        warnings = []
        if cases[0]["M_knm"] != 0:
            reason = ("Момент задания не учтён: в §4.3 ПЗ для одной сваи показана только проверка N; "
                      "при y=0 распределение M·y/Σy² не определено")
            checks["moment"] = {"status": "not_calculated", "reason": reason}
            warnings.append(reason)
        if preliminary_cases[0]["rounded"] > 1 or not loads[0]["axial_ok"]:
            reason = "Вертикальная проверка одной сваи не позволяет принять вариант; схема нескольких свай под лентой в ПЗ не раскрыта"
            checks["layout"] = {"status": "not_calculated", "reason": reason}
            warnings.append(reason)
        partial = bool(warnings)
    snapshot = _jsonable({
        "kind": "pile", "calculation_method": CALCULATION_METHOD, "foundation_number": foundation_number,
        "calculation_status": "partial" if partial else "complete",
        "pile_type": settings.pile_type, "capacity_method": settings.capacity_method,
        "preliminary_pile_count": max(item["rounded"] for item in preliminary_cases),
        "preliminary_cases": preliminary_cases, "spacing_m": settings.spacing_m,
        "foundation_kind": foundation.kind.value,
        "cap": {"width_m": width, "length_m": length, "thickness_m": settings.cap_thickness_m, "depth_m": depth},
        "pile": pile, "Fd_kn": single.capacity_kn,
        "layout": [{"id": i, "x_m": x, "y_m": y} for i, (x, y) in enumerate(points, 1)],
        "layout_source": "ПЗ, рис. 4.3.1" if is_strip else "ПЗ, рис. 4.1.1" if len(points) == 4 else "ПЗ, рис. 4.2.1",
        "loads": loads, "iterations": trace, "checks": checks, "warnings": warnings,
        "source": "ПЗ, раздел 4: Fd, n₀=1,2N/Fd, Nᵢ=N/n+M·yᵢ/Σyⱼ²; таблицы сопротивлений СП 24",
    })
    from .pz_settlement import build_pz_settlement_table
    snapshot["settlement_table"] = build_pz_settlement_table(project, catalog, snapshot)
    from .conditional_resistance import build_conditional_resistance
    snapshot["conditional_resistance"] = build_conditional_resistance(project, catalog, snapshot)
    return snapshot


def _jsonable(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value
