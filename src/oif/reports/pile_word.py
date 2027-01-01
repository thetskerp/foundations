"""Word report for the saved pile foundation calculation.

The report presents values from the calculation snapshot. It does not derive
missing engineering checks or silently treat an unchecked condition as passed.
"""

from decimal import Decimal, InvalidOperation
from pathlib import Path
import re

from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from ..domain import Project
from ..pile_project import pile_snapshot_is_current
from ..pz_settlement import MODE_MASS, stress_formulas
from ..settlement_table import (SettlementTableError, format_settlement_cell, settlement_hc_description,
                                settlement_table_columns, settlement_table_display_rows,
                                settlement_table_headers, settlement_table_rows, settlement_table_word_widths)
from .common import ReportError, source_quantity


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
        "partial": "ЧАСТИЧНЫЙ РАСЧЁТ",
    }
    if isinstance(value, str):
        return names.get(value, value)
    return str(value)


def _validate(project: Project, snapshot: dict) -> None:
    if snapshot.get("kind") != "pile":
        raise ReportError("Выбранный снимок не является расчётом свайного фундамента")
    for key in ("foundation_number", "cap", "pile", "layout", "loads", "calculation_status"):
        if key not in snapshot:
            raise ReportError(f"В свайном расчёте отсутствует {key}")
    if not pile_snapshot_is_current(project, snapshot):
        raise ReportError("Исходные данные изменились после свайного расчёта; выполните расчёт повторно")
    if snapshot["calculation_status"] not in ("complete", "partial"):
        raise ReportError("Неизвестный статус свайного расчёта; выполните расчёт повторно")
    loads = snapshot["loads"]
    if not loads or len(loads) > 2 or any(load.get("combination") != 1 for load in loads):
        raise ReportError("Для свайного расчёта по ПЗ требуется первое сочетание; выполните расчёт повторно")
    if len(loads) == 2 and {load.get("moment_direction") for load in loads} != {"+", "−"}:
        raise ReportError("Не сохранены оба направления момента ±M; выполните расчёт повторно")
    if snapshot["calculation_status"] == "partial" and not _pending_checks(snapshot):
        raise ReportError("В частичном расчёте не сохранены незавершённые проверки; выполните расчёт повторно")
    block = snapshot.get("settlement_table")
    if block is not None:
        if block.get("stress_mode") == MODE_MASS and not isinstance(block.get("weight_breakdown"), dict):
            raise ReportError("В сравнительном расчёте отсутствует разбивка весов; выполните расчёт повторно")
        if block.get("status") not in ("calculated", "not_calculated"):
            raise ReportError("Неизвестный статус таблицы осадки свайного фундамента; выполните расчёт повторно")
        if block["status"] == "calculated" and (block.get("hc") is None or (block.get("settlement") or {}).get("total") is None):
            raise ReportError("В рассчитанной осадке отсутствует Hc или итог; выполните расчёт повторно")
        try:
            settlement_table_rows(block)
        except SettlementTableError as exc:
            raise ReportError(str(exc)) from exc


def _pending_checks(snapshot: dict) -> list[tuple[str, str, str]]:
    checks = snapshot.get("checks", {})
    return [(key, title, checks[key].get("reason") or "Причина не сохранена")
            for key, title in (("moment", "Учёт момента"), ("layout", "Схема размещения свай"))
            if checks.get(key, {}).get("status") in ("not_checked", "not_calculated", "fail")]


def _table(document, headers: tuple[str, ...], rows: list[tuple[str, ...]], *, widths=None, font_size=None) -> None:
    table = document.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"
    widths = widths or {2: (6, 11), 3: (2.4, 4, 10.6), 4: (2.7, 7, 3.8, 3.5),
                        5: (1.2, 2, 2, 2.8, 9), 6: (1.4, 3.1, 1.7, 2.4, 3.4, 5)}.get(len(headers))
    if len(headers) == 3 and headers[0] == "Свая":
        widths = (2, 7.5, 7.5)
    if len(headers) == 6 and headers[1] == "Свай / план":
        widths = (1.2, 2.1, 2.1, 2.1, 2.1, 7.4)
    elif len(headers) == 6 and headers[2] == "Fд, кН":
        widths = (1.3, 2.8, 2.8, 1.3, 3, 5.8)
    if widths:
        section = document.sections[-1]
        available = (section.page_width-section.left_margin-section.right_margin) / Cm(1)
        if sum(widths) > available:
            widths = tuple(width*available/sum(widths) for width in widths)
        table.autofit = False
        for column, width in zip(table.columns, widths):
            column.width = Cm(width)
    table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
    for cell, value in zip(table.rows[0].cells, headers):
        cell.text = value
        for run in cell.paragraphs[0].runs:
            run.bold = True
    for row in rows:
        for cell, value in zip(table.add_row().cells, row):
            cell.text = str(value)
    for row_index, row in enumerate(table.rows):
        row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        for index, cell in enumerate(row.cells):
            if widths:
                cell.width = Cm(widths[index])
            for paragraph in cell.paragraphs:
                paragraph.paragraph_format.space_before = Pt(1)
                paragraph.paragraph_format.space_after = Pt(1)
                paragraph.paragraph_format.line_spacing = 1
                if font_size is not None or len(headers) == 6:
                    for run in paragraph.runs:
                        run.font.size = Pt(font_size if font_size is not None else 9)
                if len(table.rows) <= 5 and row_index < len(table.rows) - 1:
                    paragraph.paragraph_format.keep_with_next = True
    for cell in table.rows[0].cells:
        fill = OxmlElement("w:shd")
        fill.set(qn("w:fill"), "EAEAEA")
        cell._tc.get_or_add_tcPr().append(fill)
    gap = document.add_paragraph()
    gap.paragraph_format.space_before = Pt(0)
    gap.paragraph_format.space_after = Pt(0)
    gap.paragraph_format.line_spacing = Pt(3)


