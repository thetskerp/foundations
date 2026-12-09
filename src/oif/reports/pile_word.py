"""Word report for the saved pile foundation calculation.

The report presents values from the calculation snapshot. It does not derive
missing engineering checks or silently treat an unchecked condition as passed.
"""

from decimal import Decimal, InvalidOperation
from pathlib import Path

from docx import Document
from docx.shared import Cm, Pt

from ..domain import Project
from ..project_io import input_fingerprint
from .common import ReportError


def _decimal(value) -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ReportError(f"Некорректное число в свайном расчёте: {value!r}") from exc


def _fmt(value, places: int = 3) -> str:
    if value is None or value == "":
        return "—"
    try:
        result = f"{_decimal(value):.{places}f}".rstrip("0").rstrip(".")
        return (result or "0").replace(".", ",")
    except ReportError:
        return str(value)


def _check(value) -> str:
    if isinstance(value, dict):
        status = value.get("status")
        if status is None:
            status = value.get("ok")
        detail = value.get("reason") or value.get("message") or ""
        result = _check(status)
        return f"{result}: {detail}" if detail else result
    if value is True:
        return "ВЫПОЛНЕНО"
    if value is False:
        return "НЕ ВЫПОЛНЕНО"
    if value is None or value == "":
        return "НЕ ПРОВЕРЕНО"
    names = {
        "not_checked": "НЕ ПРОВЕРЕНО",
        "not_required": "НЕ ТРЕБУЕТСЯ",
        "not_calculated": "НЕ РАССЧИТАНО",
        "pass": "ВЫПОЛНЕНО",
        "fail": "НЕ ВЫПОЛНЕНО",
        "selected": "ПРИНЯТО",
        "rejected": "ОТКЛОНЕНО",
        "unsupported": "НЕ ПОДДЕРЖИВАЕТСЯ",
    }
    if isinstance(value, str):
        return names.get(value, value)
    return str(value)


def _detail_rows(value, prefix: str = "") -> list[tuple[str, str]]:
    """List every saved input/result value without inventing calculations."""
    if isinstance(value, dict):
        rows = []
        for key, item in value.items():
            rows.extend(_detail_rows(item, f"{prefix}.{key}" if prefix else str(key)))
        return rows
    if isinstance(value, (list, tuple)):
        rows = []
        for index, item in enumerate(value, 1):
            rows.extend(_detail_rows(item, f"{prefix}[{index}]"))
        return rows
    if isinstance(value, bool):
        return [(prefix, "да" if value else "нет")]
    if value is None:
        return [(prefix, "—")]
    if prefix.endswith(".status"):
        return [(prefix, _check(value))]
    return [(prefix, _fmt(value))]


def _validate(project: Project, snapshot: dict) -> None:
    if snapshot.get("kind") != "pile":
        raise ReportError("Выбранный снимок не является расчётом свайного фундамента")
    for key in ("foundation_number", "cap", "pile", "layout", "loads"):
        if key not in snapshot:
            raise ReportError(f"В свайном расчёте отсутствует {key}")
    if snapshot.get("input_hash") != input_fingerprint(project):
        raise ReportError("Исходные данные изменились после свайного расчёта; выполните расчёт повторно")


def _settlement_pressure_components(snapshot: dict, result: dict):
    """Return the four saved load components used by the settlement check."""
    loads = snapshot["loads"]
    governing = result.get("governing_combination")
    load = next((item for item in loads if str(item.get("combination")) == str(governing)), None)
    if load is None and len(loads) == 1:
        load = loads[0]
    cap, pile = snapshot["cap"], snapshot["pile"]
    if load is None or any(value in (None, "") for value in (
        load.get("N_II_kn"), cap.get("weight_kn"), cap.get("weight_factor_i"),
        cap.get("backfill_weight_kn"), cap.get("backfill_weight_factor_i"),
        pile.get("self_weight_design_kn"), pile.get("self_weight_factor_i"),
    )):
        return None
    n_ii = _decimal(load["N_II_kn"])
    cap_ii = _decimal(cap["weight_kn"]) / _decimal(cap["weight_factor_i"])
    cover_ii = _decimal(cap["backfill_weight_kn"]) / _decimal(cap["backfill_weight_factor_i"])
    pile_ii = _decimal(pile["self_weight_design_kn"]) / _decimal(pile["self_weight_factor_i"])
    n_piles = len(snapshot["layout"])
    return n_ii, cap_ii, cover_ii, n_piles, pile_ii


