"""Stress diagrams from the saved settlement boundaries, without recalculation."""

from dataclasses import dataclass
from decimal import Decimal
from html import escape

from .domain import FoundationKind, Project
from .pile_project import pile_snapshot_is_current
from .pz_settlement import MODE_MASS, STRESS_MODES
from .project_io import input_fingerprint
from .settlement_table import SettlementTableError, settlement_table_rows
from .units import Quantity


class StressDiagramError(ValueError):
    pass


@dataclass(frozen=True)
class StressPoint:
    z_m: Decimal
    sigma_zp_kpa: Decimal
    sigma_zg_kpa: Decimal
    half_sigma_zg_kpa: Decimal
    sigma_zy_kpa: Decimal | None


@dataclass(frozen=True)
class SoilBand:
    soil_number: int
    top_z_m: Decimal
    bottom_z_m: Decimal


@dataclass(frozen=True)
class PileScheme:
    positions: tuple[tuple[Decimal, Decimal], ...]
    side_m: Decimal
    length_m: Decimal
    cap_width_m: Decimal
    cap_length_m: Decimal
    cap_depth_m: Decimal
    cap_thickness_m: Decimal
    spread_m: Decimal

    @property
    def section_axis(self) -> int:
        spans = [max(p[i] for p in self.positions)-min(p[i] for p in self.positions) for i in (0, 1)]
        return 0 if spans[0] <= spans[1] else 1

    @property
    def section_cap_width_m(self) -> Decimal:
        return self.cap_width_m if self.section_axis == 0 else self.cap_length_m


@dataclass(frozen=True)
class StressDiagram:
    foundation_number: int
    combination: int
    kind: FoundationKind
    width_m: Decimal
    length_m: Decimal
    depth_m: Decimal
    points: tuple[StressPoint, ...]
    soils: tuple[SoilBand, ...]
    groundwater_z_m: Decimal | None
    hc_m: Decimal | None
    threshold: Decimal | None
    boundary_rule: str
    pile: PileScheme | None = None
    settlement_m: Decimal | None = None
    raw_settlement_m: Decimal | None = None
    pile_stress_mode: str | None = None


def _saved_number(data: dict, key: str) -> Decimal:
    try:
        value = Decimal(str(data[key]))
        if not value.is_finite():
            raise ValueError
        return value
    except (KeyError, ValueError, ArithmeticError, TypeError) as exc:
        raise StressDiagramError(f"В сохранённой схеме отсутствует корректное значение {key}") from exc


def _pile_scheme(snapshot: dict, geometry: dict) -> PileScheme:
    pile, cap = snapshot.get("pile", {}), snapshot.get("cap", {})
    positions = tuple((_saved_number(item, "x_m"), _saved_number(item, "y_m"))
                      for item in snapshot.get("layout", []))
    if not 1 <= len(positions) <= 6 or len(set(positions)) != len(positions):
        raise StressDiagramError("Для схемы нужны координаты от одной до шести различных свай")
    scheme = PileScheme(positions, _saved_number(pile, "side_m"), _saved_number(pile, "length_m"),
                        _saved_number(cap, "width_m"), _saved_number(cap, "length_m"),
                        _saved_number(cap, "depth_m"), _saved_number(cap, "thickness_m"),
                        _saved_number(geometry, "spread_c_m"))
    if (min(scheme.side_m, scheme.length_m, scheme.cap_width_m, scheme.cap_length_m,
            scheme.cap_thickness_m) <= 0 or scheme.cap_depth_m < 0 or scheme.spread_m < 0):
        raise StressDiagramError("Некорректные размеры свайного фундамента")
    return scheme


