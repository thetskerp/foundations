"""Independent arithmetic cases for the conditional-foundation table from PZ."""

import copy
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

from oif.catalog import Catalog
from oif.domain import FoundationInput, FoundationKind, GeologyLayer, Profile, Project
from oif.hc import HcSearchMode, StressLayer, find_hc, geostatic_stress
from oif.pile_design import CALCULATION_METHOD
from oif.pile_project import PILE_INPUT_HASH_KIND, pile_input_fingerprint, pile_run_key, pile_snapshot_is_current
from oif.project_io import load_project, save_project
from oif.pz_settlement import METHOD, METHOD_MASS, MODE_LECTURE, MODE_MASS, STRESS_SOURCE, build_pz_settlement_table, settlement_mode, settlement_method, stress_formulas
from oif.seed import install_pilot_catalog
from oif.settlement_table import settlement_table_rows
from oif.settlement import EXCEL_SOURCE, SettlementInputError, SettlementSoilLayer, calculate_settlement
from oif.units import Quantity, UnitConversions


class PzSettlementTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.catalog = Catalog(Path(directory.name) / "catalog.sqlite")
        install_pilot_catalog(self.catalog)
        self.catalog.put("soil", "999", 1, {
            "rho_ii_g_cm3": "2", "rho_s_g_cm3": "2.7", "w": "0.2",
            "phi_ii_deg": "0", "e_mpa": "10",
        }, "independent arithmetic fixture")
        self.project = Project("Таблица", layers=[GeologyLayer("one", 999, D(0), D(20))],
                               calculation_settings={"water_absent": True, "step": "0.2"},
                               unit_conversions=UnitConversions(gravity_m_s2=D(10)))
        self.snapshot = {"pile": {"side_m": "0.3", "length_m": "6", "tip_depth_m": "8"},
                         "cap": {"depth_m": "2"}, "loads": [{"N_kn": "90"}],
                         "layout": [{"x_m": "0", "y_m": "0"}]}

    def build(self):
        return build_pz_settlement_table(self.project, self.catalog, self.snapshot)

    def test_numeric_pile_table_uses_only_load_stress_and_has_no_unloading_component(self):
        self.project.calculation_settings["pile_hc_m"] = "0.12"
        block = self.build()
        self.assertEqual(block["status"], "calculated")
        self.assertEqual(D(block["geometry"]["pressure_kpa"]), D(1000))
        rows = settlement_table_rows(block)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0][1:6], (D(0), D(0), D(0), D(1), D(1000)))
        self.assertEqual(rows[1][5:11], (D(960), D(980), None, None, None, D("161.2")))
        self.assertIsNone(rows[2][7])
        self.assertEqual(block["stress_mode"], MODE_LECTURE)
        self.assertIn("PDF с. 6", block["stress_source"])
        self.assertNotIn("σzy", str(block["formulas"]) + block["source"] + block["reason"])
        for layer in block["settlement"]["layers"]:
            for name in ("sigma_zy_top", "sigma_zy_bottom", "sigma_zy_average", "stress_difference"):
                self.assertIsNone(layer[name])
        # Hand calculation: .8*.06*(980 + 880)/10000.
        self.assertEqual(D(block["settlement"]["total"]["value"]), D("0.008928"))
        self.assertEqual(rows[2][-1], D(10))

    def test_stresses_match_reference_excel_foundation_1_rows_3_to_6(self):
        # Source: Расчет (3).xlsx, «Фундамент 1», E3:K6 and P3=200 kPa.
        # These are the saved workbook inputs/outputs, not generated pile geometry.
        self.assertIn("Расчет (3).xlsx", EXCEL_SOURCE)
        self.assertNotIn("Расчет (3).xlsx", STRESS_SOURCE)
        stress = [StressLayer(999, D(0), D(20), Quantity.of("20.6", "kN/m3"))]
        table = calculate_settlement(
            kind=FoundationKind.PAD, width=Quantity.of("4.8", "m"), length=Quantity.of("4.8", "m"),
            pressure=Quantity.of(200, "kPa"), base_depth=Quantity.of("2.7", "m"),
            h_c=Quantity.of("2.88", "m"), step_fraction=D("0.2"),
            soils=[SettlementSoilLayer(999, D(0), D(20), Quantity.of(10, "MPa"))],
            geostatic_stress_at=lambda depth: geostatic_stress(depth, stress, None), use_stress_difference=True)
        expected = [
            ("200", "192", "196", "55.62", "72.38016", "64.00008", "131.99992"),
            ("192", "160", "176", "72.38016", "76.1376", "74.25888", "101.74112"),
            ("160", "121.2", "140.6", "76.1376", "69.658488", "72.898044", "67.701956"),
        ]
        for layer, values in zip(table.layers, expected):
            actual = (layer.sigma_zp_top, layer.sigma_zp_bottom, layer.sigma_zp,
                      layer.sigma_zy_top, layer.sigma_zy_bottom, layer.sigma_zy_average, layer.stress_difference)
            self.assertEqual(tuple(x.value for x in actual), tuple(map(D, values)))

    def test_lecture_hc_at_base_does_not_invent_a_zero_settlement(self):
        self.project.profile = Profile.LECTURE_HC_02
        self.snapshot["loads"][0]["N_kn"] = "2.7"  # p=30 < 0.2*sigma_zg,0=32.
        block = self.build()
        self.assertEqual(block["status"], "not_calculated")
        self.assertIsNone(block["hc"])
        self.assertIsNone(block["settlement"]["total"])
        self.assertIn("уже на подошве", block["reason"])
        self.assertGreater(len(settlement_table_rows(block)), 1)
        self.assertTrue(all(x["settlement"] is None for x in block["settlement"]["layers"]))

    def test_reference_excel_stops_at_complete_point_4_8_instead_of_interpolating(self):
        stress = [StressLayer(999, D(0), D(20), Quantity.of("20.6", "kN/m3"))]
        geometry = dict(kind=FoundationKind.PAD, width=Quantity.of("4.8", "m"),
                        length=Quantity.of("4.8", "m"), pressure=Quantity.of(200, "kPa"),
                        base_depth=Quantity.of("2.7", "m"))
        boundary = find_hc(**geometry, profile=Profile.SP_HC_05_LECTURE_SETTLEMENT,
                           mode=HcSearchMode.LINEAR_CROSSING, layers=stress,
                           groundwater_m=None, grid_step=Quantity.of("0.96", "m"))
        self.assertEqual(boundary.depth.value, D("4.80"))
        self.assertEqual(boundary.points[-1].sigma_zp_kpa, D("67.2"))
        self.assertEqual(boundary.points[-1].sigma_zg_kpa / 2, D("77.25"))
        self.assertGreater(boundary.points[-2].sigma_zp_kpa, boundary.points[-2].sigma_zg_kpa / 2)
        table = calculate_settlement(**geometry, h_c=boundary.depth, step_fraction=D("0.2"),
            soils=[SettlementSoilLayer(999, D(0), D(20), Quantity.of(10, "MPa"))],
            geostatic_stress_at=lambda depth: geostatic_stress(depth, stress, None), use_stress_difference=True)
        self.assertEqual(table.layers[-1].z_top_m, D("3.84"))
        self.assertEqual(table.layers[-1].z_bottom_m, D("4.80"))
        self.assertEqual(table.layers[-1].bottom_m - table.layers[-1].top_m, D("0.96"))

    def test_empty_manual_hc_uses_same_automatic_sp_boundary_and_formula(self):
        self.snapshot["loads"][0]["N_kn"] = "3.6"  # p=40, sigma_zg,0=160.
        block = self.build()
        self.assertEqual(block["hc_origin"], "automatic")
        self.assertEqual(D(block["hc"]["value"]), D("0.18"))  # First complete .06 m layer below SP minimum .15 m.
        self.assertEqual(block["hc_details"]["threshold"], "0.5")
        # h=.06,.06,.06; p=40, alpha=1,.96,.8,.606; zero unloading.
        # .8/10000*.06*(39.2 + 35.2 + 28.12).
        self.assertEqual(D(block["settlement"]["raw_total"]["value"]), D("0.000492096"))
        self.assertEqual(D(block["settlement"]["layers"][-1]["bottom_m"])
                         - D(block["settlement"]["layers"][-1]["top_m"]), D("0.06"))
        self.assertEqual(block["settlement"]["total"], block["settlement"]["raw_total"])

    def test_auto_hc_honours_profile_and_legacy_crossing_cannot_trim_last_layer(self):
        first = self.build()
        self.project.calculation_settings["hc_mode"] = "linear_crossing"
        linear = self.build()
        self.assertEqual(linear["hc"], first["hc"])
        self.assertEqual(linear["hc_details"]["mode"], "first_grid_point")
        self.project.profile = Profile.LECTURE_HC_02
        lecture = self.build()
        self.assertEqual(lecture["hc_details"]["threshold"], "0.2")
        self.assertGreater(D(lecture["hc"]["value"]), D(linear["hc"]["value"]))
        self.assertEqual(D(lecture["settlement"]["layers"][-1]["z_bottom_m"]), D(lecture["hc"]["value"]))

    def test_manual_hc_ends_at_the_lower_boundary_of_a_whole_layer(self):
        self.project.calculation_settings["pile_hc_m"] = "0.1"
        block = self.build()
        self.assertEqual(block["hc_details"]["requested_depth"]["value"], "0.1")
        self.assertEqual(D(block["hc"]["value"]), D("0.12"))
        self.assertEqual(len(block["settlement"]["layers"]), 2)
        for layer in block["settlement"]["layers"]:
            self.assertEqual(D(layer["bottom_m"]) - D(layer["top_m"]), D("0.06"))

    def test_geology_ending_before_auto_hc_keeps_diagnostic_rows(self):
        self.project.layers = [GeologyLayer("short", 999, D(0), D("8.01"))]
        block = self.build()
        self.assertIsNone(block["hc"])
        self.assertIsNone(block["settlement"]["total"])
        self.assertIn("Автоматическая Hc не определена", block["reason"])
        self.assertEqual(block["settlement"]["layers"][-1]["bottom_m"], "8.01")

    def test_manual_hc_outside_geology_preserves_diagnostics_without_auto_override(self):
        self.project.calculation_settings["pile_hc_m"] = "100"
        block = self.build()
        self.assertEqual(block["hc_origin"], "manual")
        self.assertIsNone(block["hc"])
        self.assertIsNone(block["settlement"]["total"])
        self.assertIn("превышает доступные", block["reason"])
        self.assertGreater(len(settlement_table_rows(block)), 1)
        self.assertTrue(all(x["settlement"] is None for x in block["settlement"]["layers"]))

    def test_small_load_does_not_subtract_the_existing_geostatic_stress(self):
        self.snapshot["loads"][0]["N_kn"] = "3.6"
        self.project.calculation_settings["pile_hc_m"] = "0.12"
        block = self.build()
        self.assertEqual(block["status"], "calculated")
        self.assertEqual(D(block["settlement"]["total"]["value"]), D("0.00035712"))
        for layer in block["settlement"]["layers"]:
            self.assertIsNone(layer["sigma_zy_average"])
            self.assertGreater(D(layer["sigma_zg_top"]["value"]), D(layer["sigma_zp_top"]["value"]))
            self.assertIsNone(layer["stress_difference"])

    def test_pashkov_conditional_geometry_and_pressure_match_independent_values(self):
        self.project.unit_conversions = UnitConversions()
        self.project.groundwater_m = D("11.6")
        self.project.calculation_settings["water_absent"] = False
        self.project.layers = [GeologyLayer("29", 29, D(0), D("4.8")),
                               GeologyLayer("40", 40, D("4.8"), D("11.6")),
                               GeologyLayer("81", 81, D("11.6"), D("21.6"))]
        self.snapshot.update(pile={"side_m": "0.3", "length_m": "14", "tip_depth_m": "16"},
                             loads=[{"N_kn": "2350"}],
                             layout=[{"x_m": x, "y_m": y} for x in ("-.5", ".5") for y in ("-1", "0", "1")])
        block = self.build()
        for key, expected in {"phi_average_deg": "30.0857142857143", "spread_c_m": "1.8484619686485064",
                              "width_m": "4.9969239372970128", "length_m": "5.9969239372970128",
                              "area_m2": "29.9661727724288935", "pressure_kpa": "78.4217596903857768",
                              "sigma_zg_base_kpa": "272.94983890309106092"}.items():
            self.assertAlmostEqual(D(block["geometry"][key]), D(expected), places=11, msg=key)
        self.assertEqual(block["status"], "calculated")
        self.assertAlmostEqual(D(block["hc"]["value"]), D("2.99815436237820768"), places=14)
        self.assertAlmostEqual(D(block["settlement"]["total"]["value"]),
                               D("0.01169794181057676870760641957"), places=16)
        self.assertTrue(all(x["sigma_zy_average"] is None
                            for x in block["settlement"]["layers"]))
        for legacy_mode in ("none", "pz"):
            self.project.calculation_settings["pile_settlement_stress_mode"] = legacy_mode
            self.assertEqual(self.build(), block)
        self.project.calculation_settings["pile_settlement_stress_mode"] = MODE_MASS
        self.snapshot["cap"].update(width_m="3.3", length_m="3.4", thickness_m=".5")
        mass = self.build()
        self.assertEqual(mass["status"], "calculated")
        self.assertEqual(mass["hc"], block["hc"])
        self.assertEqual(mass["geometry"]["area_m2"], block["geometry"]["area_m2"])
        for key, expected in {
            "pile_replacement_kn": "39.4888505923308271", "cap_replacement_kn": "30.219387",
            "full_pressure_kpa": "353.6978295113092141", "net_pressure_kpa": "80.7479906082181531",
        }.items():
            self.assertAlmostEqual(D(mass["weight_breakdown"][key]), D(expected), places=11)
        self.assertAlmostEqual(D(mass["settlement"]["total"]["value"]), D(".01204493879230993724"), places=16)
        sigma0 = D(mass["geometry"]["sigma_zg_base_kpa"])
        for layer in mass["settlement"]["layers"]:
            self.assertEqual(D(layer["sigma_zy_bottom"]["value"]), D(layer["alpha_bottom"]) * sigma0)
        net = D(mass["geometry"]["net_pressure_kpa"])
        self.assertEqual(mass["geometry"]["hc_pressure_kpa"], str(net))
        self.assertEqual(D(mass["hc_details"]["points"][0]["sigma_zp_kpa"]), net)

    def test_pashkov_single_pile_settlement_matches_independent_layer_sum(self):
        self.project.unit_conversions = UnitConversions()
        self.project.groundwater_m = D("11.6")
        self.project.calculation_settings["water_absent"] = False
        self.project.layers = [GeologyLayer("29", 29, D(0), D("4.8")),
                               GeologyLayer("40", 40, D("4.8"), D("11.6")),
                               GeologyLayer("81", 81, D("11.6"), D("21.6"))]
        self.snapshot["loads"][0]["N_kn"] = "100"
        block = self.build()
        self.assertEqual(block["status"], "calculated")
        self.assertAlmostEqual(D(block["geometry"]["area_m2"]), D("3.15758023605259809"), places=14)
        self.assertAlmostEqual(D(block["hc"]["value"]), D("1.066174884800301096"), places=14)
        expected_mm = (D("0.802188026997956665"), D("0.720332105875716189"),
                       D("0.575447125489350546"))
        for layer, expected in zip(block["settlement"]["layers"], expected_mm):
            self.assertAlmostEqual(D(layer["settlement"]["value"]) * 1000, expected, places=14)
        self.assertAlmostEqual(D(block["settlement"]["total"]["value"]),
                               D("0.0020979672583630234"), places=16)
        for legacy_mode in ("none", "pz"):
            self.project.calculation_settings["pile_settlement_stress_mode"] = legacy_mode
            self.assertEqual(self.build(), block)
        self.project.calculation_settings["pile_settlement_stress_mode"] = MODE_MASS
        self.snapshot["cap"].update(width_m="1.8", length_m="1", thickness_m=".5")
        mass = self.build()
        self.assertEqual(mass["status"], "calculated")
        self.assertEqual(mass["hc"], block["hc"])
        self.assertEqual(mass["geometry"]["area_m2"], block["geometry"]["area_m2"])
        for key, expected in {
            "pile_replacement_kn": "2.76760224", "cap_replacement_kn": "4.84803",
            "full_pressure_kpa": "192.5571418022825732", "net_pressure_kpa": "34.0816778022825732",
        }.items():
            self.assertAlmostEqual(D(mass["weight_breakdown"][key]), D(expected), places=11)
        self.assertAlmostEqual(D(mass["settlement"]["total"]["value"]), D(".00225774072927556191"), places=16)
        self.assertEqual(mass["geometry"]["width_m"], mass["geometry"]["length_m"])

    def test_legacy_pz_inputs_do_not_restore_geostatic_subtraction(self):
        # Preserve these geometry/load inputs while changing only the active formula.
        self.catalog.put("soil", "999", 2, {
            "rho_ii_g_cm3": "1.875", "rho_s_g_cm3": "2.7", "w": "0.2",
            "phi_ii_deg": "0", "e_mpa": "10",
        }, "PZ stress-row fixture; E is an independent arithmetic input")
        self.project.calculation_settings.update(pile_settlement_stress_mode="pz", pile_hc_m="1.16")
        self.snapshot.update(pile={"side_m": "0.3", "length_m": "11.7", "tip_depth_m": "13.7"},
                             loads=[{"N_kn": str(D("558.61") * D("2.9") ** 2)}],
                             layout=[{"x_m": x, "y_m": y} for x in ("-1.3", "1.3") for y in ("-1.3", "1.3")])
        block = self.build()
        self.assertEqual(block["stress_mode"], MODE_LECTURE)
        self.assertEqual(block["status"], "calculated")
        rows = settlement_table_rows(block)
        self.assertEqual(rows[0][5], D("558.61"))
        self.assertIsNone(rows[0][7])
        self.assertEqual((rows[0][6], rows[0][8], rows[0][9]), (None, None, None))
        self.assertEqual(rows[1][10], D("267.75"))
        self.assertIsNone(rows[1][7])
        self.assertEqual(rows[2][10], D("278.625"))
        self.assertIsNone(rows[2][7])
        # Lecture 5, p.6: .8*.58/10000*(547.4378+491.5768).
        expected = D(".8") * D(".58") / D(10000) * (D("547.4378") + D("491.5768"))
        self.assertEqual(D(block["settlement"]["total"]["value"]), expected)
        self.assertNotIn("sigma_zy", block["formulas"])
        self.assertEqual(block["formulas"], stress_formulas())

    def test_obsolete_mode_setting_cannot_change_active_formula_or_fingerprint(self):
        missing = self.build()
        fingerprint = pile_input_fingerprint(self.project, 3)
        for old_setting in ("none", "pz", MODE_LECTURE, "unsupported", None):
            self.project.calculation_settings["pile_settlement_stress_mode"] = old_setting
            self.assertEqual(self.build(), missing)
            self.assertEqual(pile_input_fingerprint(self.project, 3), fingerprint)
        for old_mode in ("none", "pz"):
            with self.assertRaises(ValueError):
                stress_formulas(old_mode)

    def test_lecture_hash_and_results_ignore_comparative_concrete_setting(self):
        fingerprint = pile_input_fingerprint(self.project, 3)
        original = self.build()
        for concrete in ("25", "30", "NaN", "-1"):
            self.project.calculation_settings["pile_concrete_unit_weight_kn_m3"] = concrete
            self.assertEqual(pile_input_fingerprint(self.project, 3), fingerprint)
            self.assertEqual(self.build(), original)

    def test_pile_fingerprint_tracks_resistance_inputs_and_ignores_other_foundation_text(self):
        project = copy.deepcopy(self.project)
        project.foundations = [FoundationInput(number, FoundationKind.PAD, Quantity.of(3, "m"),
                                               Quantity.of(4, "m"), Quantity.of(2, "m"))
                               for number in (3, 99)]
        project.catalog_snapshot = {"soils": {"999": self.catalog.get("soil", "999")}}
        fingerprint = pile_input_fingerprint(project, 3)
        self.assertEqual(pile_input_fingerprint(copy.deepcopy(project), 3), fingerprint)
        irrelevant = copy.deepcopy(project)
        irrelevant.name = "Updated project title"
        irrelevant.profile_name = "Updated profile title"
        irrelevant.report_settings = {"title": "Updated report text"}
        irrelevant.foundations[1] = replace(irrelevant.foundations[1], depth=Quantity.of(3, "m"))
        self.assertEqual(pile_input_fingerprint(irrelevant, 3), fingerprint)
        for field, value in (("phi_ii_deg", "20"), ("c_ii_kpa", "15"), ("rho_ii_g_cm3", "2.1")):
            relevant = copy.deepcopy(project)
            relevant.catalog_snapshot["soils"]["999"]["data"][field] = value
            self.assertNotEqual(pile_input_fingerprint(relevant, 3), fingerprint)
        for field, value in (("basement_depth", "1.5"), ("basement_hcf", "0.2"),
                             ("basement_gamma_cf", "20"), ("rigid", True), ("strength_tests", True)):
            relevant = copy.deepcopy(project)
            relevant.calculation_settings[field] = value
            self.assertNotEqual(pile_input_fingerprint(relevant, 3), fingerprint)
        legacy = {"foundation_number": 3, "input_hash_kind": "pile-pz-v2",
                  "calculation_method": "pz-assignment-v2", "input_hash": fingerprint,
                  "settlement_table": {"method": METHOD, "stress_mode": MODE_LECTURE}}
        self.assertFalse(pile_snapshot_is_current(project, legacy))

    def test_mode_specific_fingerprints_and_both_results_survive_project_round_trip(self):
        self.project.calculation_settings["pile_hc_m"] = ".12"
        self.snapshot["cap"].update(width_m=".3", length_m=".3", thickness_m=".5")
        lecture = self.build()
        def result(block):
            return {"foundation_number": 3, "input_hash_kind": PILE_INPUT_HASH_KIND,
                    "calculation_method": CALCULATION_METHOD, "settlement_table": block,
                    "input_hash": pile_input_fingerprint(self.project, 3)}
        first = result(lecture)
        self.project.calculation_settings["pile_settlement_stress_mode"] = MODE_MASS
        mass = self.build()
        second = result(mass)
        self.assertEqual(mass["method"], METHOD_MASS)
        self.assertNotEqual(first["input_hash"], second["input_hash"])
        self.assertTrue(pile_snapshot_is_current(self.project, second))
        self.assertFalse(pile_snapshot_is_current(self.project, first))
        self.project.calculation_settings["pile_concrete_unit_weight_kn_m3"] = "25.0"
        self.assertEqual(pile_input_fingerprint(self.project, 3), second["input_hash"])
        self.project.calculation_settings["pile_concrete_unit_weight_kn_m3"] = "26"
        self.assertFalse(pile_snapshot_is_current(self.project, second))
        self.project.calculation_settings["pile_concrete_unit_weight_kn_m3"] = "25"
        self.project.calculation_runs = {
            pile_run_key(3): {"kind": "pile", "snapshot": first},
            pile_run_key(3, MODE_MASS): {"kind": "pile", "snapshot": second},
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'two-variants.oifproj'
            save_project(self.project, path)
            reopened = load_project(path)
        self.assertEqual(reopened.calculation_runs, self.project.calculation_runs)
        self.assertTrue(pile_snapshot_is_current(reopened, second))
        reopened.calculation_settings["pile_settlement_stress_mode"] = MODE_LECTURE
        self.assertTrue(pile_snapshot_is_current(reopened, first))
        for old in (None, "none", "pz", "unsupported"):
            self.assertEqual(settlement_mode({"pile_settlement_stress_mode": old}), MODE_LECTURE)
        self.assertEqual(settlement_method(MODE_LECTURE), METHOD)
        self.assertEqual(pile_run_key(3), "pile:3")
        self.assertEqual(pile_run_key(3, MODE_MASS), "pile:3:mass_balance")

    def test_layer_contact_splits_rows_and_preserves_layer_modulus(self):
        self.project.layers = [GeologyLayer("first", 999, D(0), D("8.03")),
                               GeologyLayer("second", 29, D("8.03"), D(20))]
        self.project.calculation_settings["pile_hc_m"] = "0.12"
        block = self.build()
        layers = block["settlement"]["layers"]
        self.assertEqual(layers[0]["bottom_m"], "8.03")
        self.assertEqual(layers[0]["soil"], 999)
        self.assertEqual(layers[1]["soil"], 29)
        self.assertEqual(D(layers[0]["sigma_zg_bottom"]["value"]), D("160.6"))
        self.assertEqual(layers[0]["sigma_zp_bottom"], layers[1]["sigma_zp_top"])

    def test_missing_modulus_and_out_of_range_hc_remain_explicit(self):
        self.project.groundwater_m = D("8.03")
        self.project.calculation_settings["water_absent"] = False
        self.project.calculation_settings["pile_hc_m"] = "0.12"
        old = self.catalog.get("soil", "999")
        self.catalog.put("soil", "999", 2, {**old["data"], "e_mpa": None}, "missing E fixture")
        block = self.build()
        self.assertGreater(len(settlement_table_rows(block)), 1)
        self.assertIsNone(block["settlement"]["total"])
        self.assertIn("отсутствует E", block["reason"])
        self.assertEqual(block["settlement"]["layers"][0]["bottom_m"], "8.03")
        self.assertEqual(D(block["settlement"]["layers"][0]["sigma_zg_bottom"]["value"]), D("160.6"))
        for invalid in ("-1", "NaN", "100"):
            self.project.calculation_settings["pile_hc_m"] = invalid
            block = self.build()
            self.assertEqual(block["status"], "not_calculated")
            self.assertIsNone(block["settlement"]["total"])
            self.assertTrue(block["reason"])

    def test_custom_modulus_conversion_keeps_input_mpa_in_the_table(self):
        self.project.calculation_settings["pile_hc_m"] = "0.12"
        self.project.unit_conversions = replace(self.project.unit_conversions, mpa_to_kpa=D(2000))
        block = self.build()
        self.assertEqual(settlement_table_rows(block)[1][-1], D(10))
        self.assertEqual(block["settlement"]["layers"][0]["modulus"], {"value": "10", "unit": "MPa"})
        self.assertEqual(D(block["settlement"]["total"]["value"]), D("0.008928") / 2)

    def test_explicitly_disabled_unloading_keeps_geostatic_data_without_computing_zy(self):
        arguments = dict(
            kind=FoundationKind.PAD, width=Quantity.of(1, "m"), length=Quantity.of(1, "m"),
            pressure=Quantity.of(200, "kPa"), base_depth=Quantity.of(2, "m"),
            h_c=Quantity.of(".4", "m"), step_fraction=D(".2"),
            soils=[SettlementSoilLayer(999, D(0), D(20), Quantity.of(10, "MPa"))],
            geostatic_stress_at=lambda depth: Quantity(depth.value * 20, "kPa"))
        default = calculate_settlement(**arguments)
        explicit = calculate_settlement(**arguments, compute_unloading_stress=True)
        self.assertEqual(default, explicit)
        self.assertIsNotNone(default.layers[0].sigma_zy_top)
        lecture = calculate_settlement(**arguments, compute_unloading_stress=False)
        self.assertEqual(lecture.total.value, D(".005952"))  # .8*.2*(196+176)/10000.
        self.assertEqual(lecture.total, default.total)
        for layer in lecture.layers:
            self.assertIsNotNone(layer.sigma_zg_top)
            self.assertIsNotNone(layer.sigma_zg_bottom)
            self.assertIsNone(layer.sigma_zy_top)
            self.assertIsNone(layer.sigma_zy_bottom)
            self.assertIsNone(layer.sigma_zy_average)
            self.assertIsNone(layer.stress_difference)

    def test_invalid_unloading_flags_and_conflicting_combinations_are_rejected(self):
        arguments = dict(
            kind=FoundationKind.PAD, width=Quantity.of(1, "m"), length=Quantity.of(1, "m"),
            pressure=Quantity.of(200, "kPa"), base_depth=Quantity.of(2, "m"),
            h_c=Quantity.of(".4", "m"),
            soils=[SettlementSoilLayer(999, D(0), D(20), Quantity.of(10, "MPa"))])
        invalid = [
            {"compute_unloading_stress": value} for value in (0, 1, None, "false")
        ] + [
            {"use_stress_difference": None},
            {"compute_unloading_stress": False, "use_stress_difference": True},
            {"compute_unloading_stress": False,
             "unloading_stress_at": lambda depth: Quantity.of(0, "kPa")},
            {"compute_unloading_stress": True, "use_stress_difference": True},
        ]
        for flags in invalid:
            with self.subTest(flags=flags), self.assertRaises(SettlementInputError):
                calculate_settlement(**arguments, **flags)

    def test_conflicting_groundwater_inputs_are_not_silently_resolved(self):
        self.project.groundwater_m = D(9)
        block = self.build()
        self.assertIn("Одновременно", block["reason"])
        self.assertEqual(block["settlement"]["layers"], [])

    def test_settlement_inputs_invalidate_pile_results_and_legacy_tables(self):
        fingerprint = pile_input_fingerprint(self.project, 3)
        snapshot = {"foundation_number": 3, "input_hash_kind": PILE_INPUT_HASH_KIND,
                    "calculation_method": CALCULATION_METHOD, "input_hash": fingerprint,
                    "settlement_table": {"method": METHOD, "stress_mode": MODE_LECTURE}}
        self.assertTrue(pile_snapshot_is_current(self.project, snapshot))
        for key, value in (("pile_hc_m", "1"), ("step", "0.3"), ("water_absent", False),
                           ("hc_mode", "linear_crossing")):
            project = copy.deepcopy(self.project)
            project.calculation_settings[key] = value
            self.assertFalse(pile_snapshot_is_current(project, snapshot))
        project = replace(self.project, unit_conversions=UnitConversions())
        self.assertFalse(pile_snapshot_is_current(project, snapshot))
        project = replace(self.project, profile=Profile.LECTURE_HC_02)
        self.assertFalse(pile_snapshot_is_current(project, snapshot))
        legacy = copy.deepcopy(snapshot)
        for method in ("pz-conditional-v1", "shared-conditional-full-layers-v2",
                       "lecture-conditional-no-excavation-full-layers-v3", "conditional-stress-modes-full-layers-v4"):
            legacy["settlement_table"]["method"] = method
            self.assertFalse(pile_snapshot_is_current(self.project, legacy))
        for old_mode in ("none", "pz"):
            legacy = copy.deepcopy(snapshot)
            legacy["settlement_table"]["stress_mode"] = old_mode
            self.assertFalse(pile_snapshot_is_current(self.project, legacy))
        snapshot.pop("settlement_table")
        self.assertFalse(pile_snapshot_is_current(self.project, snapshot))


if __name__ == "__main__":
    unittest.main()
