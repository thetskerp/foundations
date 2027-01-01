"""Начальный расчёт одиночной забивной висячей сваи по СП 24.13330.2021, (7.9).

Табличные сопротивления применяются только в пределах оцифрованных строк
таблиц 7.2–7.3. Для обычного сооружения в п. 7.2.4 γc=1; значение 1,2 относится к
нормальным промежуточным опорам ЛЭП. В курсовой по указанию преподавателя
по умолчанию используется 1,2; поле настройки позволяет изменить его.
"""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from .catalog import Catalog
from .domain import Project
from .soil_properties import calculate_soil_properties
from .units import Quantity

SOURCE = "СП 24.13330.2021, п. 7.2.4, формула (7.9), таблицы 7.2–7.4"
MAX_PILES_PER_CAP = 6


class PileInputError(ValueError):
    pass


# Глубина острия: гравелистый, крупный, средний, мелкий, пылеватый песок.
# Строки таблицы 7.2; для глинистых грунтов требуются отдельные значения IL.
TIP_SAND = {
    3: (7500, 6600, 3100, 2000, 1100),
    4: (8300, 6800, 3200, 2100, 1250),
    5: (8800, 7000, 3400, 2200, 1300),
    7: (9700, 7300, 3700, 2400, 1400),
    10: (10500, 7700, 4000, 2600, 1500),
    15: (11700, 8200, 4400, 2900, 1650),
    20: (12600, 8500, 4800, 3200, 1800),
    25: (13400, 9000, 5200, 3500, 1950),
    30: (14200, 9500, 5600, 3800, 2100),
    35: (15000, 10000, 6000, 4100, 2250),
    40: (15800, 10500, 6400, 4400, 2400),
}
TIP_CLAY = {
    3: (4000, 3000, 2000, 1200, 1100, 600),
    4: (5100, 3800, 2500, 1600, 1250, 700),
    5: (6200, 4000, 2800, 2000, 1300, 800),
    7: (6900, 4300, 3300, 2200, 1400, 850),
    10: (7300, 5000, 3500, 2600, 1500, 900),
    15: (7500, 5600, 4000, 2900, 1650, 1000),
    20: (7900, 6200, 4500, 3200, 1800, 1100),
    25: (8200, 6800, 4800, 3500, 1950, 1200),
    30: (8500, 7400, 5200, 3800, 2100, 1300),
    35: (9000, 8000, 5600, 4100, 2250, 1400),
    40: (10500, 8600, 6400, 4400, 2400, 1500),
}
# Глубина середины участка: крупный/средний, мелкий, пылеватый песок;
# затем глинистый грунт при IL=0,5…1,0.
SHAFT = {
    1: (35, 23, 15, 12, 8, 4, 4, 3, 2),
    2: (42, 30, 21, 17, 12, 7, 5, 4, 4),
    3: (48, 35, 25, 20, 14, 8, 7, 6, 5),
    4: (53, 38, 27, 22, 16, 9, 8, 7, 5),
    5: (56, 40, 29, 24, 17, 10, 8, 7, 6),
    6: (58, 42, 31, 25, 18, 10, 8, 7, 6),
    8: (62, 44, 33, 26, 19, 10, 8, 7, 6),
    10: (65, 46, 34, 27, 19, 10, 8, 7, 6),
    15: (72, 51, 38, 28, 20, 11, 8, 7, 6),
    20: (79, 56, 41, 30, 20, 12, 8, 7, 6),
    25: (86, 61, 44, 32, 20, 12, 8, 7, 6),
    30: (93, 66, 47, 34, 21, 12, 9, 8, 7),
    35: (100, 70, 50, 36, 22, 13, 9, 8, 7),
    40: (107, 74, 53, 38, 23, 14, 9, 8, 7),
}
SAND_TYPES = {"Песок гравелистый": 0, "Песок крупный": 1,
              "Песок средней крупности": 2, "Песок мелкий": 3,
              "Песок пылеватый": 4}
SAND_MEDIUM_E = {
    0: (Decimal("0.55"), Decimal("0.70")),
    1: (Decimal("0.55"), Decimal("0.70")),
    2: (Decimal("0.55"), Decimal("0.70")),
    3: (Decimal("0.60"), Decimal("0.75")),
    4: (Decimal("0.60"), Decimal("0.80")),
}


def _interpolate(x: Decimal, table: dict[int, tuple[int, ...]], column: int) -> Decimal:
    keys = sorted(table)
    if not Decimal(keys[0]) <= x <= Decimal(keys[-1]):
        raise PileInputError(f"Значение {x} вне диапазона таблицы {keys[0]}…{keys[-1]}; экстраполяция запрещена")
    for key in keys:
        if x == key:
            return Decimal(table[key][column])
    for low, high in zip(keys, keys[1:]):
        if low < x < high:
            y0, y1 = Decimal(table[low][column]), Decimal(table[high][column])
            return y0 + (x - low) * (y1 - y0) / Decimal(high - low)
    raise AssertionError("Интервал интерполяции не найден")