def build_stress_diagram(project: Project, snapshot: dict, settings: dict | None = None) -> StressDiagram:
    """Use current geometry only when it belongs to this saved calculation."""
    is_pile = snapshot.get("kind") == "pile"
    if ((is_pile and not pile_snapshot_is_current(project, snapshot))
            or (not is_pile and snapshot.get("input_hash") != input_fingerprint(project, settings))):
        raise StressDiagramError("Исходные данные изменились; для эпюры требуется пересчёт")
    foundation = next((item for item in project.foundations
                       if item.number == snapshot.get("foundation_number")), None)
    if foundation is None or any(value is None for value in (foundation.width, foundation.length, foundation.depth)):
        raise StressDiagramError("В расчёте отсутствуют размеры фундамента")
    block = snapshot.get("settlement_table") if is_pile else snapshot
    if not isinstance(block, dict):
        raise StressDiagramError("Сохранённый расчёт не содержит таблицы осадки; выполните расчёт повторно")
    if is_pile:
        geometry = block.get("geometry", {})
        b, l, d = (_saved_number(geometry, key) for key in ("width_m", "length_m", "base_depth_m"))
        pile_scheme = _pile_scheme(snapshot, geometry)
        if abs(d - pile_scheme.cap_depth_m - pile_scheme.length_m) > Decimal("0.000001"):
            raise StressDiagramError("Глубина условной подошвы не совпадает с отметкой острий свай")
    else:
        b, l, d = (value.to("m").value for value in (foundation.width, foundation.length, foundation.depth))
        pile_scheme = None
    if b <= 0 or l <= 0 or d < 0:
        raise StressDiagramError("Некорректные размеры фундамента")
    try:
        rows = settlement_table_rows(block)
    except SettlementTableError as exc:
        raise StressDiagramError(str(exc)) from exc
    if len(rows) < 2:
        raise StressDiagramError("Для эпюры нужна таблица осадки со значениями на границах слоёв")
    stress_mode = block.get("stress_mode") if is_pile else None
    if is_pile and stress_mode not in STRESS_MODES:
        raise StressDiagramError("Не сохранён поддерживаемый вариант осадки; выполните расчёт повторно")
    has_reference_stress = not is_pile or stress_mode == MODE_MASS
    points = []
    for row in rows:
        required = (1, 5, 7, 10, 11) if has_reference_stress else (1, 5, 10, 11)
        if any(row[column] is None for column in required):
            stresses = "σzp, σzg или σzy" if has_reference_stress else "σzp или σzg"
            raise StressDiagramError(f"В таблице отсутствуют граничные {stresses}; выполните расчёт повторно")
        point = StressPoint(row[1], row[5], row[10], row[11], row[7] if has_reference_stress else None)
        if (point.z_m < 0 or min(point.sigma_zp_kpa, point.sigma_zg_kpa) < 0
                or (points and point.z_m <= points[-1].z_m)):
            raise StressDiagramError("Глубины или напряжения таблицы осадки некорректны")
        points.append(point)
    if points[0].z_m != 0:
        raise StressDiagramError("В таблице отсутствует строка z = 0 на подошве")
    hc = (block.get("hc_details") if is_pile else block.get("hc")) or {}
    hc_value = block.get("hc") if is_pile else hc.get("depth")
    hc_depth = Quantity.from_dict(hc_value).to("m").value if hc_value else None
    if hc_depth is not None and not 0 <= hc_depth <= points[-1].z_m:
        raise StressDiagramError("Hc выходит за границы сохранённой таблицы")
    threshold = Decimal(str(hc["threshold"])) if hc.get("threshold") is not None else None
    total = (block.get("settlement") or {}).get("total")
    settlement = Quantity.from_dict(total).to("m").value if total else None
    raw = (block.get("settlement") or {}).get("raw_total")
    raw_settlement = Quantity.from_dict(raw).to("m").value if raw else None
    soils = tuple(SoilBand(layer.soil_number, layer.top_m - d, layer.bottom_m - d)
                  for layer in sorted(project.layers, key=lambda item: item.top_m)
                  if layer.top_m - d < points[-1].z_m and layer.bottom_m > 0)
    return StressDiagram(foundation.number, int(snapshot.get("combination", 1)),
                         FoundationKind.PAD if is_pile else foundation.kind,
                         b, l, d, tuple(points), soils,
                         None if project.groundwater_m is None else project.groundwater_m - d,
                         hc_depth, threshold, hc.get("boundary_rule", "stress"), pile_scheme, settlement,
                         raw_settlement, stress_mode)


