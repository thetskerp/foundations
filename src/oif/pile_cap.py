"""Limited, explicit strength checks for a reinforced-concrete pile cap.

The actions, reinforcement and concrete design resistances are *design inputs*;
this module does not derive them from soil reactions or select material classes.
See SP 24.13330.2021 §8.4–8.5 and SP 63.13330.2018 §8.1.8–8.1.9,
§8.1.31–8.1.35 and §8.1.46–8.1.49. A missing input never means a pass.

Input and output are plain JSON-compatible mappings. Lengths are millimetres,
forces kN, moments kN m, stresses MPa (= N/mm²), steel area mm².
"""

from __future__ import annotations

from math import isfinite
from typing import Any, Mapping


class PileCapInputError(ValueError):
    """An invalid or internally inconsistent pile-cap input."""


def _number(data: Mapping[str, Any], key: str, *, positive: bool = True) -> float:
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise PileCapInputError(f"{key}: требуется конечное число")
    if positive and value <= 0:
        raise PileCapInputError(f"{key}: значение должно быть положительным")
    if not positive and value < 0:
        raise PileCapInputError(f"{key}: значение не может быть отрицательным")
    return float(value)


def _result(name: str, required: tuple[str, ...], data: Mapping[str, Any] | None,
            evaluator: Any) -> dict[str, Any]:
    if data is None:
        return {"status": "not_calculated", "reason": "Нет расчетных исходных данных",
                "missing": list(required)}
    if not isinstance(data, Mapping):
        raise PileCapInputError(f"{name}: ожидается объект")
    missing = [key for key in required if key not in data]
    if missing:
        return {"status": "not_calculated", "reason": "Не хватает расчетных исходных данных",
                "missing": missing}
    return evaluator(data)


_BENDING_FIELDS = (
    "moment_kn_m", "width_mm", "effective_depth_mm", "steel_area_mm2",
    "concrete_rb_mpa", "steel_rs_mpa", "xi_r",
)


def _bending(data: Mapping[str, Any]) -> dict[str, Any]:
    """SP 63 §8.1.9, (8.3)–(8.5), singly reinforced rectangular section."""
    m = _number(data, "moment_kn_m", positive=False)
    b = _number(data, "width_mm")
    h0 = _number(data, "effective_depth_mm")
    area = _number(data, "steel_area_mm2")
    rb = _number(data, "concrete_rb_mpa")
    rs = _number(data, "steel_rs_mpa")
    xi_r = _number(data, "xi_r")
    if xi_r >= 1:
        raise PileCapInputError("xi_r: должно быть меньше 1 и определено по СП 63, 8.1.6")
    if data.get("compression_reinforcement", False) or data.get("axial_force_kn", 0):
        return {"status": "not_calculated", "reason": "Метод реализован только для изгибаемого сечения без сжатой арматуры и продольной силы"}
    x = rs * area / (rb * b)
    xi = x / h0
    if xi > xi_r:
        return {"status": "not_calculated", "reason": "x/h0 превышает ξR; нужен расчет сжатой арматуры или другая схема сечения",
                "compression_zone_mm": x, "xi": xi, "xi_r": xi_r}
    capacity = rb * b * x * (h0 - x / 2) / 1_000_000
    return {"status": "pass" if m <= capacity else "fail", "source": "СП 63.13330.2018, 8.1.8–8.1.9, (8.3)–(8.5)",
            "demand_kn_m": m, "capacity_kn_m": capacity,
            "utilization": m / capacity, "compression_zone_mm": x, "xi": xi, "xi_r": xi_r}


_SHEAR_FIELDS = (
    "shear_kn", "inclined_moment_kn_m", "width_mm", "effective_depth_mm",
    "projection_mm", "concrete_rb_mpa", "concrete_rbt_mpa",
    "steel_area_mm2", "steel_rs_mpa", "anchorage_verified",
)


def _shear(data: Mapping[str, Any]) -> dict[str, Any]:
    """SP 63 §8.1.32–8.1.35, no transverse steel, no axial stress."""
    if data["anchorage_verified"] is not True:
        return {"status": "not_calculated", "reason": "Анкеровка продольной арматуры в наклонном сечении не подтверждена"}
    if data.get("transverse_reinforcement", False) or data.get("axial_stress_mpa", 0) or data.get("prestressed", False):
        return {"status": "not_calculated", "reason": "Метод реализован только без поперечной арматуры, предварительного напряжения и продольных напряжений"}
    q = _number(data, "shear_kn", positive=False)
    moment = _number(data, "inclined_moment_kn_m", positive=False)
    b = _number(data, "width_mm")
    h0 = _number(data, "effective_depth_mm")
    c = _number(data, "projection_mm")
    rb = _number(data, "concrete_rb_mpa")
    rbt = _number(data, "concrete_rbt_mpa")
    area = _number(data, "steel_area_mm2")
    rs = _number(data, "steel_rs_mpa")
    # (8.55), (8.57) with φb1=0.3 and φb2=1.5, and (8.63)–(8.64).
    strip = 0.3 * rb * b * h0 / 1000
    qb = max(0.5 * rbt * b * h0, min(1.5 * rbt * b * h0 * h0 / c,
                                    2.5 * rbt * b * h0)) / 1000
    ms = rs * area * 0.9 * h0 / 1_000_000
    ratios = {"concrete_strip": q / strip, "inclined_shear": q / qb,
              "inclined_moment": moment / ms}
    return {"status": "pass" if all(v <= 1 for v in ratios.values()) else "fail",
            "source": "СП 63.13330.2018, 8.1.32–8.1.35, (8.55), (8.57), (8.63)–(8.64)",
            "demand_shear_kn": q, "strip_capacity_kn": strip,
            "inclined_shear_capacity_kn": qb, "demand_inclined_moment_kn_m": moment,
            "inclined_moment_capacity_kn_m": ms, "utilizations": ratios}


