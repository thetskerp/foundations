"""Excel report for a saved pile-foundation calculation snapshot."""

from decimal import Decimal, InvalidOperation
from pathlib import Path
from textwrap import wrap

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from ..domain import Project
from ..pile_project import pile_snapshot_is_current
from ..pz_settlement import MODE_MASS, stress_formulas
from ..settlement_table import (SETTLEMENT_TABLE_PLACES, SettlementTableError, settlement_hc_description,
                                settlement_table_columns, settlement_table_display_rows,
                                settlement_table_headers, settlement_table_rows)
from .common import ReportError, source_quantity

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


def _formula_number(value) -> str:
    """Keep substitution text readable without changing numeric worksheet values."""
    if value is None or value == "":
        return "—"
    return f"{_decimal(value):.6f}".rstrip("0").rstrip(".").replace(".", ",") or "0"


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
            for key, title in (("moment", "Проверка момента"), ("layout", "Схема размещения свай"))
            if checks.get(key, {}).get("status") in ("not_checked", "not_calculated", "fail")]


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
    lines = 1
    for column, value in enumerate(values, 1):
        cell = sheet.cell(row, column, value)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            cell.number_format = "0" if isinstance(value, int) else "0.000"
        cell.border = BORDER
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        cell.font = Font(name="Arial", size=10, bold=header, color="FFFFFF" if header else "1F2937")
        if header:
            cell.fill = PatternFill("solid", fgColor=NAVY)
        elif status:
            cell.fill = PatternFill("solid", fgColor=GOOD if str(value).upper() == "ВЫПОЛНЕНО" else BAD)
        width = max(6, int(sheet.column_dimensions[get_column_letter(column)].width) - 3)
        lines = max(lines, sum(max(1, len(wrap(part, width=width))) for part in str(value).split("\n")))
    sheet.row_dimensions[row].height = max(30 if header else 25, lines * 14 + 8)


def _section(sheet, title: str, columns: int):
    row = sheet.max_row + 2
    sheet.merge_cells(start_row=row, start_column=1, end_row=row, end_column=columns)
    cell = sheet.cell(row, 1, title)
    cell.font = Font(name="Arial", size=11, bold=True, color=NAVY)
    cell.fill = PatternFill("solid", fgColor=PALE)
    sheet.row_dimensions[row].height = 23


def export_pile_excel(project: Project, snapshot: dict | list[dict], path: str | Path) -> Path:
    """Export one workbook for precisely the selected pile foundations."""
    snapshots = snapshot if isinstance(snapshot, list) else [snapshot]
    if not snapshots:
        raise ReportError("Не выбраны свайные расчёты для отчёта")
    for item in snapshots:
        _validate(project, item)
    if len({item["foundation_number"] for item in snapshots}) != len(snapshots):
        raise ReportError("Фундамент повторяется в списке свайных расчётов")
    book = Workbook()
    book.remove(book.active)
    book.properties.title = f"Свайные фундаменты — {project.name}"
    book.properties.subject = "Расчёт выбранных свайных фундаментов по сохранённым результатам"
    book.properties.creator = "OIF Foundations"
    for item in snapshots:
        prefix = f"Ф{item['foundation_number']} " if len(snapshots) > 1 else ""
        _append_pile_excel(book, project, item, prefix)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    book.save(target)
    return target


def _source_value(quantity: dict | None) -> str:
    if quantity is None:
        return "—"
    if str(quantity['value']).strip().startswith('±'):
        return source_quantity(quantity)
    units = {"tf": "тс", "tf*m": "тс·м", "kN": "кН", "kN*m": "кН·м"}
    return f"{_number(quantity['value'])} {units.get(quantity['unit'], quantity['unit'])}"


def _case_label(load: dict):
    return (f"{load['combination']}; направление M {load['moment_direction']}"
            if load.get('moment_direction') else load['combination'])