def append_equation(document, text: str, *, native: bool = True):
    """Append an editable Word equation without evaluating its expression."""
    text = re.sub(r"\d+[.,]\d{7,}", lambda match: _fmt(match.group().replace(',', '.'), 6), text)
    paragraph = document.add_paragraph()
    if not native:
        paragraph.add_run(text)
        return paragraph
    section = document.sections[-1]
    available_cm = (section.page_width-section.left_margin-section.right_margin) / Cm(1)
    limit = max(40, int(available_cm*3.3))
    pieces = []
    for part in re.split(r"(?=[+;])", text.replace("\n", " ")):
        pieces.extend(re.split(r"(?=[·=])", part) if len(part) > limit else [part])
    lines, line = [], ""
    for part in pieces:
        if line and len(line + part) > limit:
            lines.append(line.strip())
            line = part
        else:
            line += part
    lines.append(line.strip())
    equation = OxmlElement("m:oMathPara")
    math = OxmlElement("m:oMath")
    array = OxmlElement("m:eqArr") if len(lines) > 1 else None
    for line in lines:
        expression = OxmlElement("m:e") if array is not None else math
        for token in re.split(r"([=+≤>])", line):
            if not token:
                continue
            run = OxmlElement("m:r")
            value = OxmlElement("m:t")
            value.set(qn("xml:space"), "preserve")
            value.text = token
            run.append(value)
            expression.append(run)
        if array is not None:
            array.append(expression)
    if array is not None:
        math.append(array)
    equation.append(math)
    paragraph._p.append(equation)
    return paragraph


def export_pile_word(project: Project, snapshot: dict | list[dict], path: str | Path) -> Path:
    """Export the selected pile foundations, validating every saved result."""
    snapshots = snapshot if isinstance(snapshot, list) else [snapshot]
    if not snapshots:
        raise ReportError("Не выбраны свайные расчёты для отчёта")
    for item in snapshots:
        _validate(project, item)
    if len({item["foundation_number"] for item in snapshots}) != len(snapshots):
        raise ReportError("Фундамент повторяется в списке свайных расчётов")
    document = Document()
    section = document.sections[0]
    section.page_width = Cm(21)
    section.page_height = Cm(29.7)
    section.top_margin = section.bottom_margin = Cm(2)
    section.left_margin = section.right_margin = Cm(2)
    normal = document.styles["Normal"]
    normal.font.name = "Times New Roman"
    normal.font.size = Pt(14)
    normal.paragraph_format.line_spacing = 1.5
    for name in ("Title", "Heading 1", "Heading 2"):
        document.styles[name].font.name = "Times New Roman"
        document.styles[name].font.color.rgb = RGBColor(0, 0, 0)
    for border in document.styles.element.xpath(".//w:pBdr"):
        border.getparent().remove(border)
    for index, item in enumerate(snapshots):
        restore_portrait = document.sections[-1].orientation == WD_ORIENT.LANDSCAPE
        if restore_portrait:
            section = document.add_section(WD_SECTION.NEW_PAGE)
            section.orientation = WD_ORIENT.PORTRAIT
            section.page_width, section.page_height = Cm(21), Cm(29.7)
            section.top_margin = section.bottom_margin = Cm(2)
            section.left_margin = section.right_margin = Cm(2)
        _append_pile_word(document, project, item, start_new_page=bool(index) and not restore_portrait)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    document.save(target)
    return target


def _source_value(quantity: dict | None) -> str:
    return source_quantity(quantity)


def _case_label(load: dict) -> str:
    label = str(load['combination'])
    return label + (f"; направление M {load['moment_direction']}" if load.get('moment_direction') else "")