def _soil_state(soil: dict) -> tuple[str, int | Decimal]:
    if soil.get("material_class") == "rock":
        raise PileInputError("Формула (7.9) для висячей сваи в дисперсном грунте не применяется к скале")
    name = soil["name"]
    if name.startswith("Песок"):
        sand_type = soil.get("sand_type") or name
        if sand_type not in SAND_TYPES:
            raise PileInputError("Для песка нужна подтверждённая крупность (таблицы 7.2–7.3)")
        column = SAND_TYPES[sand_type]
        e = calculate_soil_properties(soil).void_ratio
        dense_max, medium_max = SAND_MEDIUM_E[column]
        if not dense_max < e <= medium_max:
            raise PileInputError(
                f"Песок при e={e:.3f} не относится к средней плотности, даже если так записано в карточке; "
                "табличные поправки для плотного/рыхлого состояния пока не реализованы"
            )
        return "sand", column
    if name in ("Супесь", "Суглинок", "Глина"):
        il = calculate_soil_properties(soil).liquidity_index
        if il is None:
            raise PileInputError("Для глинистого грунта нужен показатель текучести IL")
        return "clay", il
    raise PileInputError(f"Для грунта «{name}» нет строки таблиц 7.2–7.3")


def _tip_resistance(depth: Decimal, soil: dict) -> Decimal:
    kind, state = _soil_state(soil)
    if kind == "sand":
        return _interpolate(depth, TIP_SAND, state)
    if not Decimal("0.1") <= state <= Decimal("0.6"):
        raise PileInputError("IL под остриём вне таблицы 7.2 (0,1…0,6)")
    values = tuple(_interpolate(depth, TIP_CLAY, i) for i in range(6))
    return _interpolate(state * 10, {i: (value,) for i, value in enumerate(values, 1)}, 0)


def _shaft_resistance(depth: Decimal, soil: dict) -> Decimal:
    kind, state = _soil_state(soil)
    if kind == "sand":
        if state == 0:
            raise PileInputError("Для гравелистого песка нет явной строки бокового сопротивления в таблице 7.3")
        if state in (1, 2):
            column = 0
        else:
            column = state - 2
        return _interpolate(depth, SHAFT, column)
    if state <= Decimal("0.2"):
        resistance = _interpolate(depth, SHAFT, 0)
    elif state < Decimal("0.3"):
        resistance = _interpolate(depth, SHAFT, 0) + (state - Decimal("0.2")) * 10 * (
            _interpolate(depth, SHAFT, 1) - _interpolate(depth, SHAFT, 0))
    else:
        if state > 1:
            raise PileInputError("IL на боковой поверхности вне таблицы 7.3")
        col = 1 + (state - Decimal("0.3")) * 10
        low = int(col)
        if col == low:
            resistance = _interpolate(depth, SHAFT, low)
        else:
            resistance = _interpolate(depth, SHAFT, low) + (col - low) * (
                _interpolate(depth, SHAFT, low + 1) - _interpolate(depth, SHAFT, low))
    # СП 24, табл. 7.3, примечание 4: для малопористых глинистых грунтов.
    e = calculate_soil_properties(soil).void_ratio
    limit = Decimal("0.6") if soil["name"] == "Глина" else Decimal("0.5")
    return resistance * (Decimal("1.15") if e < limit else Decimal(1))


@dataclass(frozen=True)
class PileSettings:
    side_m: Decimal = Decimal("0.3")
    length_m: Decimal = Decimal("6")
    gamma_c: Decimal = Decimal("1.2")
    gamma_r_tip: Decimal = Decimal(1)
    gamma_r_shaft: Decimal = Decimal(1)
    installation: str = "забивка сплошной сваи молотом без выемки грунта"


@dataclass(frozen=True)
class PileCapacityResult:
    capacity_kn: Decimal
    tip_component_kn: Decimal
    shaft_component_kn: Decimal
    tip_depth_m: Decimal
    tip_resistance_kpa: Decimal
    tip_soil_number: int
    effective_tip_soil_number: int
    area_m2: Decimal
    perimeter_m: Decimal
    segments: tuple[dict, ...]
    gamma_c: Decimal
    source: str = SOURCE

    @property
    def gamma_c_explanation(self) -> str:
        return ("По заданию преподавателя значение по умолчанию γc=1,2; "
                "коэффициент можно изменить в настройках проекта. "
                f"В этом расчёте принято γc={self.gamma_c}")

    def as_snapshot(self) -> dict:
        return {
            "Fd_kn": str(self.capacity_kn), "R_kpa": str(self.tip_resistance_kpa),
            "tip_component_kn": str(self.tip_component_kn),
            "shaft_component_kn": str(self.shaft_component_kn),
            "tip_depth_m": str(self.tip_depth_m), "tip_soil_number": self.tip_soil_number,
            "effective_tip_soil_number": self.effective_tip_soil_number,
            "area_m2": str(self.area_m2), "perimeter_m": str(self.perimeter_m),
            "gamma_c": str(self.gamma_c), "gamma_c_explanation": self.gamma_c_explanation,
            "gamma_r_tip": "1", "gamma_r_shaft": "1",
            "segments": [{key: str(value) if isinstance(value, Decimal) else value
                          for key, value in item.items()} for item in self.segments],
            "formula": "Fd = γc(γR,R·R·A + u·ΣγR,f·fi·hi)", "source": self.source,
        }


