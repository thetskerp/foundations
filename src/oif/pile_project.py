"""Inputs and calculation method identifying a pile result from the PZ example."""

from dataclasses import replace

from .domain import Project
from .project_io import input_fingerprint
from .pile_mass import concrete_unit_weight
from .pz_settlement import MODE_LECTURE, MODE_MASS, settlement_method, settlement_mode
from .units import UnitConversions


PILE_CALCULATION_METHOD = "pz-assignment-v3"
PILE_INPUT_HASH_KIND = "pile-pz-v3"
PILE_SETTING_KEYS = (
    "pile_gamma_c", "pile_type", "pile_capacity_method",
    "pile_side_m", "pile_length_m", "pile_length_step_m",
    "pile_spacing_m", "technogenic_replacement_soil_number",
    "pile_hc_m",
)


def pile_input_fingerprint(project: Project, foundation_number: int) -> str:
    """Use this foundation, geology and saved source records, without legacy inputs."""
    settings = {key: project.calculation_settings.get(key) for key in PILE_SETTING_KEYS}
    mode = settlement_mode(project.calculation_settings)
    settings["pile_settlement_stress_mode"] = mode
    if mode == MODE_MASS:
        settings["pile_concrete_unit_weight_kn_m3"] = str(concrete_unit_weight(project.calculation_settings).normalize())
    settings["settlement_step_fraction"] = project.calculation_settings.get("step", "0.2")
    settings["settlement_method"] = settlement_method(mode)
    settings["hc_mode"] = project.calculation_settings.get("hc_mode", "first_grid_point")
    settings["water_absent"] = bool(project.calculation_settings.get("water_absent"))
    settings["settlement_unit_factors"] = {
        "gravity": str(project.unit_conversions.gravity_m_s2),
        "density": str(project.unit_conversions.g_cm3_to_kg_m3),
        "modulus": str(project.unit_conversions.mpa_to_kpa),
    }
    settings["calculation_method"] = PILE_CALCULATION_METHOD
    settings["conditional_resistance"] = {
        key: project.calculation_settings.get(key)
        for key in ("rigid", "ratio", "moisture", "loose", "strength_tests", "basement_depth",
                    "basement_hcf", "basement_gamma_cf")}
    settings["conditional_resistance"].update(
        basement_enabled=project.basement_enabled,
        basement_height_m=None if project.basement_height_m is None else str(project.basement_height_m))
    snapshot = project.catalog_snapshot or {}
    load_keys = [f"{project.scheme_number}:{project.scheme_variant}:{foundation_number}:1"]
    settings["assignment_loads"] = {
        key: (snapshot.get("loads", {}).get(key) or {}).get("data") for key in load_keys}
    replacement = project.calculation_settings.get("technogenic_replacement_soil_number", 0)
    soil_numbers = {replacement if layer.soil_number == -1 else layer.soil_number for layer in project.layers}
    settings["soil_data"] = {
        str(number): (snapshot.get("soils", {}).get(str(number)) or {}).get("data")
        for number in soil_numbers}
    single = replace(project, foundations=[f for f in project.foundations if f.number == foundation_number],
                     selected_soils=[],
                     unit_conversions=UnitConversions(), basement_enabled=False, basement_height_m=None)
    return input_fingerprint(single, settings, calculation_method=None)


def pile_snapshot_is_current(project: Project, snapshot: dict) -> bool:
    mode = settlement_mode(project.calculation_settings)
    try:
        fingerprint = pile_input_fingerprint(project, snapshot["foundation_number"])
    except (ValueError, KeyError, TypeError):
        return False
    return (snapshot.get("input_hash_kind") == PILE_INPUT_HASH_KIND
            and snapshot.get("calculation_method") == PILE_CALCULATION_METHOD
            and (snapshot.get("settlement_table") or {}).get("method") == settlement_method(mode)
            and (snapshot.get("settlement_table") or {}).get("stress_mode") == mode
            and snapshot.get("input_hash") == fingerprint)


def pile_run_key(number: int, mode=MODE_LECTURE) -> str:
    settlement_method(mode)
    return f"pile:{number}:mass_balance" if mode == MODE_MASS else f"pile:{number}"
