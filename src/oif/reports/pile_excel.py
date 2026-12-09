"""Excel report for a saved pile-foundation calculation snapshot."""

from decimal import Decimal, InvalidOperation
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from ..domain import Project
from ..project_io import input_fingerprint
from .common import ReportError

NAVY = "203955"
PALE = "EAF2F8"
GOOD = "E2F0D9"
BAD = "FCE8E6"
LINE = Side(style="thin", color="C6D3DF")
BORDER = Border(left=LINE, right=LINE, top=LINE, bottom=LINE)


def _decimal(value) -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ReportError(f"Некорректное число в свайном расчёте: {value!r}") from exc


def _number(value):
    if value is None or value == "":
        return "—"
    try:
        return float(_decimal(value))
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


def _detail_rows(value, prefix=""):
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
        return [(prefix, "ДА" if value else "НЕТ")]
    if value is None:
        return [(prefix, "—")]
    if prefix.endswith(".status"):
        return [(prefix, _check(value))]
    return [(prefix, _number(value))]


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


def _sheet(book: Workbook, name: str, title: str, columns: tuple[int, ...]):
    sheet = book.create_sheet(name)
    sheet.sheet_view.showGridLines = False
    sheet.freeze_panes = "A4"
    sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(columns))
    cell = sheet.cell(1, 1, title)
    cell.font = Font(name="Arial", size=15, bold=True, color=NAVY)
    cell.alignment = Alignment(vertical="center")
    sheet.row_dimensions[1].height = 30
    for index, width in enumerate(columns, 1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    return sheet


def _row(sheet, values, *, header=False, status=False):
    row = sheet.max_row + 1
    for column, value in enumerate(values, 1):
        cell = sheet.cell(row, column, value)
        cell.border = BORDER
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        cell.font = Font(name="Arial", size=10, bold=header, color="FFFFFF" if header else "1F2937")
        if header:
            cell.fill = PatternFill("solid", fgColor=NAVY)
        elif status:
            cell.fill = PatternFill("solid", fgColor=GOOD if str(value).upper() == "ВЫПОЛНЕНО" else BAD)
    sheet.row_dimensions[row].height = 30 if header else 25


def _section(sheet, title: str, columns: int):
    row = sheet.max_row + 2
    sheet.merge_cells(start_row=row, start_column=1, end_row=row, end_column=columns)
    cell = sheet.cell(row, 1, title)
    cell.font = Font(name="Arial", size=11, bold=True, color=NAVY)
    cell.fill = PatternFill("solid", fgColor=PALE)
    sheet.row_dimensions[row].height = 23


def export_pile_excel(project: Project, snapshot: dict, path: str | Path) -> Path:
    """Export pile input, load distribution and check statuses without recalculation."""
    _validate(project, snapshot)
    cap = snapshot["cap"]
    pile = snapshot["pile"]
    width = _decimal(cap.get("width_m"))
    length = _decimal(cap.get("length_m"))
    thickness = _decimal(cap.get("thickness_m"))
    fd = _decimal(pile.get("Fd_kn"))
    gamma = _decimal(pile.get("gamma_cg"))
    gamma_n = _decimal(pile.get("gamma_n", 1))
    allowable = _decimal(pile.get("allowable_kn"))
    if gamma <= 0 or gamma_n <= 0:
        raise ReportError("Коэффициент надёжности свайного расчёта должен быть положительным")
    if cap.get("backfill_weight_factor_i") is not None and _decimal(cap["backfill_weight_factor_i"]) <= 0:
        raise ReportError("Коэффициент веса обратной засыпки должен быть положительным")

    book = Workbook()
    book.remove(book.active)
    book.properties.title = f"Предварительный подбор свайного куста №{snapshot['foundation_number']} — {project.name}"
    book.properties.subject = "Предварительный подбор свайного куста по сохранённому снимку"
    book.properties.creator = "OIF Foundations"

    summary = _sheet(book, "01 Сводка", f"Предварительный подбор свайного куста №{snapshot['foundation_number']}", (39, 21, 21, 65))
    _row(summary, ("Параметр", "Значение", "Единица", "Подстановка или источник"), header=True)
    for values in (
        ("Объект", project.name, "", "Исходные данные проекта"),
        ("Ширина ростверка b", _number(width), "м", "Выбранный фундамент мелкого заложения"),
        ("Длина ростверка l", _number(length), "м", "Выбранный фундамент мелкого заложения"),
        ("Толщина ростверка h", _number(thickness), "м", "Принято для курсового расчёта"),
        ("Глубина подошвы d", _number(cap.get("depth_m")), "м", "Выбранный фундамент"),
        ("Площадь ростверка A", _number(width * length), "м²", f"A = {_number(width)} × {_number(length)}"),
        ("Объём ростверка V", _number(width * length * thickness), "м³", f"V = {_number(width * length)} × {_number(thickness)}"),
        ("Вес ростверка", _number(cap.get("weight_kn")), "кН", (
            f"G = V × γ × γᵢ = {_number(width * length * thickness)} × "
            f"{_number(cap['unit_weight_kn_m3'])} × {_number(cap['weight_factor_i'])}"
            if cap.get("unit_weight_kn_m3") is not None and cap.get("weight_factor_i") is not None
            else "Значение расчётного ядра")),
        ("Коэффициент γf засыпки", _number(cap.get("backfill_weight_factor_i")), "", "СП 20.13330, табл. 7.1"),
        ("Вес засыпки без γf", (
            _number(_decimal(cap["backfill_weight_kn"]) / _decimal(cap["backfill_weight_factor_i"]))
            if cap.get("backfill_weight_kn") is not None and cap.get("backfill_weight_factor_i") is not None
            and _decimal(cap["backfill_weight_factor_i"]) > 0 else "—"),
         "кН", "Восстановлен из сохранённого расчётного веса и γf"),
        ("Вес грунта над ростверком", _number(cap.get("backfill_weight_kn")), "кН", (
            f"Gзас,I = γf×Gзас,осн = {_number(cap['backfill_weight_factor_i'])}×"
            f"{_number(_decimal(cap['backfill_weight_kn']) / _decimal(cap['backfill_weight_factor_i']))}"
            if cap.get("backfill_weight_kn") is not None and cap.get("backfill_weight_factor_i") is not None
            and _decimal(cap["backfill_weight_factor_i"]) > 0 else "Расчётное ядро; слагаемое NΣ,I")),
        ("Сечение сваи", _number(pile.get("side_m")), "м", "Квадратная свая, сторона сечения"),
        ("Длина сваи", _number(pile.get("length_m")), "м", "Подобранный вариант"),
        ("Вес одной сваи для I группы", _number(pile.get("self_weight_design_kn")), "кН", (
            f"Gсв = a²×L×γ×γᵢ = {_number(pile.get('side_m'))}²×{_number(pile.get('length_m'))}×"
            f"{_number(cap.get('unit_weight_kn_m3'))}×{_number(pile.get('self_weight_factor_i', 1))}"
            if pile.get("self_weight_design_kn") is not None else "В старом снимке не сохранён")),
        ("Глубина острия", _number(pile.get("tip_depth_m")), "м", "Значение расчётного ядра"),
        ("Грунт острия", pile.get("tip_soil_number", "—"), "№", "Геологический разрез"),
        ("Коэффициент условий работы сваи γc", _number(pile.get("gamma_c")), "", "Значение из настроек проекта, учтено в Fд"),
        ("Несущая способность Fд по грунту", _number(fd), "кН", "Результат расчёта отдельной сваи по грунту"),
        ("Сопротивление под остриём", _number(pile.get("tip_component_kn")), "кН", "Результат расчёта отдельной сваи"),
        ("Сопротивление боковой поверхности", _number(pile.get("shaft_component_kn")), "кН", "Результат расчёта отдельной сваи"),
        ("R под остриём", _number(pile.get("R_kpa")), "кПа", "Грунт под остриём"),
        ("Коэффициент γc,g", _number(gamma), "", "Пункт 7.1.11 СП 24"),
        ("Коэффициент γn", _number(gamma_n), "", "Пункт 7.1.11 СП 24"),
        ("Допускаемая нагрузка Pдоп", _number(allowable), "кН", f"Pдоп = Fд/(γc,g·γn) = {_number(fd)}/({_number(gamma)}×{_number(gamma_n)})"),
        ("Количество свай", len(snapshot["layout"]), "шт.", "Фактическая схема размещения"),
    ):
        _row(summary, values)
    if abs(fd / (gamma * gamma_n) - allowable) > Decimal("0.02"):
        _row(summary, ("Контроль данных", "ТРЕБУЕТСЯ ПЕРЕСЧЁТ", "", "Сохранённое Pдоп не совпадает с Fд/(γc,g·γn)"))
    _section(summary, "Проверки", 4)
    checks = snapshot.get("checks") or {}
    for label, key in (("Прочность материала сваи", "pile_material"), ("Осадка", "settlement"),
                       ("Горизонтальная нагрузка", "horizontal"), ("Прочность ростверка", "cap_strength"),
                       ("Особые грунты", "special_soils"), ("Соседние сооружения", "neighboring_structures")):
        _row(summary, (label, _check(checks.get(key)), "", "Статус расчётного ядра"))

    loads = _sheet(book, "02 Нагрузки", "Сочетания и усилия в сваях", (17, 26, 22, 22, 24, 50))
    _row(loads, ("Сочетание", "Показатель", "Значение", "Единица", "Проверка", "Подстановка или пояснение"), header=True)
    n_piles = len(snapshot["layout"])
    sum_x2 = sum((_decimal(item.get("x_m")) ** 2 for item in snapshot["layout"]), Decimal(0))
    for load in snapshot["loads"]:
        combination = load.get("combination", "—")
        for label, key, unit in (
            ("Nᵢ", "N_I_kn", "кН"), ("Mᵢ", "M_I_knm", "кН·м"), ("Tᵢ", "T_I_kn", "кН"),
            ("Nᵢᵢ", "N_II_kn", "кН"), ("Mᵢᵢ", "M_II_knm", "кН·м"), ("Tᵢᵢ", "T_II_kn", "кН"),
            ("Nпод,I", "N_cap_base_I_kn", "кН"), ("NΣ,I", "N_total_I_kn", "кН"),
            ("M ростверка", "M_base_I_knm", "кН·м"),
            ("Nmax", "max_N_kn", "кН"), ("Nmin", "min_N_kn", "кН"),
        ):
            explanation = "Исходная нагрузка" if key in ("N_I_kn", "M_I_knm", "T_I_kn", "N_II_kn", "M_II_knm", "T_II_kn") else "Результат расчётного ядра"
            if key == "N_cap_base_I_kn":
                explanation = (f"Nпод = Nᵢ + Gроств + Gгрунта = {_number(load.get('N_I_kn'))} + "
                               f"{_number(cap.get('weight_kn'))} + {_number(cap.get('backfill_weight_kn', 0))} кН")
            if key == "N_total_I_kn":
                explanation = (f"NΣ,I = Nпод + n×Gсв = "
                               f"{_number(load.get('N_cap_base_I_kn', load.get('N_total_I_kn')))} + "
                               f"{n_piles}×{_number(pile.get('self_weight_design_kn', 0))} кН")
            if key == "M_base_I_knm":
                explanation = f"Mᵢ = {_number(load.get('M_I_knm'))} кН·м; Tᵢ = {_number(load.get('T_I_kn'))} кН"
            _row(loads, (combination, label, _number(load.get(key)), unit, _check(load.get("axial_ok")) if key == "max_N_kn" else "", explanation))
        _section(loads, f"Сочетание {combination}: усилия по сваям", 6)
        _row(loads, ("Свая", "x, м", "y, м", "N, кН", "Pдоп, кН", "Проверка и подстановка"), header=True)
        positions = {str(item.get("id")): item for item in snapshot["layout"]}
        for item in load.get("pile_forces") or []:
            position = positions.get(str(item.get("id")), {})
            x = position.get("x_m")
            moment_term = (f"{_number(load.get('M_base_I_knm'))}×{_number(x)}/{_number(sum_x2)}"
                           if x is not None and sum_x2 else "0")
            substitution = (f"Nᵢ = NΣ,I/n + Mxᵢ/Σxⱼ² = "
                            f"{_number(load.get('N_total_I_kn'))}/{n_piles} + {moment_term} "
                            f"= {_number(item.get('N_kn'))} кН")
            _row(loads, (str(item.get("id", "—")), _number(position.get("x_m")), _number(position.get("y_m")),
                         _number(item.get("N_kn")), _number(allowable), f"{_check(item.get('ok'))}; {substitution}"))
            loads.row_dimensions[loads.max_row].height = 58

    selection = _sheet(book, "03 Подбор", "Подбор сваи и сопротивление по слоям", (16, 20, 20, 20, 22, 65))
    _row(selection, ("Длина, м", "Грунт острия", "Fд, кН", "Pдоп, кН", "Статус", "Причина"), header=True)
    for item in snapshot.get("iterations") or []:
        _row(selection, (_number(item.get("length_m")), item.get("tip_soil_number", "—"),
                         _number(item.get("Fd_kn")), _number(item.get("allowable_kn")),
                         _check(item.get("status")), str(item.get("reason") or "—")))
    _section(selection, "Сопротивление на боковой поверхности", 6)
    _row(selection, ("Грунт №", "Верх, м", "Низ, м", "Середина, м", "fᵢ, кПа", "fᵢhᵢ"), header=True)
    for item in pile.get("segments") or []:
        _row(selection, (item.get("soil_number", "—"), _number(item.get("top_m")), _number(item.get("bottom_m")),
                         _number(item.get("middle_m")), _number(item.get("fi_kpa")), _number(item.get("fi_hi_kn_m"))))

    notes = _sheet(book, "04 Примечания", "Область выполненного расчёта", (36, 100))
    _row(notes, ("Позиция", "Содержание"), header=True)
    _row(notes, ("Источник", str(snapshot.get("source") or "не указан")))
    if cap.get("backfill_assumption"):
        _row(notes, ("Грунт над ростверком", str(cap["backfill_assumption"])))
    for label, key in (("Прочность материала сваи", "pile_material"), ("Осадка", "settlement"),
                       ("Горизонтальная нагрузка", "horizontal"), ("Прочность ростверка", "cap_strength"),
                       ("Особые грунты", "special_soils"), ("Соседние сооружения", "neighboring_structures")):
        _row(notes, (label, _check(checks.get(key))))
    for warning in snapshot.get("warnings") or []:
        _row(notes, ("Предупреждение", str(warning)))
    _row(notes, ("Область", "Предварительный подбор свайного куста по несущей способности грунта и осевым усилиям."))
    _row(notes, ("Ограничение", "Чертежи и конструктивное армирование в книгу не включены. Отсутствующие обязательные проверки обозначены как НЕ ПРОВЕРЕНО."))
    _row(notes, ("Ограничение", "Прочность материала сваи в сохранённом расчёте не проверена; Fд определено только по грунту."))

    for key, sheet_name, title in (("settlement", "05 Осадка", "Расчёт осадки свайного куста"),
                                    ("cap_strength", "06 Ростверк", "Прочность ростверка")):
        check = checks.get(key) or {}
        if not isinstance(check, dict) or not isinstance(check.get("result"), dict):
            continue
        detail = _sheet(book, sheet_name, title, (38, 67, 25))
        _row(detail, ("Раздел", "Параметр", "Значение"), header=True)
        _row(detail, ("Проверка", "Статус", _check(check.get("status"))))
        if isinstance(check.get("inputs"), dict):
            for name, value in _detail_rows(check["inputs"]):
                _row(detail, ("Исходные данные", name, value))
        result = check["result"]
        for name, value in _detail_rows(result):
            _row(detail, ("Результат", name, value))
        if key == "settlement" and result.get("equivalent_area_m2") is not None:
            components = _settlement_pressure_components(snapshot, result)
            external = None
            if components is not None:
                n_ii, cap_ii, cover_ii, n_piles, pile_ii = components
                external = n_ii + cap_ii + cover_ii + n_piles * pile_ii
                substitution = (f"{_number(n_ii)} + {_number(cap_ii)} + {_number(cover_ii)} + "
                                f"{n_piles}×{_number(pile_ii)} = {_number(external)} кН")
            else:
                cases = result.get("cases") or []
                governing = result.get("governing_combination")
                case = next((item for item in cases if str(item.get("combination")) == str(governing)), None)
                saved = (case or {}).get("external_load_ii_kn")
                if saved is None:
                    saved = (check.get("inputs") or {}).get("external_load_ii_kn")
                if saved is not None:
                    external = _decimal(saved)
                    substitution = f"Сохранённая сумма: {_number(external)} кН"
                else:
                    substitution = "Состав суммы приведён в результатах расчёта"
            _row(detail, ("Подстановка", "Nвнеш,II = NII + Gроств,II + Gзас,II + n×Gсв,II", substitution))
            _row(detail, ("Подстановка", "Aусл, м²", _number(result["equivalent_area_m2"])))
            if result.get("external_pressure_ii_kpa") is not None:
                pressure = _number(result["external_pressure_ii_kpa"])
                if external is not None:
                    _row(detail, ("Подстановка", "Nвнеш,II/Aусл = pII",
                                  f"{_number(external)}/{_number(result['equivalent_area_m2'])} = {pressure} кПа"))
                _row(detail, ("Подстановка", "pII = Nвнеш,II/Aусл, кПа", pressure))

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    book.save(target)
    return target