def pile_settings_from_project(project: Project) -> PileSettings:
    """Общие настройки проекта; старые проекты получают пилотные значения."""
    data = project.calculation_settings
    try:
        return PileSettings(
            side_m=Decimal(str(data.get("pile_side_m", "0.3")).replace(",", ".")),
            length_m=Decimal(str(data.get("pile_length_m", "6")).replace(",", ".")),
            gamma_c=Decimal(str(data.get("pile_gamma_c", "1.2")).replace(",", ".")),
        )
    except Exception as exc:
        raise PileInputError("Неверные числовые настройки сваи в проекте") from exc


def calculate_project_pile(project: Project, catalog: Catalog, foundation_number: int) -> PileCapacityResult:
    return driven_hanging_pile_capacity(project, catalog, foundation_number, pile_settings_from_project(project))


def driven_hanging_pile_capacity(project: Project, catalog: Catalog, foundation_number: int,
                                 settings: PileSettings = PileSettings()) -> PileCapacityResult:
    foundation = next((f for f in project.foundations if f.number == foundation_number), None)
    if foundation is None or foundation.depth is None:
        raise PileInputError("Нужна глубина ростверка из фундамента мелкого заложения")
    cap_depth = foundation.depth.to("m").value
    try:
        side, length, gamma_c = (Decimal(str(value).replace(",", ".")) for value in
                                (settings.side_m, settings.length_m, settings.gamma_c))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise PileInputError("Неверные числовые настройки сваи") from exc
    if any(not value.is_finite() for value in (side, length, gamma_c)):
        raise PileInputError("Размеры сваи и γc должны быть конечными числами")
    if side <= 0 or length < 6 or cap_depth < 0 or gamma_c <= 0:
        raise PileInputError("Сечение должно быть положительным, длина сваи — не менее 6 м")
    if settings.installation != "забивка сплошной сваи молотом без выемки грунта":
        raise PileInputError("Для другого способа погружения нужны коэффициенты таблицы 7.4")
    if settings.gamma_r_tip != 1 or settings.gamma_r_shaft != 1:
        raise PileInputError("Для выбранного способа таблица 7.4 задаёт γR,R=γR,f=1")
    tip = cap_depth + length
    if tip < 3:
        raise PileInputError("Острие сваи должно быть заглублено не менее 3 м по таблице 7.2")
    def soil_record(number: int) -> tuple[dict, int]:
        effective = number
        if number == -1:
            try:
                effective = int(project.calculation_settings.get("technogenic_replacement_soil_number", 0))
            except (TypeError, ValueError) as exc:
                raise PileInputError("Неверный номер заменяющего грунта для техногенного слоя") from exc
            if effective == -1:
                raise PileInputError("Техногенный слой нельзя заменить самим собой")
        record = catalog.get("soil", str(effective))
        if record is None:
            raise PileInputError(f"Грунт №{effective} отсутствует в каталоге")
        return record["data"], effective

    layers = sorted(project.layers, key=lambda x: x.top_m)
    if any(right.top_m < left.bottom_m for left, right in zip(layers, layers[1:])):
        raise PileInputError("В геологическом разрезе есть пересечение слоёв")
    current = cap_depth
    segments = []
    while current < tip:
        matching = [layer for layer in layers if layer.top_m <= current < layer.bottom_m]
        if len(matching) != 1:
            raise PileInputError(f"Нет единственного грунтового слоя на глубине {current} м")
        layer = matching[0]
        end = min(tip, layer.bottom_m, current + Decimal(2))
        soil, effective_number = soil_record(layer.soil_number)
        mid = (current + end) / 2
        fi = _shaft_resistance(mid, soil)
        segments.append({"soil_number": layer.soil_number,
                         "effective_soil_number": effective_number, "top_m": current,
                         "bottom_m": end, "middle_m": mid, "fi_kpa": fi,
                         "fi_hi_kn_m": fi * (end - current)})
        current = end
    bearing = next((layer for layer in layers if layer.top_m <= tip < layer.bottom_m), None)
    if bearing is None:
        raise PileInputError("Грунт под остриём сваи не определён")
    soil, effective_tip_number = soil_record(bearing.soil_number)
    r = _tip_resistance(tip, soil)
    area = side * side
    perimeter = 4 * side
    tip_force = r * area * settings.gamma_r_tip
    shaft_force = perimeter * sum((item["fi_hi_kn_m"] for item in segments), Decimal(0)) * settings.gamma_r_shaft
    return PileCapacityResult(gamma_c * (tip_force + shaft_force),
                              tip_force, shaft_force, tip, r, bearing.soil_number,
                              effective_tip_number, area, perimeter, tuple(segments), gamma_c)