_PUNCHING_FIELDS = (
    "net_force_kn", "concrete_rbt_mpa", "effective_depth_x_mm",
    "effective_depth_y_mm", "contours", "no_transverse_reinforcement",
    "moments_and_eccentricity_zero",
)


def _punching(data: Mapping[str, Any], *, corner: bool) -> dict[str, Any]:
    """SP 63 §8.1.46–8.1.49; moment branch gives a conservative pass only."""
    if data["no_transverse_reinforcement"] is not True:
        return {"status": "not_calculated", "reason": "Арматура продавливания требует расчета по 8.1.48 или 8.1.50"}
    concentric = data["moments_and_eccentricity_zero"]
    if not isinstance(concentric, bool):
        raise PileCapInputError("moments_and_eccentricity_zero: требуется логическое значение")
    if not concentric and data.get("contour_moments_include_eccentricity") is not True:
        return {"status": "not_calculated", "reason": "Для 8.1.49 нужны моменты каждого контура с учетом эксцентриситета силы"}
    f = _number(data, "net_force_kn", positive=False)
    rbt = _number(data, "concrete_rbt_mpa")
    hx = _number(data, "effective_depth_x_mm")
    hy = _number(data, "effective_depth_y_mm")
    contours = data["contours"]
    required = {"closed", "open"} if corner else {"closed"}
    if not isinstance(contours, Mapping) or set(contours) != required:
        raise PileCapInputError(f"contours: требуются расчетные периметры {sorted(required)}")
    h0 = (hx + hy) / 2
    capacities = {}
    utilizations = {}
    for kind in sorted(required):
        contour = contours[kind]
        if not isinstance(contour, Mapping) or "perimeter_mm" not in contour:
            return {"status": "not_calculated", "reason": f"Не задан периметр контура {kind}",
                    "missing": [f"contours.{kind}.perimeter_mm"]}
        u = _number(contour, "perimeter_mm")
        capacities[kind] = rbt * u * h0 / 1000
        force_ratio = f / capacities[kind]
        if concentric:
            if any(contour.get(key, 0) for key in ("moment_x_kn_m", "moment_y_kn_m")):
                raise PileCapInputError("Нулевые моменты противоречат заданным моментам контура")
            utilizations[kind] = force_ratio
            continue
        needed = ("moment_x_kn_m", "moment_y_kn_m", "section_modulus_x_mm2",
                  "section_modulus_y_mm2")
        missing = [key for key in needed if key not in contour]
        if missing:
            return {"status": "not_calculated", "reason": f"Не хватает характеристик контура {kind}",
                    "missing": [f"contours.{kind}.{key}" for key in missing]}
        mx = _number(contour, "moment_x_kn_m", positive=False)
        my = _number(contour, "moment_y_kn_m", positive=False)
        wx = _number(contour, "section_modulus_x_mm2")
        wy = _number(contour, "section_modulus_y_mm2")
        # SP 63 (8.93)–(8.95). Do not apply the code's moment-ratio cap here:
        # a raw ratio <=1 proves strength; a larger ratio is inconclusive.
        utilizations[kind] = force_ratio + mx / (rbt * wx * h0 / 1_000_000) + my / (rbt * wy * h0 / 1_000_000)
    limit = min(capacities.values())
    if f > limit:
        status = "fail"
    elif all(value <= 1 for value in utilizations.values()):
        status = "pass"
    else:
        status = "not_calculated"
    output = {"status": status,
            "source": "СП 63.13330.2018, 8.1.46–8.1.49, (8.87)–(8.95)",
            "demand_kn": f, "capacity_kn": limit, "capacities_by_contour_kn": capacities,
            "effective_depth_mm": h0, "utilizations_by_contour": utilizations,
            "note": "Геометрия периметров и вычет встречных сил должны быть проверены до ввода"}
    if status == "not_calculated":
        output["reason"] = "Проверка с моментами не доказана консервативной оценкой; нужен полный расчет 8.1.49"
    return output


def calculate_pile_cap(data: Mapping[str, Any]) -> dict[str, Any]:
    """Return six independent checks; absent/unsupported branches are explicit.

    ``corner_pile_punching`` requires *both* closed and open contour perimeters.
    No automatic design actions, material properties, reinforcement selection or
    contour geometry are inferred. `xi_r` must come from SP 63 §8.1.6.
    """
    if not isinstance(data, Mapping):
        raise PileCapInputError("Ожидается объект с расчетными данными ростверка")
    allowed = {"bending_x", "bending_y", "shear_x", "shear_y",
               "column_punching", "corner_pile_punching"}
    unknown = set(data) - allowed
    if unknown:
        raise PileCapInputError(f"Неизвестные разделы расчета: {', '.join(sorted(unknown))}")
    checks = {}
    for name in ("bending_x", "bending_y"):
        checks[name] = _result(name, _BENDING_FIELDS, data.get(name), _bending)
    for name in ("shear_x", "shear_y"):
        checks[name] = _result(name, _SHEAR_FIELDS, data.get(name), _shear)
    for name, corner in (("column_punching", False), ("corner_pile_punching", True)):
        checks[name] = _result(name, _PUNCHING_FIELDS, data.get(name),
                               lambda item, is_corner=corner: _punching(item, corner=is_corner))
    statuses = {check["status"] for check in checks.values()}
    status = "fail" if "fail" in statuses else ("not_calculated" if "not_calculated" in statuses else "pass")
    return {"status": status, "checks": checks}
