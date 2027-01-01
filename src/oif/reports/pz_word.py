"""A single explanatory note assembled from selected saved calculations.

No engineering result is recomputed here. Tables, formula substitutions and
diagrams use the same validated snapshots as the application's result views.
"""

from dataclasses import replace
from io import BytesIO
from pathlib import Path

from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from ..domain import FoundationKind, Project
from ..pile_project import pile_run_key
from ..pz_settlement import settlement_mode
from ..settlement_table import (SettlementTableError, format_settlement_cell,
                                settlement_table_headers, settlement_table_rows,
                                settlement_table_word_widths)
from ..stress_diagram import StressDiagramError, build_stress_diagram, render_stress_svg
from ..units import Quantity, UnitConversions
from .common import ReportError, require_snapshot, source_quantity
from .pile_word import _append_pile_word, _check, _fmt, _table, _validate, append_equation
from .word import SOIL_FORMULAS, _hc_rule


def _quantity(value, unit: str | None = None, places: int = 3) -> str:
    if value is None:
        return "—"
    if isinstance(value, dict):
        if str(value.get("value", "")).strip().startswith("±"):
            return source_quantity(value, places)
        quantity = Quantity.from_dict(value)
        if unit:
            quantity = quantity.to(unit)
        units = {"m": "м", "mm": "мм", "m2": "м²", "kPa": "кПа", "MPa": "МПа", "kN": "кН",
                 "kN*m": "кН·м", "kN/m3": "кН/м³", "tf": "тс", "tf*m": "тс·м"}
        return f"{_fmt(quantity.value, places)} {units.get(quantity.unit, quantity.unit)}"
    return _fmt(value, places)


def _page(document, *, landscape=False, new=True):
    section = document.add_section(WD_SECTION.NEW_PAGE) if new else document.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE if landscape else WD_ORIENT.PORTRAIT
    section.page_width, section.page_height = (Cm(29.7), Cm(21)) if landscape else (Cm(21), Cm(29.7))
    section.top_margin = section.bottom_margin = Cm(1.5 if landscape else 2)
    section.left_margin = Cm(1.5 if landscape else 3)
    section.right_margin = Cm(1.5)
    return section


def _style(document):
    for name in ("Normal", "Title", "Heading 1", "Heading 2", "Heading 3", "Caption"):
        style = document.styles[name]
        style.font.name = "Times New Roman"
        fonts = style.element.get_or_add_rPr().get_or_add_rFonts()
        for key in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
            fonts.attrib.pop(qn(f"w:{key}"), None)
        for key in ("ascii", "hAnsi", "eastAsia", "cs"):
            fonts.set(qn(f"w:{key}"), "Times New Roman")
        style.font.size = Pt(14)
        style.font.color.rgb = RGBColor(0, 0, 0)
        style.paragraph_format.line_spacing = 1.5
        style.paragraph_format.space_before = Pt(6 if name.startswith("Heading") else 0)
        style.paragraph_format.space_after = Pt(6)
        if name.startswith("Heading"):
            style.font.bold = True
            style.paragraph_format.keep_with_next = True
        if name == "Title":
            style.font.size = Pt(16)
    for border in document.styles.element.xpath(".//w:pBdr"):
        border.getparent().remove(border)


def _snapshot_project(project: Project, snapshot: dict) -> Project:
    if snapshot.get("kind") == "pile":
        settings = dict(project.calculation_settings)
        mode = (snapshot.get("settlement_table") or {}).get("stress_mode")
        if mode:
            settings["pile_settlement_stress_mode"] = mode
        return replace(project, calculation_settings=settings)
    matches = [run for run in project.calculation_runs.values()
               if run.get("kind") != "pile" and run.get("snapshot") == snapshot]
    settings = matches[0].get("settings", project.calculation_settings) if matches else project.calculation_settings
    return replace(project, calculation_settings=settings, calculation_snapshot=snapshot)