def _conversion(load: dict, symbol: str, field: str, unit: str) -> str:
    source = load["source_loads"][symbol]
    if source is None:
        return "Не указана; в распределении осевых усилий не используется"
    factor = f"·{_fmt(load['conversion_tf_to_kn'])}" if source["unit"] in ("tf", "tf*m") else ""
    if str(source["value"]).strip().startswith("±"):
        raw = source_quantity(source).rsplit(" ", 1)[0]
        magnitude = _fmt(abs(_decimal(load[field])))
        result = f"{raw}{factor} = ±{magnitude} {unit}"
        return result + (f"; в проверке M = {_fmt(load[field])} {unit}" if symbol == "M" else "; справочно")
    return f"{_fmt(source['value'])}{factor} = {_fmt(load[field])} {unit}"


def _append_pile_word(document, project: Project, snapshot: dict, *, start_new_page: bool = False,
                      section_prefix: str | None = None, native_equations: bool = False) -> None:
    cap, pile = snapshot["cap"], snapshot["pile"]
    partial = snapshot["calculation_status"] == "partial"
    pending = _pending_checks(snapshot)
    moment_reason = next((reason for key, _, reason in pending if key == "moment"), "")
    fd, allowable = _decimal(pile["Fd_kn"]), _decimal(pile["allowable_kn"])
    gamma, gamma_n = _decimal(pile["gamma_cg"]), _decimal(pile["gamma_n"])
    if gamma <= 0 or gamma_n <= 0:
        raise ReportError("Коэффициенты надёжности свайного расчёта должны быть положительными")
    title = document.add_heading((f"{section_prefix} Фундамент №{snapshot['foundation_number']}" if section_prefix
                                  else "Расчёт свайного фундамента по ПЗ"), 2 if section_prefix else 0)
    title.paragraph_format.page_break_before = start_new_page
    if not section_prefix:
        document.add_paragraph(project.name)
    document.add_paragraph(f"Фундамент №{snapshot['foundation_number']}. Забивные висячие сваи; несущая способность определяется по таблицам.")
    if partial:
        document.add_paragraph("ЧАСТИЧНЫЙ РАСЧЁТ. Выполнены определение несущей способности сваи по грунту, предварительного числа свай и проверка только вертикальной силы N.")
        for key, title, reason in pending:
            document.add_paragraph(f"{title} не выполнен. {reason}" if key == "moment" else f"{title} не определена. {reason}")
        document.add_paragraph("Полный вывод о принятии свайного фундамента не сформирован.")
    else:
        document.add_paragraph("Выполнены определение несущей способности сваи по грунту, подбор числа и длины свай и проверка осевых усилий первого сочетания нагрузок задания.")

    def heading(number, text):
        return document.add_heading(f"{section_prefix + '.' if section_prefix else ''}{number} {text}",
                                    3 if section_prefix else 1)

    equation = lambda text: append_equation(document, text, native=native_equations)
    heading(1, "Геометрия фундамента и сваи")
    _table(document, ("Параметр", "Значение"), [
        ("Ростверк b × l × h, м", f"{_fmt(cap['width_m'])} × {_fmt(cap['length_m'])} × {_fmt(cap['thickness_m'])}"),
        ("Глубина подошвы ростверка d, м", _fmt(cap['depth_m'])),
        ("Сечение сваи a × a, м", f"{_fmt(pile['side_m'])} × {_fmt(pile['side_m'])}"),
        ("Рассматриваемая длина сваи L, м" if partial else "Принятая длина сваи L, м", _fmt(pile['length_m'])),
        ("Глубина острия от поверхности, м", _fmt(pile['tip_depth_m'])),
        ("Грунт под остриём", f"№{pile['tip_soil_number']}"),
        ("Заглубление в слой острия, м", _fmt(pile['tip_embedment_m'])),
        ("Расстояние между осями соседних свай, м", _fmt(snapshot['spacing_m'])),
    ])
    document.add_paragraph("Размеры ростверка получены от выбранного фундамента мелкого заложения. При удлинении площадь сечения сваи сохраняется.")
    heading(2, "Нагрузки задания")
    document.add_paragraph("Используется первое сочетание задания. Принято 1 тс = 10 кН и 1 тс·м = 10 кН·м.")
    for load in snapshot["loads"]:
        document.add_heading(f"Сочетание {_case_label(load)}", 3 if section_prefix else 2)
        document.add_paragraph(f"Запись {load['load_key']}. Источник: {load.get('load_source') or 'таблица задания'}.")
        _table(document, ("Величина", "В задании", "Перевод в расчётные единицы"), [
            (symbol, _source_value(load["source_loads"][symbol]), _conversion(load, symbol, field, unit))
            for symbol, field, unit in (("N", "N_kn", "кН"), ("M", "M_knm", "кН·м"), ("T", "T_kn", "кН"))
        ])
    document.add_paragraph("T приведена как исходная нагрузка; расчёт горизонтальной работы в этот подбор не входит. " +
                           ("M сохранён как исходная величина; его учёт отложен." if moment_reason else
                            "В распределении осевых усилий используются N и единственный момент M непосредственно из задания."))

    heading(3, "Несущая способность одиночной сваи")
    equation("Fд = γc·(γR,R·R·A + u·γR,f·Σfᵢhᵢ)")
    document.add_paragraph("R и fᵢ определяются по грунту и глубине от поверхности рельефа; hᵢ — длина участка ствола в слое.")
    _table(document, ("Параметр", "Значение"), [
        ("Коэффициент условий работы сваи γc", _fmt(pile['gamma_c'])),
        ("Коэффициент под остриём γR,R", _fmt(pile['gamma_r_tip'])),
        ("Коэффициент боковой поверхности γR,f", _fmt(pile['gamma_r_shaft'])),
        ("Сопротивление под остриём R, кПа", _fmt(pile['R_kpa'])),
        ("Площадь сечения A = a², м²", f"{_fmt(pile['side_m'])}² = {_fmt(pile['area_m2'])}"),
        ("Периметр ствола u = 4a, м", f"4·{_fmt(pile['side_m'])} = {_fmt(pile['perimeter_m'])}"),
    ])
    segments = pile["segments"]
    _table(document, ("Грунт №", "Участок, м", "hᵢ, м", "Середина, м", "fᵢ, кПа", "fᵢhᵢ, кН/м"), [
        (str(item['soil_number']), f"{_fmt(item['top_m'])}–{_fmt(item['bottom_m'])}",
         _fmt(_decimal(item['bottom_m']) - _decimal(item['top_m'])), _fmt(item['middle_m']),
         _fmt(item['fi_kpa']), _fmt(item['fi_hi_kn_m'])) for item in segments
    ])
    shaft_sum = sum((_decimal(item['fi_hi_kn_m']) for item in segments), Decimal(0))
    document.add_paragraph(f"Σfᵢhᵢ = {_fmt(shaft_sum)} кН/м.")
    equation(
        f"Fд = {_fmt(pile['gamma_c'])}·({_fmt(pile['gamma_r_tip'])}·{_fmt(pile['R_kpa'])}·{_fmt(pile['area_m2'])} + "
        f"{_fmt(pile['perimeter_m'])}·{_fmt(pile['gamma_r_shaft'])}·{_fmt(shaft_sum)}) = {_fmt(fd)} кН.")
    equation(
        f"Pдоп = Fд/(γc,g·γn) = {_fmt(fd)}/({_fmt(gamma)}·{_fmt(gamma_n)}) = {_fmt(allowable)} кН.")
    if abs(fd / (gamma * gamma_n) - allowable) > Decimal("0.02"):
        raise ReportError("Сохранённое Pдоп не совпадает с Fд/(γc,g·γn); выполните расчёт повторно")

    heading(4, "Предварительное число и план свай")
    loads = {load['combination']: load for load in snapshot['loads']}
    _table(document, ("Сочетание", "Подстановка n₀ = 1,2N/Fд", "До округления", "Вверх"), [
        (_case_label(item), f"1,2·{_fmt(loads[item['combination']]['N_kn'])}/{_fmt(fd)}",
         _fmt(item['raw']), str(item['rounded'])) for item in snapshot['preliminary_cases']
    ])
    document.add_paragraph(f"Предварительное число после округления вверх: n₀ = {snapshot['preliminary_pile_count']}. " +
                           (f"В вертикальной части число рассматриваемых свай: {len(snapshot['layout'])}; полный вывод о принятии не сформирован." if partial else
                            f"После проверки усилий число принятых свай: {len(snapshot['layout'])}."))
    if snapshot.get("layout_source"):
        document.add_paragraph(f"Источник плана: {snapshot['layout_source']}.")
    document.add_paragraph("Начало координат — в центре плана свай. Обозначения соответствуют ПЗ; моментное слагаемое использует координату y.")
    _table(document, ("Свая", "x, м", "y, м"), [
        (str(item['id']), _fmt(item['x_m']), _fmt(item['y_m'])) for item in snapshot['layout']
    ])
    sum_y2 = sum((_decimal(item['y_m']) ** 2 for item in snapshot['layout']), Decimal(0))
    document.add_paragraph("Σyⱼ² = " + " + ".join(f"({_fmt(item['y_m'])})²" for item in snapshot['layout']) + f" = {_fmt(sum_y2)} м².")

    heading(5, "Усилия в сваях и проверка")
    if sum_y2 == 0:
        document.add_paragraph("Вертикальная часть: Nᵢ = N/n. Выполняется проверка по вертикальной силе Nᵢ ≤ Pдоп.")
        if moment_reason:
            document.add_paragraph(f"Моментное слагаемое не вычисляется при Σyⱼ² = 0. {moment_reason}")
    else:
        document.add_paragraph("Nᵢ = N/n + M·yᵢ/Σyⱼ². Для каждой сваи проверяется 0 ≤ Nᵢ ≤ Pдоп. Знак момента и координаты учитывается при подстановке.")
    positions = {item['id']: item for item in snapshot['layout']}
    for load in snapshot['loads']:
        document.add_heading(f"Сочетание {_case_label(load)}", 3 if section_prefix else 2)
        rows = []
        for item in load['pile_forces']:
            y = positions[item['id']]['y_m']
            term = f" + {_fmt(load['M_knm'])}·({_fmt(y)})/{_fmt(sum_y2)}" if sum_y2 else ""
            substitution = f"{_fmt(load['N_kn'])}/{len(snapshot['layout'])}{term} = {_fmt(item['N_kn'])}"
            rows.append((str(item['id']), _fmt(item['N_kn']), _fmt(allowable), _check(item['ok']), substitution))
        _table(document, ("№", "Nᵢ, кН", "Pдоп, кН", "Проверка", "Подстановка, кН"), rows)
        label = "Проверка только по N" if partial else "Проверка осевых усилий"
        document.add_paragraph(f"Nmin = {_fmt(load['min_N_kn'])} кН; Nmax = {_fmt(load['max_N_kn'])} кН. {label}: {_check(load['axial_ok'])}.")
    if partial:
        document.add_paragraph("Итог: ЧАСТИЧНЫЙ РАСЧЁТ. Не завершены: " + "; ".join(title.lower() for _, title, _ in pending) + ". Проверка вертикальной силы не является полным подтверждением принятой схемы.")

    heading(6, "Подбор длины и числа свай")
    _table(document, ("L, м", "Грунт острия", "Fд, кН", "n₀", "Статус", "Причина"), [
        (_fmt(item['length_m']), str(item.get('tip_soil_number', '—')), _fmt(item.get('Fd_kn')),
         str(item.get('preliminary_pile_count', '—')), _check(item['status']), str(item.get('reason') or '—'))
        for item in snapshot['iterations']
    ])
    trials = [(item, trial, case) for item in snapshot['iterations'] for trial in item.get('layout_trials', [])
              for case in trial.get('cases') or [{}]]
    if trials:
        document.add_paragraph("Проверка планов свай из ПЗ:")
        _table(document, ("L, м", "Свай / план", "Сочетание", "Nmin, кН", "Nmax, кН", "Проверка"), [
            (_fmt(item['length_m']), f"{trial['count']} / {trial['plan_number']}", _case_label(case) if case else "—",
             _fmt(case.get('min_N_kn')), _fmt(case.get('max_N_kn')),
             _check(case['ok']) if case else _check({'status': 'rejected', 'reason': trial.get('reason', '')}))
            for item, trial, case in trials
        ])
    document.add_paragraph("При удлинении пересчитываются грунт под остриём, сопротивления R и fᵢ. Число свай под одним ростверком не превышает 6.")
    for warning in snapshot.get('warnings', []):
        document.add_paragraph(str(warning))
    if not section_prefix:
        document.add_paragraph(f"Источник методики: {snapshot.get('source') or 'ПЗ, раздел 4'}.")
        document.add_paragraph("В таблицах и подстановках несущей способности и усилий значения показаны до трёх знаков после запятой; расчёт выполнен с неокруглёнными промежуточными значениями.")
        document.add_paragraph("Область результата: несущая способность по грунту и осевые усилия по алгоритму ПЗ. Прочность материала сваи и прочность ростверка не проверяются.")
    if snapshot.get("settlement_table") is None:
        document.add_paragraph("Расчёт осадки в этот отчёт не входит.")
    else:
        _append_settlement_table(document, snapshot, section_prefix=section_prefix, native_equations=native_equations)


