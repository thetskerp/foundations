"""Подготовка исходных данных проекта для расчёта осадки свайного куста."""

from __future__ import annotations

from decimal import Decimal

from .catalog import Catalog
from .domain import Project
from .pile_settlement import PileSettlementInputError, PileSettlementSoilLayer, calculate_pile_group_settlement
from .soil_properties import calculate_soil_properties
from .units import Quantity, unit_weight_from_density


def project_pile_settlement(project: Project, catalog: Catalog, snapshot: dict) -> dict:
    """Вычислить осадку для обоих сочетаний II группы без неустановленного предела s_u.

    Размеры котлована принимаются равными плану ростверка. Это нижняя граница
    его пятна, поэтому влияние разгрузки не завышается. При невозможности
    доказать применимость метода возвращается явный статус.
    """
    if str(snapshot.get("calculation_method", "")).startswith("pz-assignment-"):
        return {"status": "not_calculated", "reason": "Расчёт II группы исключён из принятого алгоритма ПЗ"}
    try:
        if project.groundwater_m is None and not project.calculation_settings.get("water_absent"):
            raise PileSettlementInputError("Укажите УГВ или подтвердите его отсутствие")
        cap = snapshot["cap"]
        pile = snapshot["pile"]
        width = Decimal(cap["width_m"])
        length = Decimal(cap["length_m"])
        depth = Decimal(cap["depth_m"])
        cap_weight_ii = Decimal(cap["weight_kn"]) / Decimal(cap["weight_factor_i"])
        cover_weight_ii = Decimal(cap["backfill_weight_kn"]) / Decimal(cap["backfill_weight_factor_i"])
        pile_weight_ii = Decimal(pile["self_weight_design_kn"]) / Decimal(pile["self_weight_factor_i"])
        layers = []
        replacement = int(project.calculation_settings.get("technogenic_replacement_soil_number", 0))
        for layer in project.layers:
            number = replacement if layer.soil_number == -1 else layer.soil_number
            record = catalog.get("soil", str(number))
            if record is None:
                raise PileSettlementInputError(f"Грунт №{number} отсутствует в справочнике")
            soil = record["data"]
            if soil.get("phi_ii_deg") is None or soil.get("e_mpa") is None:
                raise PileSettlementInputError(f"Для грунта №{number} нужны φII и E")
            gamma = unit_weight_from_density(
                Quantity.of(soil["rho_ii_g_cm3"], "g/cm3"),
                conversions=project.unit_conversions).value
            submerged = None
            if project.groundwater_m is not None and layer.bottom_m > project.groundwater_m:
                submerged = calculate_soil_properties(soil, project.unit_conversions).submerged_unit_weight_kn_m3
            layers.append(PileSettlementSoilLayer(
                number, layer.top_m, layer.bottom_m, Decimal(str(soil["phi_ii_deg"])),
                Quantity.of(soil["e_mpa"], "MPa").to("kPa").value,
                gamma, submerged))
        excavation = ({"excavation_width_m": width, "excavation_length_m": length,
                       "excavation_depth_m": depth} if depth > 0 else {})
        cases = []
        for load in snapshot["loads"]:
            external = (Decimal(load["N_II_kn"]) + cap_weight_ii + cover_weight_ii +
                        len(snapshot["layout"]) * pile_weight_ii)
            result = calculate_pile_group_settlement(
                pile_positions_m=[(Decimal(item["x_m"]), Decimal(item["y_m"])) for item in snapshot["layout"]],
                pile_side_m=Decimal(pile["side_m"]), pile_length_m=Decimal(pile["length_m"]),
                cap_base_depth_m=depth, soils=layers,
                external_load_ii_kn=external,
                excavation_width_m=excavation.get("excavation_width_m"),
                excavation_length_m=excavation.get("excavation_length_m"),
                excavation_depth_m=excavation.get("excavation_depth_m"),
                groundwater_depth_m=project.groundwater_m,
            )
            cases.append({"combination": load["combination"], "external_load_ii_kn": str(external),
                          "result": result.as_dict()})
        maximum = max(cases, key=lambda item: Decimal(item["result"]["settlement_m"]))
        return {"status": "not_checked", "reason": "Численный предел осадки s_u для этого здания ещё не подтверждён",
                "inputs": {"excavation_width_m": str(width), "excavation_length_m": str(length),
                           "excavation_depth_m": str(depth),
                           "excavation_assumption": "Пятно выемки принято по плану ростверка; фактическое пятно нужно подтвердить"},
                "result": {**maximum["result"], "governing_combination": maximum["combination"],
                           "cases": [{"combination": item["combination"],
                                      "external_load_ii_kn": item["external_load_ii_kn"],
                                      "settlement_m": item["result"]["settlement_m"]} for item in cases]}}
    except (ValueError, KeyError, TypeError) as exc:
        return {"status": "not_calculated", "reason": str(exc)}