def _selected_snapshots(project, shallow_snapshots, pile_snapshots, foundation_numbers):
    explicit = shallow_snapshots is not None or pile_snapshots is not None
    if foundation_numbers is None:
        foundation_numbers = (sorted({item["foundation_number"] for item in
                                     [*(shallow_snapshots or []), *(pile_snapshots or [])]}) if explicit
                              else [foundation.number for foundation in project.foundations])
    numbers = list(foundation_numbers)
    if not numbers:
        raise ReportError("Не выбраны фундаменты для единого отчёта ПЗ")
    if len(set(numbers)) != len(numbers):
        raise ReportError("Номер фундамента повторяется в выборе для ПЗ")
    if set(numbers) - {foundation.number for foundation in project.foundations}:
        raise ReportError("Выбранный фундамент отсутствует в проекте")
    shallow, piles = [], []
    for number in sorted(numbers):
        for kind, supplied, target in (("shallow", shallow_snapshots, shallow), ("pile", pile_snapshots, piles)):
            if not explicit and kind == "pile" and number not in project.calculation_settings.get("pile_selected_foundations", []):
                continue
            if explicit:
                candidates = [item for item in supplied or [] if item.get("foundation_number") == number]
            else:
                key = (pile_run_key(number, settlement_mode(project.calculation_settings)) if kind == "pile"
                       else f"{project.scheme_number}:{project.scheme_variant}:{number}:1")
                run = project.calculation_runs.get(key, {})
                if run.get("last_error"):
                    raise ReportError(f"Фундамент №{number}: последняя попытка расчёта не выполнена")
                candidates = [run["snapshot"]] if run.get("snapshot") else []
                if not candidates and kind == "shallow" and not project.calculation_runs:
                    last = project.calculation_snapshot
                    if last and last.get("foundation_number") == number:
                        candidates = [last]
                if not candidates:
                    label = "свайный расчёт" if kind == "pile" else "расчёт мелкого заложения"
                    raise ReportError(f"Фундамент №{number}: отсутствует {label} для единого ПЗ")
            if len(candidates) > 1:
                raise ReportError(f"Фундамент №{number} повторяется в разделе {kind}")
            target.extend(candidates)
    if not shallow and not piles:
        raise ReportError("Для выбранных фундаментов нет расчётов ПЗ")
    missing = set(numbers) - {item["foundation_number"] for item in [*shallow, *piles]}
    if missing:
        raise ReportError("Отсутствуют расчёты выбранных фундаментов: " + ", ".join(map(str, sorted(missing))))
    for snapshot in shallow:
        if snapshot.get("kind") == "pile":
            raise ReportError("Свайный снимок передан в раздел мелкого заложения")
        require_snapshot(_snapshot_project(project, snapshot))
        try:
            settlement_table_rows(snapshot)
        except SettlementTableError as exc:
            raise ReportError(str(exc)) from exc
    for snapshot in piles:
        _validate(_snapshot_project(project, snapshot), snapshot)
    return shallow, piles, sorted(numbers)


def _input_data(document, project, snapshots, numbers):
    document.add_heading("1 Исходные данные", 1)
    document.add_paragraph(f"Схема {project.scheme_number}, вариант {project.scheme_variant}. "
                           f"В расчёте рассматриваются фундаменты №{', №'.join(map(str, numbers))}.")
    water_absent = bool(project.calculation_settings.get("water_absent"))
    if project.groundwater_m is not None:
        water = f"Глубина уровня грунтовых вод от поверхности {_fmt(project.groundwater_m)} м."
    else:
        absent_saved = any(item.get("inputs", {}).get("groundwater_absent") for item in snapshots)
        water = "Грунтовые воды отсутствуют по исходным данным." if water_absent or absent_saved else "Уровень грунтовых вод не задан."
    document.add_paragraph(water)
    _table(document, ("ИГЭ", "Глубина кровли, м", "Глубина подошвы, м", "Толщина, м"), [
        (f"ИГЭ-{layer.soil_number}", _fmt(layer.top_m), _fmt(layer.bottom_m), _fmt(layer.bottom_m-layer.top_m))
        for layer in sorted(project.layers, key=lambda item: item.top_m)
    ], widths=(2.5, 4.5, 4.5, 5), font_size=11)
    rows = []
    for foundation in project.foundations:
        if foundation.number in numbers:
            rows.append((str(foundation.number), "Столбчатый" if foundation.kind == FoundationKind.PAD else "Ленточный",
                         _quantity(foundation.width.as_dict()) if foundation.width else "—",
                         _quantity(foundation.length.as_dict()) if foundation.length else "—",
                         _quantity(foundation.depth.as_dict()) if foundation.depth else "—"))
    _table(document, ("№", "Тип", "Ширина b", "Длина l", "Глубина d"), rows,
           widths=(1, 4.5, 3.5, 3.5, 3.5), font_size=11)
    document.add_paragraph("Нагрузки и коэффициенты перевода единиц приведены в соответствующих расчётах. "
                           "Для свай используется первое сочетание задания с переводом 1 тс = 10 кН; "
                           "для мелкого заложения применяется сохранённый коэффициент проекта.")