def _number(value: Decimal | float, places: int = 2) -> str:
    return f"{value:.{places}f}".rstrip("0").rstrip(".").replace(".", ",") or "0"


def _pile_count(count: int) -> str:
    return f"{count} " + ("свая" if count == 1 else "сваи" if 2 <= count <= 4 else "свай")


def render_stress_svg(diagram: StressDiagram) -> str:
    """One stress scale; mirror σzg/σzy left, show σzp/0.5σzg right.

    Every polyline vertex is a saved boundary. Neither spline fitting nor a
    new search for the intersection/Hc is performed by this renderer.
    """
    width, height = 1400, 1050
    x0, left, right, ground_y, bottom_y = 700.0, 255.0, 1240.0, 145.0, 785.0
    end = diagram.points[-1].z_m
    sy = (bottom_y - ground_y) / float(diagram.depth_m + end)
    pile = diagram.pile
    mass = pile is not None and diagram.pile_stress_mode == MODE_MASS
    base_y = 430.0 if pile else ground_y + float(diagram.depth_m) * sy
    def y(z):
        if pile:
            return (base_y + float(z) * (base_y-ground_y) / float(diagram.depth_m)
                    if z < 0 else base_y + float(z) * (bottom_y-base_y) / float(end))
        return base_y + float(z) * sy
    series = [
        ("sigma_zp", "σzp", "#14804A", 1, False, tuple(p.sigma_zp_kpa for p in diagram.points)),
        ("sigma_zg", "σzg", "#C64735", -1, False, tuple(p.sigma_zg_kpa for p in diagram.points)),
        ("half_sigma_zg", "0,5σzg", "#365FAD", 1, True, tuple(p.half_sigma_zg_kpa for p in diagram.points)),
    ]
    if not pile or mass:
        series.append(("sigma_zy", "σzy = α·σzg,0" if mass else "σzy", "#A56809", 1 if mass else -1, False,
                       tuple(p.sigma_zy_kpa for p in diagram.points)))
    if diagram.threshold is not None and diagram.threshold != Decimal("0.5"):
        series.append(("hc_threshold", f"{_number(diagram.threshold)}σzg", "#8054A1", 1, True,
                       tuple(p.sigma_zg_kpa * diagram.threshold for p in diagram.points)))
    maximum_left = max(float(value) for _, _, _, side, _, values in series if side == -1 for value in values)
    maximum_right = max(float(value) for _, _, _, side, _, values in series if side == 1 for value in values)
    sx = min((x0 - left) / max(maximum_left, 1), (right - x0) / max(maximum_right, 1))
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
             f'<title>Эпюры напряжений {"свайного фундамента" if pile else "фундамента мелкого заложения"}</title>',
             '<desc>Ноль в центре подошвы; глубина z положительна вниз. Вершины линий взяты из таблицы осадки.</desc>',
             '<defs><pattern id="last-layer" width="12" height="12" patternUnits="userSpaceOnUse"><path d="M-3,3 L3,-3 M0,12 L12,0 M9,15 L15,9" stroke="#D3D7DD" stroke-width="1"/></pattern></defs>',
             '<rect width="1400" height="1050" fill="white"/>',
             '<g font-family="Arial" fill="#202833">']
    def text(x, yy, content, size=16, color="#202833", anchor="start", **attrs):
        extra = " ".join(f'{key}="{escape(str(value), quote=True)}"' for key, value in attrs.items())
        parts.append(f'<text x="{x:.2f}" y="{yy:.2f}" font-size="{size}" fill="{color}" text-anchor="{anchor}" {extra}>{escape(str(content))}</text>')
    def line(x1, y1, x2, y2, color="#323944", stroke=1, dash=False):
        parts.append(f'<line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" stroke="{color}" stroke-width="{stroke}"' + (' stroke-dasharray="7 5"' if dash else '') + '/>')
    def arrow(x, yy, direction=1):
        parts.append(f'<path d="M{x-4:.2f},{yy-direction*9:.2f} L{x:.2f},{yy:.2f} L{x+4:.2f},{yy-direction*9:.2f}" fill="none" stroke="#323944" stroke-width="1.3"/>')
    def vertical_dimension(xx, start, finish, label):
        line(xx, start, xx, finish)
        for at in (start, finish):
            line(xx-7, at-5, xx+7, at+5)
            line(xx+10, at, left-14, at, "#969DA6")
        text(xx-12, (start+finish)/2, label, 16, anchor="middle", transform=f"rotate(-90 {xx-12} {(start+finish)/2})")

    kind = (f"свайный · {_pile_count(len(pile.positions))}" if pile else
            "столбчатый" if diagram.kind == FoundationKind.PAD else "ленточный")
    text(55, 37, f"Фундамент №{diagram.foundation_number} · {kind} · сочетание {diagram.combination}", 23)
    subtitle = "Условная схема и эпюры напряжений по таблице осадки"
    if pile:
        if diagram.settlement_m is not None:
            subtitle += f" · s = {_number(diagram.settlement_m*1000, 3)} мм"
        elif diagram.raw_settlement_m is not None and diagram.raw_settlement_m < 0:
            subtitle += f" · ΣΔs = {_number(diagram.raw_settlement_m*1000, 3)} мм; осадка не принята"
        else:
            subtitle += " · осадка не рассчитана"
    text(55, 66, subtitle, 17, "#586575")
    note = ("Вариант 2, сравнительный: σzp=α·pполн; σzy=α·σzg,0; Δs=0,8·(σzp,ср−σzy,ср)·h/E. Ноль z — на остриях."
            if mass else
            "Лекция №5: Δs=0,8·σzp,ср·h/E. Разрез и план свай — по сохранённой расстановке; ноль z — на остриях."
            if pile else "σzg и σzy отложены влево, σzp и 0,5σzg — вправо; значения напряжений положительные.")
    text(55, 94, note, 14, "#586575")
    if pile:
        text(55, 118, "Схема условная. Масштаб глубины выше и ниже острий различается; напряжения показаны в одном масштабе.", 13, "#586575")
    last_top = y(diagram.points[-2].z_m)
    parts.append(f'<rect x="{left-12}" y="{last_top:.2f}" width="{right-left+24}" height="{bottom_y-last_top:.2f}" fill="url(#last-layer)"/>')
    # Geology is separate from the hatched final elementary integration layer.
    for band in diagram.soils:
        top = max(band.top_z_m, -diagram.depth_m)
        bottom = min(band.bottom_z_m, end)
        if bottom <= top:
            continue
        if top > -diagram.depth_m and abs(float(top)) > 1e-8:
            line(left-12, y(top), right+20, y(top), "#B6BEC8", dash=True)
        text(right+26, (y(top)+y(bottom))/2, f"ИГЭ-{band.soil_number}", 14, "#687382")
    last_label_y = base_y
    for index, point in enumerate(diagram.points):
        yy = y(point.z_m)
        line(left-12, yy, right+16, yy, "#E2E6EB")
        line(x0-5, yy, x0+5, yy, "#323944")
        if index and (yy-last_label_y >= 20 or index == len(diagram.points)-1):
            text(x0+9, yy+5, _number(point.z_m, 3), 13, "#687382")
            last_label_y=yy
    line(left-12, ground_y, right+18, ground_y, "#323944", 1.3)
    text(right+20, ground_y-10, "Поверхность", 14, anchor="end")
    water_note = ""
    if diagram.groundwater_z_m is not None:
        if -diagram.depth_m <= diagram.groundwater_z_m <= end:
            wy = y(diagram.groundwater_z_m)
            line(left-12, wy, right+18, wy, "#14899A", 1.2, True)
            text(left+10 if pile else right+20, wy-9,
                 f"УГВ: {_number(diagram.depth_m+diagram.groundwater_z_m, 3)} м от поверхности", 14, "#14899A", "start" if pile else "end")
        else:
            water_note = f"УГВ: {_number(diagram.depth_m+diagram.groundwater_z_m, 3)} м от поверхности, за пределами схемы."
    if pile:
        sx_geometry = min(480 / float(diagram.width_m), 420 / float(pile.section_cap_width_m))
        cap_bottom = y(pile.cap_depth_m-diagram.depth_m)
        cap_top = y(pile.cap_depth_m-pile.cap_thickness_m-diagram.depth_m)
        cap_half = float(pile.section_cap_width_m)*sx_geometry/2
        stem_half = min(24.0, cap_half/4)
        parts.append(f'<path id="pile-cap" d="M{x0-stem_half:.2f},{ground_y-15:.2f} L{x0-stem_half:.2f},{cap_top:.2f} L{x0-cap_half:.2f},{cap_top:.2f} L{x0-cap_half:.2f},{cap_bottom:.2f} L{x0+cap_half:.2f},{cap_bottom:.2f} L{x0+cap_half:.2f},{cap_top:.2f} L{x0+stem_half:.2f},{cap_top:.2f} L{x0+stem_half:.2f},{ground_y-15:.2f}" fill="none" stroke="#323944" stroke-width="1.6"/>')
        projected = sorted(set(position[pile.section_axis] for position in pile.positions))
        half_side = float(pile.side_m)*sx_geometry/2
        tip_height = min(14.0, (base_y-cap_bottom)*0.08)
        for index, xx_m in enumerate(projected, 1):
            xx = x0+float(xx_m)*sx_geometry
            parts.append(f'<path id="pile-section-{index}" d="M{xx-half_side:.2f},{cap_bottom:.2f} L{xx-half_side:.2f},{base_y-tip_height:.2f} L{xx:.2f},{base_y:.2f} L{xx+half_side:.2f},{base_y-tip_height:.2f} L{xx+half_side:.2f},{cap_bottom:.2f}" fill="none" stroke="#323944" stroke-width="1.6"/>')
        conditional_half = float(diagram.width_m)*sx_geometry/2
        for sign, edge in ((-1, min(projected)-pile.side_m/2), (1, max(projected)+pile.side_m/2)):
            line(x0+float(edge)*sx_geometry, cap_bottom, x0+sign*conditional_half, base_y, "#697586", 1.2, True)
        dimension_y = base_y-23
        line(x0-conditional_half, dimension_y, x0+conditional_half, dimension_y)
        for xx in (x0-conditional_half, x0+conditional_half):
            line(xx-5, dimension_y+5, xx+5, dimension_y-5)
        text(x0, dimension_y-9, f"bусл = {_number(diagram.width_m, 3)} м; lусл = {_number(diagram.length_m, 3)} м", 16, anchor="middle")
        text(x0, ground_y+25, f"Разрез по {'x' if pile.section_axis == 0 else 'y'}", 14, anchor="middle")
        text(x0-cap_half-14, cap_bottom-16, f"dр = {_number(pile.cap_depth_m, 3)} м", 14, anchor="end")
        text(x0-cap_half-14, cap_bottom+7, f"hр = {_number(pile.cap_thickness_m, 3)} м", 14, anchor="end")
        vertical_dimension(207, cap_bottom, base_y, f"L сваи = {_number(pile.length_m, 3)} м")
        # A section projects rows onto x; the plan retains every actual pile.
        px, py = 1100.0, 243.0
        plan_scale = min(155/float(pile.cap_width_m), 150/float(pile.cap_length_m))
        plan_b, plan_l = float(pile.cap_width_m)*plan_scale, float(pile.cap_length_m)*plan_scale
        parts.append(f'<g id="pile-plan" data-pile-count="{len(pile.positions)}">')
        text(px, 156, f"План · {_pile_count(len(pile.positions))}", 16, anchor="middle")
        parts.append(f'<rect x="{px-plan_b/2:.2f}" y="{py-plan_l/2:.2f}" width="{plan_b:.2f}" height="{plan_l:.2f}" fill="white" stroke="#323944" stroke-width="1.4"/>')
        line(px-plan_b/2-9, py, px+plan_b/2+13, py, "#969DA6", dash=True)
        line(px, py-plan_l/2-7, px, py+plan_l/2+13, "#969DA6", dash=True)
        text(px+plan_b/2+14, py+5, "x", 13)
        text(px+6, py-plan_l/2+15, "y", 13)
        side_px = float(pile.side_m)*plan_scale
        for index, (xx_m, yy_m) in enumerate(pile.positions, 1):
            xx, yy = px+float(xx_m)*plan_scale, py-float(yy_m)*plan_scale
            parts.append(f'<rect id="pile-plan-{index}" x="{xx-side_px/2:.2f}" y="{yy-side_px/2:.2f}" width="{side_px:.2f}" height="{side_px:.2f}" fill="#E7EBF0" stroke="#323944" stroke-width="1.2"/>')
            text(xx+side_px/2+4, yy+4, str(index), 11)
        text(px, 339, f"Ростверк {_number(pile.cap_width_m, 3)} × {_number(pile.cap_length_m, 3)} м", 13, anchor="middle")
        text(px, 378, f"Свая {_number(pile.side_m, 3)} × {_number(pile.side_m, 3)} м; c = {_number(pile.spread_m, 3)} м", 13, anchor="middle")
        parts.append('</g>')
    else:
        # The shallow concrete profile is symbolic; assigned b/l/d are dimensioned.
        pad_width = min(520.0, max(140.0, float(diagram.width_m)*sy))
        pad_height = min(28.0, max(0.0, base_y-ground_y)*0.25)
        stem_width = min(48.0, pad_width*0.2)
        parts.append(f'<path d="M{x0-stem_width/2:.2f},{ground_y-30:.2f} L{x0-stem_width/2:.2f},{base_y-pad_height:.2f} L{x0-pad_width/2:.2f},{base_y-pad_height:.2f} L{x0-pad_width/2:.2f},{base_y:.2f} L{x0+pad_width/2:.2f},{base_y:.2f} L{x0+pad_width/2:.2f},{base_y-pad_height:.2f} L{x0+stem_width/2:.2f},{base_y-pad_height:.2f} L{x0+stem_width/2:.2f},{ground_y-30:.2f}" fill="none" stroke="#323944" stroke-width="1.6"/>')
        for j in range(1,8):
            xx = x0-pad_width/2+pad_width*j/8
            line(xx, base_y-17, xx, base_y-1)
            arrow(xx, base_y-1)
        dimension_y = max(ground_y-8, base_y-pad_height-22)
        line(x0-pad_width/2, dimension_y, x0+pad_width/2, dimension_y)
        for xx in (x0-pad_width/2, x0+pad_width/2):
            line(xx-5, dimension_y+5, xx+5, dimension_y-5)
        text(x0, dimension_y-8, f"b = {_number(diagram.width_m, 3)} м; l = {_number(diagram.length_m, 3)} м", 16, anchor="middle")
    line(left-12, base_y, right+18, base_y, "#323944", 1.5)
    line(x0, ground_y-38, x0, bottom_y+31, "#697586", 1)
    arrow(x0, bottom_y+31)
    text(x0+10, bottom_y+29, "z, м (+ вниз)", 14)
    parts.append(f'<circle cx="{x0}" cy="{base_y:.2f}" r="3" fill="#202833"/>')
    text(x0+9, base_y+19, "0", 14)
    text(right+20, base_y-9 if pile else base_y+20,
         "Острия · условная подошва · z = 0" if pile else "Подошва · z = 0", 14, anchor="end")
    if diagram.depth_m > 0:
        if pile:
            text(285, ground_y+25, f"Глубина острий D = {_number(diagram.depth_m, 3)} м", 14)
        else:
            vertical_dimension(207, ground_y, base_y, f"d = {_number(diagram.depth_m, 3)} м")
    if diagram.hc_m is not None:
        hcy = y(diagram.hc_m)
        line(left-12, hcy, right+18, hcy, "#323944", 1.7, True)
        vertical_dimension(148, base_y, hcy, f"Hc = {_number(diagram.hc_m, 3)} м")
        text(right+20, hcy+21, "Hc — принятая граница", 14, anchor="end")
    else:
        vertical_dimension(148, base_y, bottom_y, f"Диапазон {_number(end, 3)} м")
    # Show all vertices; labels are in the legend to keep nearby curves legible.
    for key, label, color, side, dashed, values in series:
        coordinates = " ".join(f"{x0+side*float(value)*sx:.3f},{y(point.z_m):.3f}"
                               for point, value in zip(diagram.points, values))
        parts.append(f'<polyline id="{key}" points="{coordinates}" fill="none" stroke="{color}" stroke-width="2.6"' + (' stroke-dasharray="8 5"' if dashed else '') + '/>')
        for point, value in zip(diagram.points, values):
            parts.append(f'<circle cx="{x0+side*float(value)*sx:.3f}" cy="{y(point.z_m):.3f}" r="2.7" fill="{color}"><title>{escape(label)}: z={point.z_m} м; σ={value} кПа</title></circle>')
    # A common stress ruler makes the comparison of the two right curves explicit.
    scale_value = Decimal(10) ** max(0, len(str(int(max(maximum_left, maximum_right, 1))))-1)
    ruler_y = bottom_y+54
    ruler_end = min(float(scale_value), (right-x0)/sx)
    line(x0, ruler_y, x0+ruler_end*sx, ruler_y, "#687382")
    for value in (0, ruler_end):
        xx=x0+value*sx
        line(xx, ruler_y-4, xx, ruler_y+4, "#687382")
        text(xx, ruler_y+20, _number(value), 13, "#586575", "middle")
    text(x0+ruler_end*sx+25, ruler_y+5, "кПа · общий масштаб", 13, "#586575")
    for index, (_, label, color, _, dashed, values) in enumerate(series):
        xx=55+(index % 3)*450
        yy=899+(index // 3)*51
        line(xx, yy-5, xx+32, yy-5, color, 3, dashed)
        text(xx+43, yy, label, 17, color)
        text(xx+43, yy+21, f"z=0: {_number(values[0])}; z={_number(end, 3)}: {_number(values[-1])} кПа", 14, "#586575")
    if diagram.hc_m is None:
        footnote="Hc не принята; показан доступный диапазон таблицы."
    elif diagram.boundary_rule == "full_layer":
        footnote="Hc задана пользователем; принята нижняя граница целого слоя."
    elif diagram.boundary_rule == "stress":
        footnote=f"Hc взята из расчёта по критерию σzp ≤ {_number(diagram.threshold or Decimal('0.5'))}σzg с учётом правил Hc; пересечение заново не определяется."
    else:
        footnote="Hc взята из расчёта с учётом особого правила слоя; пересечение заново не определяется."
    if mass:
        if diagram.hc_m is None:
            footnote="Hc не принята; диагностический диапазон. Автопоиск ведётся по σzp−σzy, а не полной σzp."
        elif diagram.boundary_rule == "full_layer":
            footnote="Hc задана пользователем по границе целого слоя; для автопоиска используется разность σzp−σzy."
        elif diagram.boundary_rule == "stress":
            footnote=f"Hc: σzp−σzy = α·pнет ≤ {_number(diagram.threshold or Decimal('0.5'))}σzg с учётом правил Hc; полная σzp для поиска не используется."
        else:
            footnote="Hc взята из расчёта по разности σzp−σzy с учётом особого правила слоя."
    text(55, 1000, footnote, 14, "#586575")
    text(55, 1026, "Штриховка — последний расчётный слой. Точки — границы слоёв таблицы. " + water_note, 13, "#586575")
    parts.append('</g></svg>')
    return "\n".join(parts)