def _append_pile_excel(book, project: Project, snapshot: dict, prefix: str) -> None:
    def sheet(name, title, columns):
        return _sheet(book, prefix + name, title, columns)

    cap, pile = snapshot['cap'], snapshot['pile']
    partial = snapshot['calculation_status'] == 'partial'
    pending = _pending_checks(snapshot)
    pending_reason = '; '.join(reason for _, _, reason in pending)
    moment_reason = next((reason for key, _, reason in pending if key == 'moment'), '')
    fd, allowable = _decimal(pile['Fd_kn']), _decimal(pile['allowable_kn'])
    gamma, gamma_n = _decimal(pile['gamma_cg']), _decimal(pile['gamma_n'])
    if gamma <= 0 or gamma_n <= 0:
        raise ReportError("Коэффициенты надёжности свайного расчёта должны быть положительными")
    if abs(fd / (gamma * gamma_n) - allowable) > Decimal('0.02'):
        raise ReportError("Сохранённое Pдоп не совпадает с Fд/(γc,g·γn); выполните расчёт повторно")
    summary = sheet('01 Сводка', f"Расчёт свайного фундамента №{snapshot['foundation_number']} по ПЗ", (38, 22, 12, 72))
    _row(summary, ('Параметр', 'Значение', 'Единица', 'Подстановка или источник'), header=True)
    for row in (
        ('Объект', project.name, '', 'Исходные данные проекта'),
        ('Статус расчёта', 'ЧАСТИЧНЫЙ РАСЧЁТ' if partial else 'ВЫПОЛНЕН ПО ГРУНТУ', '',
         pending_reason if partial else 'Несущая способность и осевые усилия первого сочетания'),
        ('Ширина ростверка b', _number(cap['width_m']), 'м', 'Выбранный фундамент мелкого заложения'),
        ('Длина ростверка l', _number(cap['length_m']), 'м', 'Выбранный фундамент мелкого заложения'),
        ('Толщина ростверка h', _number(cap['thickness_m']), 'м', 'Принято для курсового расчёта'),
        ('Глубина подошвы d', _number(cap['depth_m']), 'м', 'Выбранный фундамент'),
        ('Сторона сечения сваи a', _number(pile['side_m']), 'м', 'Сечение сохраняется при удлинении'),
        ('Длина сваи L', _number(pile['length_m']), 'м', 'Рассматриваемый вариант' if partial else 'Принятый вариант'),
        ('Глубина острия', _number(pile['tip_depth_m']), 'м', 'От поверхности рельефа'),
        ('Грунт под остриём', pile['tip_soil_number'], '№', 'Геологический разрез'),
        ('Заглубление в слой острия', _number(pile['tip_embedment_m']), 'м', 'Положение острия по геологическому разрезу'),
        ('Коэффициент условий работы γc', _number(pile['gamma_c']), '', 'Значение настроек проекта, учтено в Fд'),
        ('Коэффициент под остриём γR,R', _number(pile['gamma_r_tip']), '', 'Принятый способ погружения'),
        ('Коэффициент боковой поверхности γR,f', _number(pile['gamma_r_shaft']), '', 'Принятый способ погружения'),
        ('Сопротивление под остриём R', _number(pile['R_kpa']), 'кПа', 'Грунт и глубина нижнего конца сваи'),
        ('Площадь сечения A', _number(pile['area_m2']), 'м²', f"A = a² = {_number(pile['side_m'])}²"),
        ('Периметр ствола u', _number(pile['perimeter_m']), 'м', f"u = 4a = 4 × {_number(pile['side_m'])}"),
        ('Несущая способность Fд', _number(fd), 'кН', 'Fд = γc·(γR,R·R·A + u·γR,f·Σfᵢhᵢ)'),
        ('Коэффициент γc,g', _number(gamma), '', 'Табличное определение несущей способности'),
        ('Коэффициент γn', _number(gamma_n), '', 'Принято в расчёте'),
        ('Допускаемая нагрузка Pдоп', _number(allowable), 'кН', f"Fд/(γc,g·γn) = {_formula_number(fd)}/({_formula_number(gamma)} × {_formula_number(gamma_n)})"),
        ('Предварительное число свай n₀', snapshot['preliminary_pile_count'], 'шт.', 'Округлённое вверх значение 1,2N/Fд первого сочетания'),
        ('Рассматривается свай' if partial else 'Принято свай', len(snapshot['layout']), 'шт.',
         'Проверка только по вертикальной силе; полного вывода о принятии нет' if partial else 'Проверены осевые усилия каждой сваи'),
        ('Расстояние между осями свай', _number(snapshot['spacing_m']), 'м', 'Не меньше 3 сторон сечения'),
    ):
        _row(summary, row)
    shaft_sum = sum((_decimal(item['fi_hi_kn_m']) for item in pile['segments']), Decimal(0))
    _row(summary, ('Σfᵢhᵢ', _number(shaft_sum), 'кН/м', 'Сумма по участкам боковой поверхности на листе подбора'))
    _row(summary, ('Подстановка Fд', _number(fd), 'кН',
                   f"{_formula_number(pile['gamma_c'])} × ({_formula_number(pile['gamma_r_tip'])} × {_formula_number(pile['R_kpa'])} × "
                   f"{_formula_number(pile['area_m2'])} + {_formula_number(pile['perimeter_m'])} × {_formula_number(pile['gamma_r_shaft'])} × {_formula_number(shaft_sum)})"))
    _section(summary, 'Предварительное число свай первого сочетания', 4)
    _row(summary, ('Сочетание', 'n₀ до округления', 'Вверх', 'Подстановка n₀ = 1,2N/Fд'), header=True)
    cases = {load['combination']: load for load in snapshot['loads']}
    for item in snapshot['preliminary_cases']:
        _row(summary, (_case_label(item), _number(item['raw']), item['rounded'],
                       f"1,2 × {_formula_number(cases[item['combination']]['N_kn'])}/{_formula_number(fd)}"))
    _row(summary, ('Проверка только по N' if partial else 'Проверка принятых свай',
                   _check(all(load['axial_ok'] for load in snapshot['loads'])), '',
                   'Вертикальная часть; не является полным подтверждением принятой схемы' if partial else '0 ≤ Nᵢ ≤ Pдоп'))
    for _, title, reason in pending:
        _row(summary, (title, 'НЕ РАССЧИТАНО', '', reason))
    block = snapshot.get('settlement_table')
    if block is not None:
        _row(summary, ('Статус осадки', 'РАССЧИТАНА ПО ОБЩЕЙ ТАБЛИЦЕ' if block['status'] == 'calculated' else 'НЕ РАССЧИТАНА', '', block.get('reason') or 'Отдельный результат на листе таблицы осадки'))
        total = (block.get('settlement') or {}).get('total')
        _row(summary, ('Осадка s', _number(total['value']) if total is not None else '—', 'м', 'Численное значение из сохранённого расчёта' if total is not None else 'Численное значение не назначено'))
        raw_total = (block.get('settlement') or {}).get('raw_total')
        if raw_total is not None and block['status'] != 'calculated':
            _row(summary, ('Промежуточная сумма ΣΔsᵢ', _number(raw_total['value']), 'м', 'Не принята как итоговая осадка; см. таблицу осадки'))

    loads = sheet('02 Нагрузки', 'Нагрузки задания и усилия в сваях', (13, 16, 20, 15, 22, 65))
    _row(loads, ('Сочетание', 'Величина', 'В задании', 'После перевода', 'Единица', 'Перевод и источник'), header=True)
    for load in snapshot['loads']:
        for symbol, field, unit in (('N', 'N_kn', 'кН'), ('M', 'M_knm', 'кН·м'), ('T', 'T_kn', 'кН')):
            source = load['source_loads'][symbol]
            factor = f" × {_number(load['conversion_tf_to_kn'])}" if source and source['unit'] in ('tf', 'tf*m') else ''
            conversion = (f"{_number(source['value'])}{factor} = {_number(load[field])}"
                          if source else 'Не указана; в распределении осевых усилий не используется')
            converted = _number(load[field])
            if source and str(source['value']).strip().startswith('±'):
                raw = source_quantity(source).rsplit(' ', 1)[0]
                magnitude = _formula_number(abs(_decimal(load[field])))
                conversion = f"{raw}{factor} = ±{magnitude}"
                if symbol == 'M':
                    conversion += f"; в проверке M = {_formula_number(load[field])} {unit}"
                else:
                    converted = f"±{magnitude}"
                    conversion += '; справочно'
            _row(loads, (_case_label(load), symbol, _source_value(source), converted, unit,
                         f"{conversion}; {load['load_key']}; {load.get('load_source') or 'таблица задания'}"))
    _row(loads, ('Принято', '1 тс = 10 кН', '', '', '',
                 'Используется первое сочетание. T приведена справочно. ' +
                 ('M сохранён как исходная величина; его учёт отложен.' if moment_reason else 'Момент M принят непосредственно по заданию.')))
    _section(loads, 'Координаты свай', 6)
    _row(loads, ('Свая', 'x, м', 'y, м', 'y², м²', '', 'Начало координат в центре плана свай'), header=True)
    for item in snapshot['layout']:
        _row(loads, (item['id'], _number(item['x_m']), _number(item['y_m']), _number(_decimal(item['y_m']) ** 2), '', 'Обозначения плана как в ПЗ'))
    sum_y2 = sum((_decimal(item['y_m']) ** 2 for item in snapshot['layout']), Decimal(0))
    _row(loads, ('План', 'Σyⱼ²', _number(sum_y2), 'м²', '', snapshot.get('layout_source') or 'Сумма квадратов координат всех свай'))
    positions = {item['id']: item for item in snapshot['layout']}
    for load in snapshot['loads']:
        formula = 'Nᵢ = N/n + M·yᵢ/Σyⱼ²' if sum_y2 else 'Вертикальная часть Nᵢ = N/n'
        _section(loads, f"Сочетание {_case_label(load)}: {formula}", 6)
        _row(loads, ('Свая', 'y, м', 'Nᵢ, кН', 'Pдоп, кН', 'Проверка по N' if partial else 'Проверка', 'Подстановка, кН'), header=True)
        for item in load['pile_forces']:
            y = positions[item['id']]['y_m']
            term = f" + {_formula_number(load['M_knm'])} × ({_formula_number(y)})/{_formula_number(sum_y2)}" if sum_y2 else ''
            _row(loads, (item['id'], _number(y), _number(item['N_kn']), _number(allowable), _check(item['ok']),
                         f"{_formula_number(load['N_kn'])}/{len(snapshot['layout'])}{term} = {_formula_number(item['N_kn'])}"))
        _row(loads, ('Итог', 'Nmin', _number(load['min_N_kn']), 'Nmax', _number(load['max_N_kn']), _check(load['axial_ok'])))
    if moment_reason:
        _row(loads, ('Момент', 'НЕ РАССЧИТАНО', '', '', 'ЧАСТИЧНЫЙ РАСЧЁТ', moment_reason))
    elif partial:
        _row(loads, ('Итог', 'ЧАСТИЧНЫЙ РАСЧЁТ', '', '', '', pending_reason))

    selection = sheet('03 Подбор', 'Длина сваи и проверка вариантов плана', (14, 18, 19, 12, 22, 65))
    _row(selection, ('L, м', 'Грунт острия', 'Fд, кН', 'n₀', 'Статус', 'Причина'), header=True)
    for item in snapshot['iterations']:
        _row(selection, (_number(item['length_m']), item.get('tip_soil_number', '—'), _number(item.get('Fd_kn')),
                         item.get('preliminary_pile_count', '—'), _check(item['status']), str(item.get('reason') or '—')))
    _section(selection, 'Проверка вариантов плана свай', 6)
    _row(selection, ('L, м', 'Свай / план', 'Сочетание', 'Nmin, кН', 'Nmax, кН', 'Проверка'), header=True)
    for item in snapshot['iterations']:
        for trial in item.get('layout_trials', []):
            for case in trial.get('cases') or [{}]:
                _row(selection, (_number(item['length_m']), f"{trial['count']} / {trial['plan_number']}",
                                 _case_label(case) if case else '—', _number(case.get('min_N_kn')), _number(case.get('max_N_kn')),
                                 _check(case['ok']) if case else _check({'status': 'rejected', 'reason': trial.get('reason', '')})))
    _section(selection, 'Сопротивление по участкам боковой поверхности', 6)
    _row(selection, ('Грунт №', 'Верх, м', 'Низ, м', 'hᵢ, м', 'fᵢ, кПа', 'fᵢhᵢ, кН/м'), header=True)
    for item in pile['segments']:
        _row(selection, (item['soil_number'], _number(item['top_m']), _number(item['bottom_m']),
                         _number(_decimal(item['bottom_m']) - _decimal(item['top_m'])), _number(item['fi_kpa']), _number(item['fi_hi_kn_m'])))

    notes = sheet('04 Примечания', 'Методика и область результата', (32, 108))
    _row(notes, ('Позиция', 'Содержание'), header=True)
    _row(notes, ('Источник методики', snapshot.get('source') or 'ПЗ, раздел 4'))
    _row(notes, ('Область результата',
                 'ЧАСТИЧНЫЙ РАСЧЁТ. Несущая способность сваи по грунту и проверка вертикальной силы первого сочетания. Полного вывода о принятии нет.' if partial else
                 'Несущая способность сваи по грунту, подбор числа и длины свай, проверка 0 ≤ Nᵢ ≤ Pдоп первого сочетания задания.'))
    for _, title, reason in pending:
        _row(notes, (title, reason))
    _row(notes, ('Удлинение', 'Грунт под остриём, R и сопротивление боковой поверхности пересчитываются. Площадь сечения сваи сохраняется.'))
    scope = 'Не более 6 свай под ростверком. Прочность материала сваи и прочность ростверка не проверяются.'
    _row(notes, ('Ограничение', scope + (' Статус осадки приведён отдельно на листе «05 Таблица осадки».' if block is not None else ' Расчёт осадки в книгу не входит.')))
    _row(notes, ('Округление', 'В ячейках отображаются три знака после запятой, в подстановках — до шести. Расчёт выполнен с неокруглёнными промежуточными значениями.'))
    for warning in snapshot.get('warnings', []):
        _row(notes, ('Примечание', str(warning)))
    if block is not None:
        _append_settlement_sheet(book, snapshot, prefix)