def _quantity_value(value):
    return value.get("value") if isinstance(value, dict) else None


def _append_mass_weights(document, snapshot: dict) -> None:
    block = snapshot["settlement_table"]
    weights, geometry = block["weight_breakdown"], block["geometry"]
    cap = snapshot["cap"]
    document.add_heading("Вес условного массива и замещение грунта", 2)
    document.add_paragraph("Сравнительный вариант по принятой пользователем схеме. СП 24, п. 7.4.9, исключает вес грунта внутри условного фундамента из σzp; включение этого веса ниже является отдельной сравнительной постановкой. Это не полный расчёт по СП 24 и не модель фактической выемки котлована.")
    document.add_paragraph("Ниже УГВ используется γб,эфф = γб − γw. Собственный вес грунта в объёме свай и ростверка заменяется весом бетона: ΔG = (γб,эфф − γгр,эфф)·A·h. Gгрунта уже содержит грунт в этих объёмах один раз, поэтому к нему прибавляются только ΔG, а не полные веса бетона.")
    f = lambda key: _fmt(weights[key], 6)
    area, n = _fmt(geometry["area_m2"], 6), _fmt(geometry["N_kn"], 6)
    pile_concrete = sum(_decimal(row['concrete_weight_kn']) for row in weights['pile_segments'])
    pile_soil = sum(_decimal(row['soil_weight_kn']) for row in weights['pile_segments'])
    cap_concrete = sum(_decimal(row['concrete_weight_kn']) for row in weights['cap_segments'])
    cap_soil = sum(_decimal(row['soil_weight_kn']) for row in weights['cap_segments'])
    _table(document, ("Величина", "Значение", "Формула или подстановка"), [
        ("γб, кН/м³", f("concrete_unit_weight_kn_m3"), "Заданный пользователем удельный вес бетона"),
        ("γw, кН/м³", f("water_unit_weight_kn_m3"), "Удельный вес воды; используется ниже УГВ"),
        ("Gгрунта, кН", f("soil_weight_kn"), f"Aусл·σzg,0 = {area}·{f('sigma_zg_base_kpa')}"),
        ("Gбетона свай с учётом УГВ, кН", _fmt(pile_concrete, 6), "Σγб,эфф·n·a²·h"),
        ("Gзаменённого сваями грунта, кН", _fmt(pile_soil, 6), "Σγгр,эфф·n·a²·h"),
        ("ΔGсвай, кН", f("pile_replacement_kn"), f"Gбетона свай − Gзаменённого грунта = {_fmt(pile_concrete, 6)} − {_fmt(pile_soil, 6)}"),
        ("Gбетона ростверка с учётом УГВ, кН", _fmt(cap_concrete, 6), f"Σγб,эфф·Aр·h; Aр = {_fmt(cap['width_m'], 6)}·{_fmt(cap['length_m'], 6)} м²"),
        ("Gзаменённого ростверком грунта, кН", _fmt(cap_soil, 6), "Σγгр,эфф·Aр·h"),
        ("ΔGростверка, кН", f("cap_replacement_kn"), f"Gбетона ростверка − Gзаменённого грунта = {_fmt(cap_concrete, 6)} − {_fmt(cap_soil, 6)}"),
        ("Gусл, кН", f("total_weight_kn"), f"Gгрунта + ΔGсвай + ΔGростверка = {f('soil_weight_kn')} + {f('pile_replacement_kn')} + {f('cap_replacement_kn')}"),
        ("pполное, кПа", f("full_pressure_kpa"), f"(N + Gусл)/Aусл = ({n} + {f('total_weight_kn')})/{area}"),
        ("pнетто, кПа", f("net_pressure_kpa"), f"pполное − σzg,0 = {f('full_pressure_kpa')} − {f('sigma_zg_base_kpa')}"),
    ], widths=(5, 4, 17.7), font_size=9)
    document.add_heading("Грунт условного массива от поверхности до острий", 2)
    _table(document, ("ИГЭ / вода", "Глубина, м", "h, м", "A, м²", "γгр, кН/м³", "Gгр, кН", "Подстановка Gгр = A·γгр·h"), [
        (f"ИГЭ-{row['soil_number']}" + ("; ниже УГВ" if row['submerged'] else ""),
         f"{_fmt(row['top_m'], 6)}–{_fmt(row['bottom_m'], 6)}", _fmt(row['thickness_m'], 6),
         _fmt(row['area_m2'], 6), _fmt(row['soil_gamma_kn_m3'], 6), _fmt(row['soil_weight_kn'], 6),
         f"{_fmt(row['area_m2'], 6)}·{_fmt(row['soil_gamma_kn_m3'], 6)}·{_fmt(row['thickness_m'], 6)}")
        for row in weights["soil_segments"]
    ], widths=(2, 3.8, 2, 2.4, 2.8, 3, 10.7), font_size=8.5)
    for key, title in (("pile_segments", "Замещение грунта сваями"), ("cap_segments", "Замещение грунта ростверком")):
        document.add_heading(title, 2)
        if key == "pile_segments" and weights[key]:
            first = weights[key][0]
            document.add_paragraph(f"Суммарная площадь сечений свай: n·a² = {first['count']}·{_fmt(first['single_area_m2'], 6)} = {_fmt(first['area_m2'], 6)} м².")
        _table(document, ("ИГЭ / вода", "Глубина, м", "h, м", "A, м²", "γгр, кН/м³", "γб,эфф, кН/м³", "Gгр, кН", "Gбетона, кН", "ΔG, кН", "Подстановка ΔG = (γб,эфф − γгр)·A·h"), [
            (f"ИГЭ-{row['soil_number']}" + ("; ниже УГВ" if row['submerged'] else ""),
             f"{_fmt(row['top_m'], 6)}–{_fmt(row['bottom_m'], 6)}", _fmt(row['thickness_m'], 6),
             _fmt(row['area_m2'], 6), _fmt(row['soil_gamma_kn_m3'], 6), _fmt(row['concrete_gamma_kn_m3'], 6),
             _fmt(row['soil_weight_kn'], 6), _fmt(row['concrete_weight_kn'], 6), _fmt(row['replacement_kn'], 6),
             f"({_fmt(row['concrete_gamma_kn_m3'], 6)} − {_fmt(row['soil_gamma_kn_m3'], 6)})·{_fmt(row['area_m2'], 6)}·{_fmt(row['thickness_m'], 6)}")
            for row in weights[key]
        ], widths=(2, 2.7, 1.3, 1.5, 2, 2, 2.1, 2.1, 2.1, 8.9), font_size=8.5)