def _soil_data(document, project, snapshots):
    document.add_heading("2 Определение расчётных характеристик грунтов", 1)
    soils = {}
    for snapshot in snapshots:
        soils.update(snapshot.get("soil_calculations") or {})
    used = {layer.soil_number for layer in project.layers}
    used.update(number for snapshot in snapshots for number in
                [snapshot.get("inputs", {}).get("technogenic_replacement_soil_number")] if number is not None)
    for index, number in enumerate(sorted(used), 1):
        soil = soils.get(str(number))
        if not soil:
            raw = (project.catalog_snapshot.get("soils", {}).get(str(number)) or {}).get("data", {})
            soil = {"number": number, "name": raw.get("name", "Характеристики не сохранены"),
                    "raw": raw, "derived": {}}
        raw, derived = soil.get("raw", {}), soil.get("derived", {})
        document.add_heading(f"2.{index} ИГЭ-{number} {soil.get('name', '')}", 2)
        values = [
            ("ρII, г/см³", raw.get("rho_ii_g_cm3")), ("φII, °", raw.get("phi_ii_deg")),
            ("cII, кПа", raw.get("c_ii_kpa") if raw.get("c_ii_kpa") is not None else derived.get("c_ii_kpa")),
            ("ρI, г/см³", raw.get("rho_i_g_cm3")), ("φI, °", raw.get("phi_i_deg")),
            ("cI, кПа", raw.get("c_i_kpa")), ("E, МПа", raw.get("e_mpa")),
            ("ρs, г/см³", raw.get("rho_s_g_cm3")), ("W", raw.get("w")),
            ("WL", raw.get("wl")), ("WP", raw.get("wp")),
            ("ρd, г/см³", derived.get("rho_d_g_cm3")), ("e", derived.get("e")),
            ("Sr", derived.get("sr")), ("Ip", derived.get("ip")), ("IL", derived.get("il")),
            ("β", derived.get("beta")), ("mv, 1/кПа", derived.get("mv_1_kpa")),
            ("γ, кН/м³", derived.get("gamma_kn_m3")), ("γs, кН/м³", derived.get("gamma_s_kn_m3")),
            ("γd, кН/м³", derived.get("gamma_d_kn_m3")), ("γsb, кН/м³", derived.get("gamma_sb_kn_m3")),
        ]
        _table(document, ("Характеристика", "Значение", "Формула или источник"), [
            (name, _fmt(value, 8 if name == "mv, 1/кПа" else 5),
             derived.get("c_ii_source") if name == "cII, кПа" and derived.get("c_ii_source")
             else SOIL_FORMULAS.get(name, "Исходные данные")) for name, value in values
        ], widths=(3.5, 3, 10), font_size=11)
        if soil.get("source"):
            document.add_paragraph(f"Источник: {soil['source']}")


def _append_diagram(document, project, snapshot, caption):
    block = snapshot.get("settlement_table") if snapshot.get("kind") == "pile" else snapshot
    if not ((block or {}).get("settlement") or {}).get("layers"):
        document.add_paragraph("Эпюра не сформирована: отсутствует сохранённая таблица напряжений.")
        return
    try:
        svg = render_stress_svg(build_stress_diagram(_snapshot_project(project, snapshot), snapshot))
        # The desktop already uses Qt to rasterize this SVG. Keeping the same
        # renderer also preserves the visual distinction between stress modes.
        from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QRectF
        from PySide6.QtGui import QGuiApplication, QImage, QPainter
        from PySide6.QtSvg import QSvgRenderer
        app = QGuiApplication.instance() or QGuiApplication(["oif-report", "-platform", "offscreen"])
        renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
        size = renderer.defaultSize()
        image = QImage(2400, round(2400*size.height()/size.width()), QImage.Format.Format_ARGB32)
        image.fill("white")
        painter = QPainter(image)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            renderer.render(painter, QRectF(0, 0, image.width(), image.height()))
        finally:
            painter.end()
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if not image.save(buffer, "PNG"):
            raise ReportError("Не удалось встроить эпюру в Word")
        image_bytes = bytes(buffer.data())
        buffer.close()
    except (StressDiagramError, ImportError) as exc:
        raise ReportError(f"Не удалось сформировать эпюру для ПЗ: {exc}") from exc
    new_landscape = document.sections[-1].orientation != WD_ORIENT.LANDSCAPE
    if new_landscape:
        _page(document, landscape=True)
    caption_paragraph = document.add_paragraph(caption, style="Caption")
    caption_paragraph.paragraph_format.page_break_before = not new_landscape
    document.add_picture(BytesIO(image_bytes), width=Cm(19))
    document.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
    document.add_paragraph("Эпюра построена по значениям на границах сохранённых элементарных слоёв. "
                           "Последний слой показан полностью; Eᵢ в таблице выражен в МПа.")