def _wide_row(sheet, values, *, header=False):
    """Use the remaining columns for the last, usually formula, value."""
    _row(sheet, values, header=header)
    row = sheet.max_row
    last_column = sheet.max_column
    merged_from = len(values)
    sheet.merge_cells(start_row=row, start_column=merged_from, end_row=row, end_column=last_column)
    for column in range(merged_from, last_column + 1):
        sheet.cell(row, column).border = BORDER
        if header:
            sheet.cell(row, column).fill = PatternFill('solid', fgColor=NAVY)
    widths = [sheet.column_dimensions[get_column_letter(column)].width for column in range(1, merged_from)]
    widths.append(sum(sheet.column_dimensions[get_column_letter(column)].width for column in range(merged_from, last_column + 1)))
    lines = max(sum(max(1, len(wrap(part, width=max(6, int(width) - 3)))) for part in str(value).split('\n'))
                for value, width in zip(values, widths))
    sheet.row_dimensions[row].height = max(30 if header else 25, lines * 14 + 8)


def _append_mass_weights(sheet, snapshot: dict) -> None:
    block = snapshot['settlement_table']
    weights, geometry = block['weight_breakdown'], block['geometry']
    cap = snapshot['cap']
    _section(sheet, 'Вес условного массива и замещение грунта', sheet.max_column)
    _wide_row(sheet, ('Область варианта 2', 'СРАВНИТЕЛЬНЫЙ', 'Схема принята пользователем. СП 24, п. 7.4.9, исключает вес грунта внутри условного фундамента из σzp. Этот вариант не является полным расчётом по СП 24 и не воспроизводит выемку фактического котлована.'))
    _wide_row(sheet, ('Учет УГВ', '', 'Ниже УГВ γб,эфф = γб − γw. В объёмах свай и ростверка грунт заменяется бетоном: ΔG = (γб,эфф − γгр,эфф)·A·h. Gгрунта уже содержит грунт в этих объёмах один раз; к нему прибавляются только ΔG, а не полные веса бетона.'))
    f = lambda key: _formula_number(weights[key])
    area, n = _formula_number(geometry['area_m2']), _formula_number(geometry['N_kn'])
    for label, key in (('Сваи', 'pile_segments'), ('Ростверк', 'cap_segments')):
        concrete = sum(_decimal(row['concrete_weight_kn']) for row in weights[key])
        soil = sum(_decimal(row['soil_weight_kn']) for row in weights[key])
        _wide_row(sheet, (f'{label}: Gбетона с учётом УГВ, кН', float(concrete), 'Σγб,эфф·A·h; послойные значения приведены ниже'))
        _wide_row(sheet, (f'{label}: Gзаменённого грунта, кН', float(soil), 'Σγгр,эфф·A·h; эта часть грунта заменяется бетоном'))
    for label, key, formula in (
        ('γб, кН/м³', 'concrete_unit_weight_kn_m3', 'Заданный пользователем удельный вес бетона'),
        ('γw, кН/м³', 'water_unit_weight_kn_m3', 'Удельный вес воды; используется ниже УГВ'),
        ('Gгрунта, кН', 'soil_weight_kn', f"Aусл·σzg,0 = {area}·{f('sigma_zg_base_kpa')}"),
        ('ΔGсвай, кН', 'pile_replacement_kn', 'Σ(γб,эфф − γгр,эфф)·n·a²·h; сегменты приведены ниже'),
        ('ΔGростверка, кН', 'cap_replacement_kn', f"Σ(γб,эфф − γгр,эфф)·Aр·h; Aр = {_formula_number(cap['width_m'])}·{_formula_number(cap['length_m'])} м²"),
        ('Gусл, кН', 'total_weight_kn', f"{f('soil_weight_kn')} + {f('pile_replacement_kn')} + {f('cap_replacement_kn')}"),
        ('pполное, кПа', 'full_pressure_kpa', f"(N + Gусл)/Aусл = ({n} + {f('total_weight_kn')})/{area}"),
        ('pнетто, кПа', 'net_pressure_kpa', f"pполное − σzg,0 = {f('full_pressure_kpa')} − {f('sigma_zg_base_kpa')}"),
    ):
        _wide_row(sheet, (label, _number(weights[key]), formula))
    _section(sheet, 'Грунт условного массива от поверхности до острий', sheet.max_column)
    _wide_row(sheet, ('ИГЭ / вода', 'zверх, м', 'zниз, м', 'h, м', 'A, м²', 'γгр, кН/м³', 'Gгр, кН', 'Подстановка Gгр = A·γгр·h'), header=True)
    for row in weights['soil_segments']:
        _wide_row(sheet, (f"ИГЭ-{row['soil_number']}" + ('; ниже УГВ' if row['submerged'] else ''),
                          _number(row['top_m']), _number(row['bottom_m']), _number(row['thickness_m']),
                          _number(row['area_m2']), _number(row['soil_gamma_kn_m3']), _number(row['soil_weight_kn']),
                          f"{_formula_number(row['area_m2'])}·{_formula_number(row['soil_gamma_kn_m3'])}·{_formula_number(row['thickness_m'])}"))
    for key, title in (('pile_segments', 'Замещение грунта сваями'), ('cap_segments', 'Замещение грунта ростверком')):
        _section(sheet, title, sheet.max_column)
        if key == 'pile_segments' and weights[key]:
            first = weights[key][0]
            _wide_row(sheet, ('Площадь сечений свай, м²', _number(first['area_m2']), f"n·a² = {first['count']}·{_formula_number(first['single_area_m2'])}"))
        _wide_row(sheet, ('ИГЭ / вода', 'zверх, м', 'zниз, м', 'h, м', 'A, м²', 'γгр, кН/м³', 'γб,эфф, кН/м³', 'Gгр, кН', 'Gбетона, кН', 'ΔG, кН', 'Подстановка ΔG = (γб,эфф − γгр)·A·h'), header=True)
        for row in weights[key]:
            _wide_row(sheet, (f"ИГЭ-{row['soil_number']}" + ('; ниже УГВ' if row['submerged'] else ''),
                              _number(row['top_m']), _number(row['bottom_m']), _number(row['thickness_m']),
                              _number(row['area_m2']), _number(row['soil_gamma_kn_m3']), _number(row['concrete_gamma_kn_m3']),
                              _number(row['soil_weight_kn']), _number(row['concrete_weight_kn']), _number(row['replacement_kn']),
                              f"({_formula_number(row['concrete_gamma_kn_m3'])} − {_formula_number(row['soil_gamma_kn_m3'])})·{_formula_number(row['area_m2'])}·{_formula_number(row['thickness_m'])}"))