def _append_conditional_resistance(document, snapshot: dict, *, native_equations=False,
                                    include_source=True) -> None:
    block = snapshot.get("conditional_resistance") or {}
    document.add_heading("Расчётное сопротивление грунта под условной подошвой", 2)
    document.add_paragraph("Проверка среднего давления под условной подошвой по расчётной схеме ПЗ. "
                           "Сопротивление R под остриём отдельной сваи использовано выше при определении Fд.")
    if block.get("status") not in ("pass", "fail") or not block.get("R") or not block.get("pressure"):
        document.add_paragraph("R под условной подошвой не рассчитано. " +
                               str(block.get("reason") or "Результат не сохранён; требуется повторный расчёт."))
        return
    document.add_paragraph(f"Грунт под условной подошвой: ИГЭ-{block.get('base_soil_number', '—')}.")
    parameters = block.get("parameters", [])
    middle = (len(parameters)+1)//2
    triples = lambda item: (item.get("symbol", ""), _fmt(item.get("value"), 6), item.get("unit", ""))
    _table(document, ("Обозначение", "Значение", "Единица", "Обозначение", "Значение", "Единица"), [
        triples(item) + (triples(parameters[index+middle]) if index+middle < len(parameters) else ("", "", ""))
        for index, item in enumerate(parameters[:middle])
    ], widths=(4, 5, 4, 4, 5, 4), font_size=11)
    for key in ("general", "gamma_above", "gamma_below", "d1", "R", "check"):
        formula = block.get("formulas", {}).get(key)
        if formula:
            append_equation(document, formula, native=native_equations)
    _table(document, ("Показатель", "Значение"), [
        ("Расчётное сопротивление под условной подошвой R, кПа", _fmt(block["R"]["value"], 6)),
        ("Среднее давление под условной подошвой p, кПа", _fmt(block["pressure"]["value"], 6)),
        ("Условие p ≤ R", _check(block["status"])),
    ], widths=(10, 6), font_size=11)
    if include_source and block.get("source"):
        document.add_paragraph(f"Источник: {block['source']}.")