def _append_shallow(document, project, snapshot, prefix):
    document.add_heading(f"{prefix} Фундамент №{snapshot['foundation_number']}", 2)
    foundation = next(item for item in project.foundations if item.number == snapshot["foundation_number"])
    document.add_paragraph(f"Сочетание {snapshot['combination']}; запись {snapshot['load_key']}. "
                           f"Глубина подошвы d = {_quantity(foundation.depth.as_dict())}.")
    load = (project.catalog_snapshot.get("loads", {}).get(snapshot["load_key"]) or {}).get("data", {})
    _table(document, ("Нагрузка", "Исходное значение", "Источник или основание"), [
        (symbol, _quantity(load.get(symbol)), snapshot.get("sources", {}).get("loads", "Задание"))
        for symbol in ("N", "M", "T")
    ] + [("Момент на подошве", _quantity(snapshot.get("inputs", {}).get("moment_at_base")),
          snapshot.get("inputs", {}).get("moment_basis", "—"))], widths=(3.5, 4, 9), font_size=11)
    document.add_heading(f"{prefix}.1 Предварительная площадь по R0", 3)
    preliminary = snapshot.get("preliminary") or {}
    r0 = preliminary.get("r0") or preliminary.get("R0")
    if r0:
        document.add_paragraph(f"R0 = {_quantity(r0)}. {preliminary.get('r0_table', preliminary.get('table', ''))}")
        parameters = preliminary.get("r0_parameters", preliminary.get("parameters")) or {}
        if parameters:
            document.add_paragraph("Параметры выбора R0: " + "; ".join(f"{key} = {_fmt(value, 6)}" for key, value in parameters.items()) + ".")
        append_equation(document, "Aтреб = N/(R0 − γm·d)")
        if preliminary.get("area"):
            document.add_paragraph("Предварительная площадь Aтреб = " + _quantity(preliminary["area"]) + ".")
            if load.get("N") and snapshot.get("inputs", {}).get("foundation_unit_weight"):
                factors = UnitConversions.from_dict(snapshot.get("inputs", {}).get("unit_conversions"))
                n = Quantity.from_dict(load["N"]).to("kN", factors).value
                gamma_f = snapshot["inputs"]["foundation_unit_weight"]["value"]
                append_equation(document, f"Aтреб = {_fmt(n, 6)}/({_fmt(r0['value'], 6)} − "
                                f"{_fmt(gamma_f, 6)}·{_fmt(foundation.depth.to('m').value, 6)}) = "
                                f"{_fmt(preliminary['area']['value'], 6)} м²")
        if preliminary.get("substitution"):
            append_equation(document, preliminary["substitution"])
        if preliminary.get("r0_explanation") or preliminary.get("explanation"):
            document.add_paragraph(preliminary.get("r0_explanation") or preliminary["explanation"])
        if preliminary.get("status") == "not_calculated" and preliminary.get("reason"):
            document.add_paragraph("Предварительная площадь не определена. " + str(preliminary["reason"]))
    else:
        document.add_paragraph("R0 и предварительная площадь не сохранены в снимке. " +
                               str(preliminary.get("reason") or preliminary.get("message") or "Размеры подошвы заданы в проекте."))
    document.add_paragraph(f"Приняты размеры подошвы b × l = {_fmt(foundation.width.to('m').value)} × "
                           f"{_fmt(foundation.length.to('m').value)} м.")
    document.add_heading(f"{prefix}.2 Уточнение расчётного сопротивления R", 3)
    append_equation(document, "R = " + snapshot.get("formulas", {}).get("R", "—"))
    parameters = snapshot.get("inputs", {}).get("R_parameters", [])
    _table(document, ("Обозначение", "Значение", "Единица", "Источник"), [
        (item.get("symbol", ""), str(item.get("value", "")), item.get("unit", ""), item.get("source", ""))
        for item in parameters
    ], widths=(2.5, 2.5, 2.5, 9), font_size=11)
    append_equation(document, "R = " + snapshot.get("substitutions", {}).get("R", "—"))
    document.add_heading(f"{prefix}.3 Давление и краевые напряжения", 3)
    append_equation(document, "p = " + snapshot.get("formulas", {}).get("p", "—"))
    append_equation(document, "p = " + snapshot.get("substitutions", {}).get("p", "—"))
    pressure = snapshot["pressure"]
    _table(document, ("Показатель", "Результат", "Условие"), [
        ("Расчётное сопротивление R", _quantity(snapshot["R"]), "СП 22, формула 5.7"),
        ("Среднее давление p", _quantity(pressure["mean"]), "p ≤ R: " + _check(snapshot.get("mean_pressure_ok"))),
        ("Эксцентриситет e", _quantity(pressure.get("eccentricity"), places=5), "e = |M|/NΣ"),
        ("Граница ядра a/6", _quantity(pressure.get("kern_limit")), "a = b для ленты; a = l для столбчатого фундамента"),
        ("Краевое давление pmin", _quantity(pressure.get("edge_min")), "Отрыв: " + ("да" if pressure["uplift"] else "нет")),
        ("Краевое давление pmax", _quantity(pressure.get("edge_max")), "pmax ≤ 1,2R: " + _check(pressure.get("edge_limit_ok"))),
    ], widths=(5, 4, 7.5), font_size=11)
    append_equation(document, "e = |M|/NΣ; pmin = p − M/W; pmax = p + M/W")
    document.add_paragraph("Вес фундамента и засыпки учтён: NΣ = N + γf·d·b·l; γf = "
                           + _quantity(snapshot.get("inputs", {}).get("foundation_unit_weight")) + ".")
    document.add_heading(f"{prefix}.4 Осадка методом послойного суммирования", 3)
    append_equation(document, "σzp = α·p; σzy = α·σzg(z); Δsᵢ = 0,8·(σzp,i ср − σzy,i ср)·hᵢ/Eᵢ; s = ΣΔsᵢ")
    document.add_paragraph("Напряжения и Eᵢ в формуле приводятся к кПа; в таблице Eᵢ указан в МПа. "
                           "Слагаемое с Eе не включено.")
    if snapshot.get("hc"):
        document.add_paragraph(f"Hc = {_quantity(snapshot['hc']['depth'])}; {_hc_rule(snapshot['hc'])}. "
                               "Нижняя граница принята по концу целого элементарного слоя; последний слой показан полностью.")
    settlement = snapshot.get("settlement") or {}
    total = settlement.get("total")
    document.add_paragraph("Осадка s = " + (_quantity(total, "m", 6) + " = " +
                           _quantity(total, "mm", 3) if total else "не определена")
                           + ". Допустимая осадка Su не подтверждена; проверка s ≤ Su не выполнена.")
    if settlement.get("reason"):
        document.add_paragraph(str(settlement["reason"]))
    if total is None and settlement.get("raw_total") is not None:
        document.add_paragraph("Промежуточная сумма ΣΔsᵢ = " + _quantity(settlement["raw_total"], "m", 6)
                               + ". Значение не принято как итоговая осадка.")
    rows = settlement_table_rows(snapshot)
    if rows:
        _page(document, landscape=True)
        document.add_paragraph(f"Таблица {prefix}.1 Послойный расчёт осадки фундамента №{snapshot['foundation_number']}", style="Caption")
        _table(document, settlement_table_headers(snapshot), [
            tuple(format_settlement_cell(value, column) for column, value in enumerate(row)) for row in rows
        ], widths=settlement_table_word_widths(snapshot), font_size=8.5)
        document.add_paragraph("z отсчитывается от подошвы; средние напряжения и Eᵢ относятся к слою над границей. "
                               "При z = 0 высота hᵢ = 0 и средние напряжения отсутствуют. Столбец 0,5σzg приведён для всех границ.")
        _append_diagram(document, project, snapshot, f"Рисунок {prefix}.1 Эпюра напряжений фундамента №{snapshot['foundation_number']}")
    if document.sections[-1].orientation == WD_ORIENT.LANDSCAPE:
        _page(document)
    if snapshot.get("warnings"):
        document.add_paragraph("Замечания к расчёту: " + " ".join(snapshot["warnings"]))