def _append_conditional_resistance(sheet, snapshot: dict) -> None:
    block = snapshot.get('conditional_resistance') or {}
    _section(sheet, 'Расчётное сопротивление грунта под условной подошвой', sheet.max_column)
    _wide_row(sheet, ('Область проверки', 'По схеме ПЗ', 'Среднее давление под условной подошвой. Сопротивление острия отдельной сваи используется в Fд.'))
    if block.get('status') not in ('pass', 'fail') or not block.get('R') or not block.get('pressure'):
        _wide_row(sheet, ('R под условной подошвой', 'НЕ РАССЧИТАНО', block.get('reason') or 'Результат не сохранён; требуется повторный расчёт.'))
        return
    _wide_row(sheet, ('Грунт под условной подошвой', f"ИГЭ-{block.get('base_soil_number', '—')}", block.get('source', '')))
    for item in block.get('parameters', []):
        _wide_row(sheet, (item.get('symbol', ''), _number(item.get('value')), item.get('unit', '')))
    for key, formula in block.get('formulas', {}).items():
        _wide_row(sheet, (key, '', formula))
    _wide_row(sheet, ('R под условной подошвой, кПа', _number(block['R']['value']), block.get('source', '')))
    _wide_row(sheet, ('p под условной подошвой, кПа', _number(block['pressure']['value']), 'Сохранённое среднее давление'))
    _wide_row(sheet, ('Условие p ≤ R под условной подошвой', _check(block['status']), block.get('reason', '')))