def _append_settlement_table(document, snapshot: dict, *, section_prefix: str | None = None,
                             native_equations: bool = False) -> None:
    paragraph_start = len(document.paragraphs)
    block = snapshot["settlement_table"]
    geometry = block.get("geometry") or {}
    calculated = block["status"] == "calculated"
    settlement = block.get("settlement") or {}
    mass = block.get("stress_mode") == MODE_MASS
    section = document.add_section(WD_SECTION.NEW_PAGE)
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = Cm(29.7), Cm(21)
    section.top_margin = section.bottom_margin = Cm(1.5)
    section.left_margin = section.right_margin = Cm(1.5)
    document.add_heading(f"{section_prefix + '.' if section_prefix else ''}7 Осадка основания условного фундамента",
                         3 if section_prefix else 1)
    document.add_paragraph("Статус осадки: " + ("РАССЧИТАНА ПО ОБЩЕЙ ТАБЛИЦЕ." if calculated else "НЕ РАССЧИТАНА."))
    if block.get("reason"):
        document.add_paragraph(str(block["reason"]))
    b_group, l_group = geometry.get("pile_group_width_m"), geometry.get("pile_group_length_m")
    phi, spread = geometry.get("phi_average_deg"), geometry.get("spread_c_m")
    width, length, area = geometry.get("width_m"), geometry.get("length_m"), geometry.get("area_m2")
    n, pressure = geometry.get("N_kn"), geometry.get("pressure_kpa")
    _table(document, ("Величина", "Значение", "Формула или источник"), [
        ("Размеры группы свай bгр × lгр, м", f"{_fmt(b_group)} × {_fmt(l_group)}", "Габарит по наружным граням крайних свай"),
        ("Средний угол φср, град", _fmt(phi), "φср = Σφᵢhᵢ/Σhᵢ"),
        ("Расширение c, м", _fmt(spread), f"c = L·tg(φср/4) = {_fmt(snapshot['pile']['length_m'])}·tg({_fmt(phi)}/4)"),
        ("Условные размеры bусл × lусл, м", f"{_fmt(width)} × {_fmt(length)}", f"bусл = {_fmt(b_group)} + 2·{_fmt(spread)}; lусл = {_fmt(l_group)} + 2·{_fmt(spread)}"),
        ("Условная площадь Aусл, м²", _fmt(area), f"Aусл = bусл·lусл = {_fmt(width)}·{_fmt(length)}"),
        ("Глубина условной подошвы, м", _fmt(geometry.get("base_depth_m")), "Уровень нижних концов свай, от поверхности"),
        ("Вертикальная нагрузка N, кН", _fmt(n), "Первое сочетание задания; Gусл показан отдельно" if mass else "Первое сочетание задания; собственные веса отдельно не добавляются"),
        ("Давление pусл, кПа", _fmt(pressure),
         f"pусл = (N + Gусл)/Aусл = ({_fmt(n)} + {_fmt(block['weight_breakdown']['total_weight_kn'])})/{_fmt(area)}" if mass else f"pусл = N/Aусл = {_fmt(n)}/{_fmt(area)}"),
        ("Природное напряжение на подошве σzg,0, кПа", _fmt(geometry.get("sigma_zg_base_kpa")), "Сохранённое значение расчёта"),
        ("Шаг таблицы h, м", _fmt(geometry.get("step_m")), f"h = {_fmt(geometry.get('step_fraction'))}·bусл; геологические границы выделяются отдельно"),
        ("Диапазон таблицы ниже острия, м", _fmt(geometry.get("range_depth_m")), "Диапазон представленных напряжений; Hc указывается отдельно"),
        ("Hc, м", _fmt(_quantity_value(block.get("hc"))), settlement_hc_description(block)),
    ], widths=(7, 4, 15.7), font_size=9)
    if mass:
        _append_mass_weights(document, snapshot)
    _append_conditional_resistance(document, snapshot, native_equations=native_equations,
                                    include_source=not section_prefix)
    if mass:
        trailing = document.paragraphs[-1]
        if not trailing.text and trailing.paragraph_format.line_spacing == Pt(3):
            trailing._p.getparent().remove(trailing._p)
        heading = document.add_heading("Напряжения и осадка сравнительного варианта", 2)
        heading.paragraph_format.page_break_before = True
    document.add_paragraph("z отсчитывается от условной подошвы на уровне острия. Средние напряжения относятся к слою над соответствующей границей.")
    columns = settlement_table_columns(block)
    rows = settlement_table_display_rows(block)
    if rows:
        _table(document, settlement_table_headers(block), [
            tuple(format_settlement_cell(value, column) for column, value in zip(columns, row))
            for row in rows
        ], widths=settlement_table_word_widths(block), font_size=8.5)
    else:
        document.add_paragraph("Сохранённая таблица напряжений отсутствует.")
    document.add_paragraph("При z = 0 высота hᵢ = 0; средние напряжения отсутствуют. На геологической границе вид грунта и Eᵢ относятся к расположенному выше элементарному слою.")
    formulas = stress_formulas(block.get("stress_mode"))
    if mass:
        document.add_paragraph(f"Сравнительный вариант 2: {formulas['sigma_zp']}; {formulas['sigma_zy']}; s = ΣΔsᵢ; {formulas['delta_s']}. Напряжения и Eᵢ приводятся к одним единицам. Второе слагаемое с Eе не добавляется.")
        document.add_paragraph("Для автоматического поиска Hc используется σzp − σzy = α·pнетто, а не полное σzp; минимальная Hc и границы целых слоёв сохраняются.")
    else:
        document.add_paragraph(f"Расчёт по лекции №5, PDF с. 6: {formulas['sigma_zp']}; s = ΣΔsᵢ; {formulas['delta_s']}. Напряжения и Eᵢ в формуле приводятся к одним единицам.")
    document.add_paragraph(("Расчёт относится к осадке основания под условной подошвой по сравнительной схеме. " if mass else "Расчёт относится к осадке основания под условной подошвой по учебной схеме. ") + "Сжатие стволов и продавливание свай в эту сумму не входят.")
    increments = [layer for layer in settlement.get("layers", []) if layer.get("settlement") is not None]
    if increments:
        _table(document, ("Грунт", "zверх, м", "zниз, м", "Δsᵢ, мм"), [
            (f"ИГЭ-{layer['soil']}", _fmt(layer["z_top_m"]), _fmt(layer["z_bottom_m"]),
             _fmt(_decimal(_quantity_value(layer.get("settlement"))) * 1000) if layer.get("settlement") is not None else "—")
            for layer in settlement.get("layers", [])
        ], widths=(3, 3, 3, 4), font_size=9)
    raw_total = _quantity_value(settlement.get("raw_total"))
    if raw_total is not None and not calculated:
        substitution = " + ".join(f"({_fmt(_decimal(_quantity_value(layer['settlement'])) * 1000)})" for layer in increments)
        document.add_paragraph(f"Промежуточная сумма ΣΔsᵢ = {substitution} = {_fmt(_decimal(raw_total) * 1000)} мм. Значение не принято как итоговая осадка.")
    total = _quantity_value(settlement.get("total"))
    document.add_paragraph("Итоговая осадка s: " + (f"{_fmt(_decimal(total) * 1000)} мм." if calculated else "НЕ РАССЧИТАНА; численное значение не назначено."))
    if block.get("source"):
        source_note = document.add_paragraph(f"Источник: {block['source']}.")
        for run in source_note.runs:
            run.font.size = Pt(9)
    for paragraph in document.paragraphs[paragraph_start + 1:]:
        paragraph.paragraph_format.space_after = Pt(2)