def export_pz_word(project: Project, path: str | Path, *, shallow_snapshots: list[dict] | None = None,
                   pile_snapshots: list[dict] | None = None, foundation_numbers: list[int] | None = None) -> Path:
    """Export only the selected foundations after validating every input result.

    Explicit snapshot lists select precisely those results. With no lists, the
    first-combination shallow runs are read for all selected project foundations;
    pile runs are included only for ``pile_selected_foundations`` in the current
    stress mode. ``foundation_numbers`` restricts both parts when supplied.
    """
    shallow, piles, numbers = _selected_snapshots(project, shallow_snapshots, pile_snapshots, foundation_numbers)
    document = Document()
    _style(document)
    _page(document, new=False)
    document.add_paragraph("Расчёт оснований и фундаментов", style="Title")
    document.add_paragraph(project.name)
    if project.profile_name:
        document.add_paragraph(project.profile_name)
    document.add_paragraph("Пояснительная записка содержит исходные данные, расчёт фундаментов мелкого заложения "
                           "и свайных фундаментов. Результаты и незавершённые проверки приведены для выбранных фундаментов.")
    _input_data(document, project, [*shallow, *piles], numbers)
    _soil_data(document, project, shallow)
    document.add_heading("3 Фундаменты мелкого заложения", 1)
    if not shallow:
        document.add_paragraph("Расчёты мелкого заложения не включены в выбранный состав отчёта.")
    for index, snapshot in enumerate(shallow, 1):
        _append_shallow(document, project, snapshot, f"3.{index}")
    document.add_heading("4 Свайные фундаменты", 1)
    if not piles:
        document.add_paragraph("Свайные расчёты не включены в выбранный состав отчёта.")
    for index, snapshot in enumerate(piles, 1):
        if document.sections[-1].orientation == WD_ORIENT.LANDSCAPE:
            _page(document)
        _append_pile_word(document, project, snapshot, section_prefix=f"4.{index}", native_equations=True)
        _append_diagram(document, project, snapshot, f"Рисунок 4.{index}.1 Эпюра напряжений свайного фундамента №{snapshot['foundation_number']}")
    if document.sections[-1].orientation == WD_ORIENT.LANDSCAPE:
        _page(document)
    document.add_heading("5 Заключение", 1)
    for snapshot in shallow:
        document.add_paragraph(f"Фундамент мелкого заложения №{snapshot['foundation_number']}: p ≤ R — "
                               f"{_check(snapshot.get('mean_pressure_ok'))}; осадка s = "
                               f"{_quantity((snapshot.get('settlement') or {}).get('total'), 'mm')}. "
                               "Предельная осадка требует отдельного подтверждения.")
    for snapshot in piles:
        status = "частичный расчёт" if snapshot["calculation_status"] == "partial" else "проверка осевых усилий выполнена"
        document.add_paragraph(f"Свайный фундамент №{snapshot['foundation_number']}: {status}; "
                               f"Fд = {_fmt(snapshot['pile']['Fd_kn'])} кН; число свай {len(snapshot['layout'])}. "
                               "Результат относится к сохранённой расчётной схеме; прочность материала свай и ростверка не проверена.")
    if piles:
        document.add_paragraph("Допустимая осадка Su не подтверждена; проверка s ≤ Su не выполнена. "
                               "Армирование сваи и ростверка не назначается по результатам расчёта основания.")
    document.add_heading("Источники расчёта", 1)
    sources = []
    for snapshot in [*shallow, *piles]:
        for source in [*snapshot.get("sources", {}).values(), snapshot.get("source"),
                       (snapshot.get("settlement_table") or {}).get("source"),
                       (snapshot.get("conditional_resistance") or {}).get("source")]:
            if source and source not in sources:
                sources.append(source)
    for source in sources:
        document.add_paragraph(str(source))
    # Compact table typography is deliberate for the PZ's dense calculations.
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                for paragraph in cell.paragraphs:
                    paragraph.paragraph_format.line_spacing = 1
                    for run in paragraph.runs:
                        if run.font.size is None or run.font.size > Pt(11):
                            run.font.size = Pt(11)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    document.save(target)
    return target