def _append_settlement_sheet(book, snapshot: dict, prefix: str) -> None:
    block = snapshot['settlement_table']
    geometry = block.get('geometry') or {}
    settlement = block.get('settlement') or {}
    calculated = block['status'] == 'calculated'
    mass = block.get('stress_mode') == MODE_MASS
    columns = settlement_table_columns(block)
    widths = (18, 12, 11, 12, 10, 14, 15, 14, 15, 19, 14, 14, 12)
    sheet = _sheet(book, prefix + '05 Таблица осадки', 'Осадка основания условного фундамента',
                   tuple(widths[column] for column in columns))
    sheet.page_setup.orientation = 'landscape'
    _wide_row(sheet, ('Параметр', 'Значение', 'Формула или источник'), header=True)
    _wide_row(sheet, ('Статус осадки', 'РАССЧИТАНА ПО ОБЩЕЙ ТАБЛИЦЕ' if calculated else 'НЕ РАССЧИТАНА',
                      block.get('reason') or 'Статус из сохранённого расчёта'))
    b_group, l_group = geometry.get('pile_group_width_m'), geometry.get('pile_group_length_m')
    phi, spread = geometry.get('phi_average_deg'), geometry.get('spread_c_m')
    width, length, area = geometry.get('width_m'), geometry.get('length_m'), geometry.get('area_m2')
    n = geometry.get('N_kn')
    rows = (
        ('bгр, м', b_group, 'Габарит по наружным граням крайних свай'),
        ('lгр, м', l_group, 'Габарит по наружным граням крайних свай'),
        ('φср, град', phi, 'φср = Σφᵢhᵢ/Σhᵢ'),
        ('c, м', spread, f"c = L·tg(φср/4) = {_formula_number(snapshot['pile']['length_m'])} × tg({_formula_number(phi)}/4)"),
        ('bусл, м', width, f"bусл = bгр + 2c = {_formula_number(b_group)} + 2 × {_formula_number(spread)}"),
        ('lусл, м', length, f"lусл = lгр + 2c = {_formula_number(l_group)} + 2 × {_formula_number(spread)}"),
        ('Aусл, м²', area, f"Aусл = bусл·lусл = {_formula_number(width)} × {_formula_number(length)}"),
        ('Глубина подошвы, м', geometry.get('base_depth_m'), 'Уровень нижних концов свай, от поверхности'),
        ('N, кН', n, 'Первое сочетание задания; Gусл показан отдельно' if mass else 'Первое сочетание задания; собственные веса отдельно не добавляются'),
        ('pусл, кПа', geometry.get('pressure_kpa'),
         f"pусл = (N + Gусл)/Aусл = ({_formula_number(n)} + {_formula_number(block['weight_breakdown']['total_weight_kn'])})/{_formula_number(area)}" if mass else f"pусл = N/Aусл = {_formula_number(n)}/{_formula_number(area)}"),
        ('σzg,0, кПа', geometry.get('sigma_zg_base_kpa'), 'Природное напряжение на уровне условной подошвы'),
        ('Шаг h, м', geometry.get('step_m'), f"h = {_formula_number(geometry.get('step_fraction'))} × bусл; геологические границы выделяются отдельно"),
        ('Диапазон ниже острия, м', geometry.get('range_depth_m'), 'Диапазон представленных напряжений; Hc указывается отдельно'),
    )
    for label, value, formula in rows:
        _wide_row(sheet, (label, _number(value), formula))
    hc = block.get('hc')
    _wide_row(sheet, ('Hc, м', _number(hc['value']) if hc is not None else '—', settlement_hc_description(block)))
    if mass:
        _append_mass_weights(sheet, snapshot)
    _append_conditional_resistance(sheet, snapshot)
    _section(sheet, 'Граничные и средние напряжения; z от условной подошвы на уровне острия', len(columns))
    _row(sheet, settlement_table_headers(block), header=True)
    header_row = sheet.max_row
    sheet.row_dimensions[header_row].height = 58
    _row(sheet, tuple(range(1, len(columns) + 1)))
    for values in settlement_table_display_rows(block):
        _row(sheet, tuple(_number(value) for value in values))
        for column, raw_column in enumerate(columns, 1):
            places = SETTLEMENT_TABLE_PLACES[raw_column]
            cell = sheet.cell(sheet.max_row, column)
            cell.alignment = Alignment(horizontal='left' if column == 1 else 'right', vertical='center')
            if places is not None and isinstance(cell.value, (int, float)):
                cell.number_format = '0.' + '0' * places
    sheet.freeze_panes = f'B{header_row + 2}'
    sheet.print_title_rows = f'{header_row}:{header_row + 1}'
    _section(sheet, 'Осадка и пояснения', len(columns))
    formulas = stress_formulas(block.get('stress_mode'))
    if mass:
        _wide_row(sheet, ('Метод осадки', 'Вариант 2, сравнительный', block.get('stress_source', '')))
        _wide_row(sheet, ('Общая формула осадки', 'Δsᵢ', f"{formulas['sigma_zp']}; {formulas['sigma_zy']}; {formulas['delta_s']}. Напряжения и Eᵢ приводятся к одним единицам; s = ΣΔsᵢ. Второе слагаемое с Eе не добавляется."))
        _wide_row(sheet, ('Автоматическая Hc', '', 'По разности σzp − σzy = α·pнетто, а не полному σzp; минимальная Hc и границы целых слоёв сохраняются.'))
    else:
        _wide_row(sheet, ('Метод осадки', 'Лекция №5, PDF с. 6', block.get('stress_source', '')))
        _wide_row(sheet, ('Общая формула осадки', 'Δsᵢ', f"{formulas['sigma_zp']}; {formulas['delta_s']}. Напряжения и Eᵢ приводятся к одним единицам; s = ΣΔsᵢ."))
    _wide_row(sheet, ('Область результата', '', ('Осадка основания под условной подошвой по сравнительной схеме. ' if mass else 'Осадка основания под условной подошвой по учебной схеме. ') + 'Сжатие стволов и продавливание свай в эту сумму не входят.'))
    _wide_row(sheet, ('Чтение таблицы', '', 'При z = 0 hᵢ = 0; средние напряжения отсутствуют. На геологической границе вид грунта и Eᵢ относятся к расположенному выше элементарному слою.'))
    increments = [layer for layer in settlement.get('layers', []) if layer.get('settlement') is not None]
    if increments:
        _row(sheet, ('Грунт', 'zверх, м', 'zниз, м', 'Δsᵢ, мм'), header=True)
        for layer in settlement.get('layers', []):
            delta = layer.get('settlement')
            _row(sheet, (f"ИГЭ-{layer['soil']}", _number(layer['z_top_m']), _number(layer['z_bottom_m']),
                         float(_decimal(delta['value']) * 1000) if delta is not None else '—'))
    raw_total = settlement.get('raw_total')
    if raw_total is not None and not calculated:
        substitution = ' + '.join(f"({_formula_number(_decimal(layer['settlement']['value']) * 1000)})" for layer in increments)
        _wide_row(sheet, ('Промежуточная сумма ΣΔsᵢ, мм', float(_decimal(raw_total['value']) * 1000),
                          f"ΣΔsᵢ = {substitution}. Значение не принято как итоговая осадка."))
    total = settlement.get('total')
    _wide_row(sheet, ('Осадка s, мм', float(_decimal(total['value']) * 1000) if calculated else '—',
                      'Итог из сохранённого расчёта по общей таблице; проверка предельной осадки не назначена' if calculated else 'НЕ РАССЧИТАНА; численное значение не назначено'))
    if block.get('source'):
        _wide_row(sheet, ('Источник', '', str(block['source'])))