def _table(document, headers: tuple[str, ...], rows: list[tuple[str, ...]]) -> None:
    table = document.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"
    for cell, value in zip(table.rows[0].cells, headers):
        cell.text = value
        for run in cell.paragraphs[0].runs:
            run.bold = True
    for row in rows:
        for cell, value in zip(table.add_row().cells, row):
            cell.text = str(value)


def export_pile_word(project: Project, snapshot: dict, path: str | Path) -> Path:
    """Export one pile-foundation calculation from its immutable snapshot."""
    _validate(project, snapshot)
    cap = snapshot["cap"]
    pile = snapshot["pile"]
    document = Document()
    section = document.sections[0]
    section.page_width = Cm(21)
    section.page_height = Cm(29.7)
    section.top_margin = section.bottom_margin = Cm(2)
    section.left_margin = section.right_margin = Cm(2)
    normal = document.styles["Normal"]
    normal.font.name = "Arial"
    normal.font.size = Pt(10)

    document.add_heading("Предварительный подбор свайного куста", 0)
    document.add_paragraph(project.name)
    document.add_paragraph(f"Фундамент №{snapshot['foundation_number']}. Расчёт приведён для сохранённых сочетаний нагрузок.")
    document.add_paragraph("Предварительный подбор по несущей способности грунта и осевым усилиям. Обязательные проверки, для которых нет результатов, обозначены как НЕ ПРОВЕРЕНО.")

    document.add_heading("1. Исходные данные", 1)
    _table(document, ("Параметр", "Значение", "Источник"), [
        ("Размеры ростверка b × l", f"{_fmt(cap.get('width_m'))} × {_fmt(cap.get('length_m'))} м", "Размеры выбранного фундамента мелкого заложения"),
        ("Толщина ростверка h", f"{_fmt(cap.get('thickness_m'))} м", "Принято для курсового расчёта"),
        ("Глубина подошвы d", f"{_fmt(cap.get('depth_m'))} м", "Выбранный фундамент"),
        ("Вес ростверка", f"{_fmt(cap.get('weight_kn'))} кН", "Расчётное ядро"),
        ("Вес грунта над ростверком", f"{_fmt(cap.get('backfill_weight_kn'))} кН", "Расчётное ядро; учитывается в NΣ,I"),
        ("Коэффициент γf для обратной засыпки", _fmt(cap.get("backfill_weight_factor_i")), "СП 20.13330, табл. 7.1"),
        ("Сечение сваи", f"{_fmt(pile.get('side_m'))} × {_fmt(pile.get('side_m'))} м", "Настройка свайного расчёта"),
        ("Длина сваи", f"{_fmt(pile.get('length_m'))} м", "Подобранный вариант"),
        ("Глубина острия", f"{_fmt(pile.get('tip_depth_m'))} м", "Расчётное ядро"),
        ("Грунт под остриём", f"№{pile.get('tip_soil_number', '—')}", "Геологический разрез"),
        ("Собственный вес одной сваи", f"{_fmt(pile.get('self_weight_design_kn'))} кН", "Расчётное ядро; учитывается в Nᵢ"),
    ])
    width = _decimal(cap.get("width_m"))
    length = _decimal(cap.get("length_m"))
    thickness = _decimal(cap.get("thickness_m"))
    document.add_paragraph(
        f"Площадь ростверка: A = b·l = {_fmt(width)}·{_fmt(length)} = {_fmt(width * length)} м². "
        f"Объём: V = A·h = {_fmt(width * length)}·{_fmt(thickness)} = {_fmt(width * length * thickness)} м³."
    )
    if cap.get("unit_weight_kn_m3") is not None and cap.get("weight_factor_i") is not None:
        document.add_paragraph(
            f"Вес ростверка: G = V·γ·γᵢ = {_fmt(width * length * thickness)}·"
            f"{_fmt(cap['unit_weight_kn_m3'])}·{_fmt(cap['weight_factor_i'])} = "
            f"{_fmt(cap.get('weight_kn'))} кН."
        )
    if pile.get("self_weight_design_kn") is not None:
        document.add_paragraph(
            f"Вес одной сваи для I группы: Gсв = a²·L·γ·γᵢ = {_fmt(pile.get('side_m'))}²·"
            f"{_fmt(pile.get('length_m'))}·{_fmt(cap.get('unit_weight_kn_m3'))}·"
            f"{_fmt(pile.get('self_weight_factor_i', 1))} = "
            f"{_fmt(pile.get('self_weight_design_kn'))} кН."
        )
    if cap.get("backfill_assumption"):
        document.add_paragraph(f"Грунт над ростверком: {cap['backfill_assumption']}.")
    if cap.get("backfill_weight_kn") is not None and cap.get("backfill_weight_factor_i") is not None:
        factor = _decimal(cap["backfill_weight_factor_i"])
        if factor <= 0:
            raise ReportError("Коэффициент веса обратной засыпки должен быть положительным")
        backfill_base = _decimal(cap["backfill_weight_kn"]) / factor
        document.add_paragraph(
            f"Расчётный вес обратной засыпки: Gзас,I = γf·Gзас,осн = "
            f"{_fmt(factor)}·{_fmt(backfill_base)} = {_fmt(cap['backfill_weight_kn'])} кН. "
            f"Вес без коэффициента восстановлен из сохранённого итога."
        )

    document.add_heading("2. Несущая способность сваи по грунту", 1)
    if pile.get("gamma_c") is not None:
        document.add_paragraph(
            f"Коэффициент условий работы сваи γc = {_fmt(pile['gamma_c'])} "
            "(значение из настроек проекта, учтено в Fд)."
        )
    fd = _decimal(pile.get("Fd_kn"))
    gamma = _decimal(pile.get("gamma_cg"))
    gamma_n = _decimal(pile.get("gamma_n", 1))
    allowable = _decimal(pile.get("allowable_kn"))
    if gamma <= 0 or gamma_n <= 0:
        raise ReportError("Коэффициент надёжности свайного расчёта должен быть положительным")
    document.add_paragraph(
        f"Fд = {_fmt(fd)} кН; γc,g = {_fmt(gamma)}; γn = {_fmt(gamma_n)}; "
        f"допускаемая нагрузка Pдоп = Fд/(γc,g·γn) = {_fmt(fd)}/"
        f"({_fmt(gamma)}·{_fmt(gamma_n)}) = {_fmt(allowable)} кН."
    )
    document.add_paragraph("Прочность материала сваи в сохранённом расчёте не проверена; здесь приведена несущая способность по грунту.")
    if abs(fd / (gamma * gamma_n) - allowable) > Decimal("0.02"):
        document.add_paragraph("Проверка данных: сохранённая допускаемая нагрузка не совпадает с Fд/(γc,g·γn). Требуется пересчёт.")
    for name, label in (("tip_component_kn", "Сопротивление под остриём"), ("shaft_component_kn", "Сопротивление боковой поверхности"), ("R_kpa", "Расчётное сопротивление под остриём")):
        if pile.get(name) is not None:
            unit = "кПа" if name.endswith("kpa") else "кН"
            document.add_paragraph(f"{label}: {_fmt(pile[name])} {unit}.")
    segments = pile.get("segments") or []
    if segments:
        rows = []
        for item in segments:
            top = item.get("top_m")
            bottom = item.get("bottom_m")
            h = _decimal(bottom) - _decimal(top) if top is not None and bottom is not None else None
            rows.append((
                str(item.get("soil_number", "—")),
                f"{_fmt(top)}–{_fmt(bottom)}",
                _fmt(h),
                _fmt(item.get("middle_m")),
                _fmt(item.get("fi_kpa")),
                _fmt(item.get("fi_hi_kn_m")),
            ))
        _table(document, ("Грунт №", "Участок, м", "hᵢ, м", "Середина, м", "fᵢ, кПа", "fᵢhᵢ"), rows)

    document.add_heading("3. Размещение свай", 1)
    _table(document, ("Свая", "x, м", "y, м"), [
        (str(item.get("id", "—")), _fmt(item.get("x_m")), _fmt(item.get("y_m")))
        for item in snapshot["layout"]
    ])
    document.add_paragraph(f"Количество свай: {len(snapshot['layout'])}.")

    document.add_heading("4. Нагрузки и проверка свай", 1)
    n_piles = len(snapshot["layout"])
    positions = {str(item.get("id")): item for item in snapshot["layout"]}
    sum_x2 = sum((_decimal(item.get("x_m")) ** 2 for item in snapshot["layout"]), Decimal(0))
    for load in snapshot["loads"]:
        document.add_heading(f"Сочетание {load.get('combination', '—')}", 2)
        _table(document, ("Величина", "Значение"), [
            ("Nᵢ, кН", _fmt(load.get("N_I_kn"))),
            ("Mᵢ, кН·м", _fmt(load.get("M_I_knm"))),
            ("Tᵢ, кН", _fmt(load.get("T_I_kn"))),
            ("Nᵢᵢ, кН", _fmt(load.get("N_II_kn"))),
            ("Mᵢᵢ, кН·м", _fmt(load.get("M_II_knm"))),
            ("Tᵢᵢ, кН", _fmt(load.get("T_II_kn"))),
            ("N у подошвы ростверка, кН", _fmt(load.get("N_cap_base_I_kn"))),
            ("NΣ,I, кН", _fmt(load.get("N_total_I_kn"))),
            ("M на уровне ростверка, кН·м", _fmt(load.get("M_base_I_knm"))),
        ])
        if load.get("N_total_I_kn") is not None:
            document.add_paragraph(
                f"Nпод = Nᵢ + Gроств + Gгрунта = {_fmt(load.get('N_I_kn'))} + "
                f"{_fmt(cap.get('weight_kn'))} + {_fmt(cap.get('backfill_weight_kn', 0))} = "
                f"{_fmt(load.get('N_cap_base_I_kn', load['N_total_I_kn']))} кН. "
                f"NΣ,I = Nпод + n·Gсв = {_fmt(load.get('N_cap_base_I_kn', load['N_total_I_kn']))} + "
                f"{n_piles}·{_fmt(pile.get('self_weight_design_kn', 0))} = {_fmt(load['N_total_I_kn'])} кН."
            )
        if load.get("M_base_I_knm") is not None:
            document.add_paragraph(
                f"Для распределения по сваям принят момент на уровне ростверка M = {_fmt(load['M_base_I_knm'])} кН·м "
                f"при исходных Mᵢ = {_fmt(load.get('M_I_knm'))} кН·м и Tᵢ = {_fmt(load.get('T_I_kn'))} кН."
            )
        rows = []
        for item in (load.get("pile_forces") or []):
            x = positions.get(str(item.get("id")), {}).get("x_m")
            component = (f"{_fmt(load.get('M_base_I_knm'))}·{_fmt(x)}/{_fmt(sum_x2)}"
                         if x is not None and sum_x2 else "0")
            substitution = (f"{_fmt(load.get('N_total_I_kn'))}/{n_piles} + {component} "
                            f"= {_fmt(item.get('N_kn'))}")
            rows.append((str(item.get("id", "—")), _fmt(item.get("N_kn")),
                         _fmt(allowable), _check(item.get("ok")), substitution))
        document.add_paragraph("Проверка каждой сваи: Nᵢ = NΣ,I/n + M·xᵢ/Σxⱼ² ≤ Pдоп. Собственный вес всех свай уже включён в NΣ,I.")
        _table(document, ("Свая", "N, кН", "Pдоп, кН", "Проверка", "Подстановка, кН"), rows)
        document.add_paragraph(
            f"Nmax = {_fmt(load.get('max_N_kn'))} кН; Nmin = {_fmt(load.get('min_N_kn'))} кН; "
            f"проверка по осевой нагрузке: {_check(load.get('axial_ok'))}."
        )

    iterations = snapshot.get("iterations") or []
    if iterations:
        document.add_heading("5. Подбор длины сваи", 1)
        _table(document, ("Длина, м", "Грунт острия", "Fд, кН", "Pдоп, кН", "Статус", "Причина"), [
            (_fmt(item.get("length_m")), str(item.get("tip_soil_number", "—")),
             _fmt(item.get("Fd_kn")), _fmt(item.get("allowable_kn")),
             _check(item.get("status")), str(item.get("reason") or "—"))
            for item in iterations
        ])

    document.add_heading("6. Остальные проверки и ограничения", 1)
    checks = snapshot.get("checks") or {}
    _table(document, ("Проверка", "Статус"), [
        ("Прочность материала сваи", _check(checks.get("pile_material"))),
        ("Осадка", _check(checks.get("settlement"))),
        ("Горизонтальная нагрузка", _check(checks.get("horizontal"))),
        ("Прочность ростверка", _check(checks.get("cap_strength"))),
        ("Особые грунты", _check(checks.get("special_soils"))),
        ("Соседние сооружения", _check(checks.get("neighboring_structures"))),
    ])
    settlement = checks.get("settlement") or {}
    if isinstance(settlement, dict) and isinstance(settlement.get("result"), dict):
        document.add_heading("7. Расчёт осадки свайного куста", 1)
        document.add_paragraph(f"Статус: {_check(settlement.get('status'))}.")
        if isinstance(settlement.get("inputs"), dict):
            document.add_heading("Исходные данные осадки", 2)
            _table(document, ("Параметр", "Значение"), _detail_rows(settlement["inputs"]))
        result = settlement["result"]
        document.add_heading("Результаты осадки", 2)
        _table(document, ("Параметр", "Значение"), _detail_rows({k: v for k, v in result.items() if k != "elementary_layers"}))
        if result.get("elementary_layers"):
            document.add_heading("Послойное суммирование", 2)
            _table(document, ("Параметр", "Значение"), _detail_rows({"elementary_layers": result["elementary_layers"]}))
        if result.get("external_pressure_ii_kpa") is not None and result.get("equivalent_area_m2") is not None:
            components = _settlement_pressure_components(snapshot, result)
            external = None
            if components is not None:
                n_ii, cap_ii, cover_ii, n_piles, pile_ii = components
                external = n_ii + cap_ii + cover_ii + n_piles * pile_ii
                document.add_paragraph(
                    "Состав нагрузки на условную подошву: "
                    f"Nвнеш,II = NII + Gроств,II + Gзас,II + n·Gсв,II = "
                    f"{_fmt(n_ii)} + {_fmt(cap_ii)} + {_fmt(cover_ii)} + "
                    f"{n_piles}·{_fmt(pile_ii)} = {_fmt(external)} кН."
                )
            else:
                cases = result.get("cases") or []
                governing = result.get("governing_combination")
                case = next((item for item in cases if str(item.get("combination")) == str(governing)), None)
                saved = (case or {}).get("external_load_ii_kn")
                if saved is None:
                    saved = (settlement.get("inputs") or {}).get("external_load_ii_kn")
                if saved is not None:
                    external = _decimal(saved)
                    document.add_paragraph(
                        "Состав нагрузки на условную подошву: "
                        "Nвнеш,II = NII + Gроств,II + Gзас,II + n·Gсв,II; "
                        f"сохранённая сумма Nвнеш,II = {_fmt(external)} кН."
                    )
            document.add_paragraph(
                f"Давление от внешней нагрузки под условной подошвой: "
                f"pII = Nвнеш,II/Aусл = "
                + (f"{_fmt(external)}/{_fmt(result['equivalent_area_m2'])} = " if external is not None else "")
                + f"{_fmt(result.get('external_pressure_ii_kpa'))} кПа; "
                f"Aусл = {_fmt(result.get('equivalent_area_m2'))} м²."
            )
    cap_check = checks.get("cap_strength") or {}
    if isinstance(cap_check, dict) and isinstance(cap_check.get("result"), dict):
        document.add_heading("8. Прочность ростверка", 1)
        document.add_paragraph(f"Статус: {_check(cap_check.get('status'))}.")
        if isinstance(cap_check.get("inputs"), dict):
            document.add_heading("Исходные данные ростверка", 2)
            _table(document, ("Параметр", "Значение"), _detail_rows(cap_check["inputs"]))
        cap_result = cap_check["result"]
        document.add_paragraph(f"Общий результат: {_check(cap_result.get('status'))}.")
        for name, result in (cap_result.get("checks") or {}).items():
            document.add_heading(name, 2)
            _table(document, ("Параметр", "Значение"), _detail_rows(result))
    warnings = snapshot.get("warnings") or []
    if warnings:
        for warning in warnings:
            document.add_paragraph(str(warning), style="List Bullet")
    document.add_paragraph(f"Источник расчёта: {snapshot.get('source') or 'не указан'}.")
    document.add_paragraph("Чертежи и конструктивное армирование в этот отчёт не включены.")

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    document.save(target)
    return target
