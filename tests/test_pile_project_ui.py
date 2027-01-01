"""Pile UI uses assignment loads and only the user's selected foundations."""

import tempfile
import unittest
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from oif.domain import FoundationInput, FoundationKind, GeologyLayer, Project
from oif.pile_project import PILE_CALCULATION_METHOD, PILE_INPUT_HASH_KIND, pile_input_fingerprint, pile_snapshot_is_current, pile_run_key
from oif.pz_settlement import MODE_LECTURE, MODE_MASS
from oif.project_io import input_fingerprint, load_project, save_project
from oif.shallow import ShallowFoundationCalculator, ShallowOptions
from oif.ui.main_window import MainWindow
from oif.units import Quantity, UnitConversions


def foundation(number, kind=FoundationKind.PAD):
    return FoundationInput(number, kind, Quantity.of(3, "m"), Quantity.of(3, "m"), Quantity.of(2, "m"))


class PileProjectUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.window = MainWindow(Path(self.directory.name) / "catalog.sqlite")
        self.addCleanup(self.window.close)
        self.window.project = Project(
            "Выбор свай", scheme_number=18, scheme_variant="even", selected_soils=[67, 29],
            foundations=[foundation(3), foundation(5, FoundationKind.STRIP), foundation(6, FoundationKind.STRIP)],
            layers=[GeologyLayer("sand", 67, Decimal(0), Decimal(10)),
                    GeologyLayer("loam", 29, Decimal(10), Decimal(16))],
            unit_conversions=UnitConversions(tf_to_kn=Decimal("9.8")),
            calculation_settings={"water_absent": True})
        self.window._load_project_into_forms()

    def select(self, *numbers):
        table = self.window.pile_foundations_table
        for row in range(table.rowCount()):
            state = Qt.CheckState.Checked if int(table.item(row, 1).text()) in numbers else Qt.CheckState.Unchecked
            table.item(row, 0).setCheckState(state)

    def test_failed_conditional_base_check_never_has_a_green_success_banner(self):
        self.select(3)
        failed = {"status": "fail", "R": {"value": "1", "unit": "kPa"},
                  "pressure": {"value": "2", "unit": "kPa"}}
        with patch("oif.conditional_resistance.build_conditional_resistance", return_value=failed):
            self.window._calculate_pile()
        self.assertEqual(self.window.pile_status.property("status"), "error")
        self.assertIn("Условие p≤R", self.window.pile_status.text())
        self.assertIn("не выполнено", self.window.pile_status.text())

    def assert_lecture_settlement_without_excavation(self, block):
        self.assertEqual(block["status"], "calculated")
        self.assertEqual(block["stress_mode"], MODE_LECTURE)
        pressure = Decimal(block["geometry"]["pressure_kpa"])
        expected = Decimal(0)
        for layer in block["settlement"]["layers"]:
            alpha_average = (Decimal(layer["alpha_top"]) + Decimal(layer["alpha_bottom"])) / 2
            thickness = Decimal(layer["bottom_m"]) - Decimal(layer["top_m"])
            modulus = Quantity.from_dict(layer["modulus"]).to(
                "kPa", self.window.project.unit_conversions).value
            delta = Decimal("0.8") * pressure * alpha_average * thickness / modulus
            self.assertAlmostEqual(Quantity.from_dict(layer["settlement"]).value, delta, places=25)
            for name in ("sigma_zy_top", "sigma_zy_bottom", "sigma_zy_average"):
                self.assertIsNone(layer[name])
            self.assertIsNone(layer["stress_difference"])
            expected += delta
        total = Quantity.from_dict(block["settlement"]["total"]).value
        self.assertGreater(total, 0)
        self.assertAlmostEqual(total, expected, places=25)
        self.assertEqual(block["settlement"]["total"], block["settlement"]["raw_total"])
        return total

    def test_assignment_table_is_read_only_and_uses_fixed_tf_factor(self):
        self.assertEqual(self.window.pile_settlement_stress_mode.currentData(), MODE_LECTURE)
        self.assertEqual(self.window.pile_settlement_stress_mode.count(), 2)
        self.assertFalse(self.window.pile_concrete_unit_weight_kn_m3.isEnabled())
        self.assertIn("σzp", self.window.pile_settlement_formula_note.text())
        self.assertNotIn("σzy", self.window.pile_settlement_formula_note.text())
        combo = self.window.pile_foundation
        self.assertEqual([combo.itemData(i) for i in range(combo.count())], [3, 5, 6])
        table = self.window.pile_assignment_loads
        self.assertEqual(table.rowCount(), 1)
        self.assertEqual([table.item(0, column).text() for column in range(6)],
                         ["1", "235", "63", "2.5", "2350", "630"])
        self.assertTrue(all(not table.item(row, column).flags() & Qt.ItemFlag.ItemIsEditable
                            for row in range(1) for column in range(6)))
        self.assertFalse(hasattr(self.window, "pile_design_fields"))
        self.assertFalse(hasattr(self.window, "pile_cap_unit_weight_kn_m3"))
        self.assertFalse(hasattr(self.window, "pile_max_length_m"))
        self.assertFalse(hasattr(self.window, "pile_target_soil"))
        combo.setCurrentIndex(combo.findData(5))
        self.assertEqual([table.item(0, column).text() for column in range(6)],
                         ["1", "10", "2", "—", "100", "20"])

    def test_selection_and_viewed_foundation_survive_project_round_trip(self):
        self.select(3, 5)
        self.window.pile_foundation.setCurrentIndex(self.window.pile_foundation.findData(5))
        self.window._forms_to_project()
        self.assertEqual(self.window.project.calculation_settings["pile_selected_foundations"], [3, 5])
        path = Path(self.directory.name) / "selected.oifproj"
        save_project(self.window.project, path)
        self.window.project = load_project(path)
        self.window._load_project_into_forms()
        self.assertEqual(self.window.pile_foundation.currentData(), 5)
        self.assertEqual(self.window._pile_selected_numbers, {3, 5})

    def test_assignment_display_converts_kn_records_before_labelling_them_tf(self):
        self.window._forms_to_project()
        self.window._capture_catalog_snapshot()
        data = self.window.project.catalog_snapshot["loads"]["18:even:3:1"]["data"]
        data.update({"N": Quantity.of(2350, "kN").as_dict(),
                     "M": Quantity.of(630, "kN*m").as_dict(),
                     "T": Quantity.of(25, "kN").as_dict()})
        self.window._show_pile_assignment_loads()
        self.assertEqual([self.window.pile_assignment_loads.item(0, column).text() for column in range(6)],
                         ["1", "235", "63", "2.5", "2350", "630"])

    def test_legacy_manual_loads_and_weight_settings_are_not_active(self):
        project = self.window.project
        project.calculation_settings.update({
            "pile_design_loads": {"1": {"N": "999999"}},
            "pile_design_loads_by_foundation": {"3": {"1": {"N": "888888"}}},
            "pile_cap_unit_weight_kn_m3": "invalid old weight",
            "pile_max_length_m": "invalid old limit",
            "pile_target_soil_number": "invalid old target",
            "pile_gamma_n": "invalid old factor"})
        self.window._load_project_into_forms()
        self.assertEqual(self.window.pile_assignment_loads.item(0, 4).text(), "2350")
        self.window._forms_to_project()
        for key in ("pile_design_loads", "pile_design_loads_by_foundation",
                    "pile_cap_unit_weight_kn_m3", "pile_gamma_n", "pile_max_length_m", "pile_target_soil_number"):
            self.assertNotIn(key, project.calculation_settings)

    def test_report_selection_follows_checkboxes_without_recalculation(self):
        self.assertEqual(self.window.report_run_combo.findData("all_piles"), -1)
        self.select(3, 5)
        self.assertGreaterEqual(self.window.report_run_combo.findData("all_piles"), 0)
        self.select()
        self.assertEqual(self.window.report_run_combo.findData("all_piles"), -1)

    def test_hash_depends_on_this_assignment_not_manual_or_other_foundation_inputs(self):
        self.window._forms_to_project()
        self.window._capture_catalog_snapshot()
        project = self.window.project
        original = pile_input_fingerprint(project, 3)
        project.calculation_settings.update({"pile_current_foundation": 5,
            "pile_selected_foundations": [5], "pile_design_loads": {"1": {"N": "9999"}},
            "pile_cap_unit_weight_kn_m3": "9999"})
        project.catalog_snapshot["loads"]["18:even:5:1"]["data"]["N"]["value"] = "300"
        self.assertEqual(original, pile_input_fingerprint(project, 3))
        project.catalog_snapshot["loads"]["18:even:3:2"]["data"]["N"]["value"] = "99999"
        self.assertEqual(original, pile_input_fingerprint(project, 3))
        project.unit_conversions = UnitConversions(tf_to_kn=Decimal("9.81"))
        self.assertEqual(original, pile_input_fingerprint(project, 3))
        project.catalog_snapshot["loads"]["18:even:3:1"]["data"]["N"]["value"] = "236"
        self.assertNotEqual(original, pile_input_fingerprint(project, 3))

    def test_batch_keeps_success_and_reports_missing_assignment_data_for_other_foundation(self):
        self.window._forms_to_project()
        self.window._capture_catalog_snapshot()
        self.window.project.catalog_snapshot["loads"]["18:even:5:1"]["data"]["N"] = None
        self.select(3, 5)
        self.window._calculate_pile()
        project = self.window.project
        self.assertIn("pile:3", project.calculation_runs)
        self.assertNotIn("pile:5", project.calculation_runs)
        self.assertIn("Фундамент №5", self.window.pile_status.text())
        self.assertIn("отсутствует N", self.window.pile_status.text())
        snapshot = project.calculation_runs["pile:3"]["snapshot"]
        self.assertEqual(snapshot["loads"][0]["N_kn"], "2350")
        self.assertEqual(snapshot["loads"][0]["M_knm"], "630")
        self.assertEqual(snapshot["calculation_method"], PILE_CALCULATION_METHOD)
        self.assertTrue(pile_snapshot_is_current(project, snapshot))
        with self.assertRaisesRegex(ValueError, "№5"):
            self.window._pile_report_snapshots()

    def test_batch_labels_strip_vertical_calculation_as_partial_and_exports_it(self):
        self.select(3, 5)
        self.window._calculate_pile()
        project = self.window.project
        self.assertEqual(self.window.pile_status.property("status"), "info")
        self.assertIn("Частично рассчитаны фундаменты: 5", self.window.pile_status.text())
        self.assertEqual([s["foundation_number"] for s in self.window._pile_report_snapshots()], [3, 5])
        fifth = project.calculation_runs["pile:5"]["snapshot"]
        self.assertEqual(fifth["loads"][0]["N_kn"], "100")
        self.assertEqual(fifth["loads"][0]["M_knm"], "20")
        self.assertIsNone(fifth["loads"][0]["T_kn"])
        self.assertTrue(pile_snapshot_is_current(project, fifth))
        self.assertEqual(fifth["calculation_status"], "partial")
        self.assertEqual(len(fifth["layout"]), 1)
        self.window.pile_foundation.setCurrentIndex(self.window.pile_foundation.findData(5))
        text = self.window.pile_result.toPlainText()
        self.assertIn("Частичный расчёт", text)
        self.assertIn("Окончательный вывод", text)
        self.assertIn("вертикальная часть", text)
        self.window._refresh_summary()
        self.assertIn("частичный расчёт", self.window.summary_view.toPlainText())
        path = Path(self.directory.name) / "partial.oifproj"
        save_project(project, path)
        self.window.project = load_project(path)
        self.window._load_project_into_forms()
        self.assertIn("Частичный расчёт", self.window.pile_result.toPlainText())
        self.assertEqual(self.window.project.calculation_runs["pile:5"]["snapshot"]["calculation_status"], "partial")

    def test_batch_report_uses_only_marked_current_results_and_rejects_old_method(self):
        self.select(3)
        self.window._calculate_pile()
        project = self.window.project
        project.calculation_runs["pile:999"] = {"kind": "pile", "snapshot": {"foundation_number": 999}}
        self.assertEqual([s["foundation_number"] for s in self.window._pile_report_snapshots()], [3])
        current = project.calculation_runs["pile:3"]["snapshot"]
        old = deepcopy(current)
        old["input_hash_kind"] = "pile-v1"
        self.assertFalse(pile_snapshot_is_current(project, old))
        old["input_hash"] = input_fingerprint(project)
        old.pop("input_hash_kind")
        self.assertFalse(pile_snapshot_is_current(project, old))
        old["input_hash_kind"] = PILE_INPUT_HASH_KIND
        old["input_hash"] = pile_input_fingerprint(project, 3)
        old["calculation_method"] = "old-method"
        self.assertFalse(pile_snapshot_is_current(project, old))
        project.calculation_runs["pile:3"]["snapshot"] = old
        self.window._show_pile_result(3)
        self.assertIn("пересчёт по ПЗ", self.window.pile_result.toPlainText())
        with self.assertRaisesRegex(ValueError, "пересчёт"):
            self.window._pile_report_snapshots()

    def test_visible_result_marks_new_global_setting_and_geometry_as_stale(self):
        self.select(3)
        self.window._calculate_pile()
        self.window._show_pile_result(3)
        self.assertIn("результат актуален", self.window.pile_result.toPlainText())
        self.assertIn("Pдоп", self.window.pile_result.toPlainText())
        self.window.pile_gamma_c.setText("1.1")
        self.window._show_pile_result(3)
        self.assertIn("Требуется пересчёт", self.window.pile_result.toPlainText())
        self.window.pile_gamma_c.setText("1.2")
        self.window.foundations_table.item(0, 3).setText("3.2")
        self.window._open_screen("Свайные фундаменты")
        self.assertIn("Требуется пересчёт", self.window.pile_result.toPlainText())

    def test_pashkov_design_can_lengthen_past_twelve_without_changing_section(self):
        project = self.window.project
        project.selected_soils = [29, 40, 81]
        project.layers = [GeologyLayer("a", 29, Decimal(0), Decimal("4.8")),
                          GeologyLayer("b", 40, Decimal("4.8"), Decimal("11.6")),
                          GeologyLayer("c", 81, Decimal("11.6"), Decimal("21.6"))]
        project.foundations[0] = FoundationInput(3, FoundationKind.PAD, Quantity.of("3.3", "m"),
                                                Quantity.of("3.4", "m"), Quantity.of(2, "m"))
        # A saved legacy limit must not remain active in the new UI or calculation.
        project.calculation_settings["pile_max_length_m"] = "12"
        self.window._load_project_into_forms()
        self.select(3)
        self.window._calculate_pile()
        snapshot = project.calculation_runs["pile:3"]["snapshot"]
        self.assertEqual(snapshot["pile"]["length_m"], "14")
        self.assertAlmostEqual(Decimal(snapshot["pile"]["Fd_kn"]), Decimal("811.34016"), places=6)
        self.assertEqual(snapshot["pile"]["side_m"], "0.3")
        self.assertEqual(len(snapshot["loads"]), 1)
        self.assertEqual(snapshot["calculation_status"], "complete")
        self.assertNotIn("pile_max_length_m", project.calculation_settings)

    def test_saved_settlement_table_has_thirteen_columns_and_survives_tab_switch_and_load(self):
        project = self.window.project
        project.selected_soils = [29]
        project.foundations = [foundation(3), foundation(5)]
        project.layers = [GeologyLayer("soil", 29, Decimal(0), Decimal(20))]
        project.calculation_settings = {"water_absent": True}
        self.window._load_project_into_forms()
        for number, moment in ((3, 63), (5, 2)):
            options = ShallowOptions(combination=1, rigid_scheme=False, length_height_ratio=None,
                sand_moisture=None, loose_sand=False, strength_from_tests=True,
                moment_at_base=Quantity.of(moment, "tf*m"), moment_basis="Момент задания",
                foundation_unit_weight=Quantity.of(20, "kN/m3"), gamma_below_base=Quantity.of(20, "kN/m3"),
                groundwater_absent=True, submerged_gamma_by_soil={})
            snapshot = ShallowFoundationCalculator(self.window.catalog).calculate(project, number, options).as_snapshot()
            snapshot["input_hash"] = input_fingerprint(project)
            project.calculation_runs[snapshot["load_key"]] = {"snapshot": snapshot, "settings": dict(project.calculation_settings)}
            project.calculation_snapshot = snapshot
        self.window._refresh_report_runs()
        combo = self.window.settlement_run_combo
        self.assertEqual(combo.count(), 2)
        combo.setCurrentIndex(combo.findData("18:even:3:1"))
        table = self.window.settlement_table
        self.assertEqual(table.columnCount(), 13)
        self.assertEqual(table.item(0, 1).text(), "0,000")
        self.assertEqual(table.item(0, 6).text(), "—")
        self.assertEqual(table.item(0, 8).text(), "—")
        self.assertEqual(table.item(0, 9).text(), "—")
        self.assertEqual(table.item(0, 12).text(), "10,00")
        self.assertFalse(table.item(1, 5).flags() & Qt.ItemFlag.ItemIsEditable)
        rendered = [[table.item(r, c).text() for c in range(13)] for r in range(table.rowCount())]
        self.window._open_screen("Свайные фундаменты")
        self.window._open_settlement_table("18:even:3:1")
        self.assertEqual(self.window.pages.currentIndex(), self.window._screens["Таблицы осадок"])
        self.assertEqual(rendered, [[table.item(r, c).text() for c in range(13)] for r in range(table.rowCount())])
        path = Path(self.directory.name) / "settlement.oifproj"
        save_project(project, path)
        self.window.project = load_project(path)
        self.window._load_project_into_forms()
        combo.setCurrentIndex(combo.findData("18:even:3:1"))
        self.assertEqual(rendered, [[table.item(r, c).text() for c in range(13)] for r in range(table.rowCount())])
        snapshot = self.window.project.calculation_runs["18:even:3:1"]["snapshot"]
        snapshot["settlement"]["layers"][0].pop("z_top_m")
        self.window._show_settlement_table()
        self.assertEqual(table.rowCount(), 0)
        self.assertIn("расчёт повторно", self.window.settlement_status.text())

    def test_pile_hc_is_optional_positive_and_survives_round_trip(self):
        self.assertEqual(self.window.pile_hc_m.text(), "")
        self.assertEqual(self.window._read_calculation_settings()["pile_hc_m"], "")
        for value in ("0", "-1", "NaN", "Infinity", "не число"):
            self.window.pile_hc_m.setText(value)
            with self.assertRaisesRegex(ValueError, "Hc"):
                self.window._read_calculation_settings()
        self.window.pile_hc_m.setText("2,5")
        self.window._forms_to_project()
        self.assertEqual(self.window.project.calculation_settings["pile_hc_m"], "2.5")
        path = Path(self.directory.name) / "hc.oifproj"
        save_project(self.window.project, path)
        self.window.project = load_project(path)
        self.window._load_project_into_forms()
        self.assertEqual(self.window.pile_hc_m.text(), "2.5")

    def test_pile_table_without_manual_hc_uses_auto_boundary_and_positive_lecture_sum(self):
        self.select(3)
        self.window._calculate_pile()
        snapshot = self.window.project.calculation_runs["pile:3"]["snapshot"]
        block = snapshot["settlement_table"]
        total = self.assert_lecture_settlement_without_excavation(block)
        self.window._open_settlement_table("pile:3")
        self.assertIn("условный фундамент", self.window.settlement_run_combo.currentText())
        self.assertGreater(self.window.settlement_table.rowCount(), 1)
        self.assertEqual(self.window.settlement_table.item(0, 1).text(), "0,000")
        self.assertIn("Условный фундамент", self.window.settlement_geometry.text())
        self.assertEqual(block["hc_origin"], "automatic")
        self.assertIsNotNone(block["hc"])
        self.assertIn("Автоматический поиск Hc", self.window.settlement_status.text())
        self.assertEqual(self.window.settlement_table.columnCount(), 10)
        self.assertEqual(self.window.settlement_table.horizontalHeaderItem(8).text(), "0,5·σzg,i, кПа")
        self.assertEqual(self.window.settlement_table.horizontalHeaderItem(9).text(), "Eᵢ, МПа")
        self.assertAlmostEqual(float(self.window.settlement_table.item(0, 8).text().replace(",", ".")),
                               float(self.window.settlement_table.item(0, 7).text().replace(",", ".")) / 2, places=2)
        self.assertIn(f"Осадка s = {total:.6f} м".replace(".", ","), self.window.settlement_total.text())
        self.assertEqual(self.window.pile_status.property("status"), "success")
        table = self.window.settlement_table
        self.assertTrue(all("σzy" not in table.horizontalHeaderItem(column).text()
                            for column in range(table.columnCount())))
        self.window.pile_hc_m.setText("1")
        self.window._show_settlement_table()
        self.assertIn("требуется пересчёт", self.window.settlement_status.text())

    def test_loading_legacy_mode_preserves_inputs_and_rejects_old_table_until_recalculation(self):
        self.select(3)
        self.window._calculate_pile()
        project = self.window.project
        project.calculation_settings["pile_settlement_stress_mode"] = "pz"
        block = project.calculation_runs["pile:3"]["snapshot"]["settlement_table"]
        block["method"] = "conditional-stress-modes-full-layers-v4"
        block["stress_mode"] = "pz"
        previous_settings = deepcopy(project.calculation_settings)
        self.window._load_project_into_forms()
        self.assertEqual(project.calculation_settings, previous_settings)
        self.window._open_settlement_table("pile:3")
        self.assertEqual(self.window.settlement_table.rowCount(), 0)
        self.assertIn("Выполните расчёт повторно", self.window.settlement_status.text())
        self.assertFalse(self.window._stress_diagram_svg)
        self.window._calculate_pile()
        self.assertEqual(project.calculation_settings["pile_settlement_stress_mode"], MODE_LECTURE)
        self.assert_lecture_settlement_without_excavation(
            project.calculation_runs["pile:3"]["snapshot"]["settlement_table"])

    def test_missing_old_pile_table_does_not_replace_it_with_shallow_values(self):
        self.select(3)
        self.window._calculate_pile()
        snapshot = self.window.project.calculation_runs["pile:3"]["snapshot"]
        snapshot.pop("settlement_table", None)
        self.window._open_settlement_table("pile:3")
        self.assertEqual(self.window.settlement_table.rowCount(), 0)
        self.assertIn("не содержит таблицы осадки", self.window.settlement_status.text())
        self.assertEqual(self.window.settlement_total.text(), "")

    def test_manual_hc_is_expanded_to_whole_layer_with_positive_lecture_sum(self):
        self.select(3)
        self.window.pile_hc_m.setText("0,1")
        self.window._calculate_pile()
        snapshot = self.window.project.calculation_runs["pile:3"]["snapshot"]
        block = snapshot["settlement_table"]
        total = self.assert_lecture_settlement_without_excavation(block)
        self.assertEqual(block["hc_details"]["requested_depth"]["value"], "0.1")
        depth = Decimal(block["hc"]["value"])
        self.assertGreater(depth, Decimal("0.1"))
        self.window._open_settlement_table("pile:3")
        self.assertEqual(self.window.settlement_table.item(self.window.settlement_table.rowCount() - 1, 1).text(),
                         f"{depth:.3f}".replace(".", ","))
        self.assertIn("нижняя граница целого слоя", self.window.settlement_status.text())
        self.assertIn(f"Осадка s = {total:.6f} м".replace(".", ","), self.window.settlement_total.text())
        self.assertNotIn("итоговая осадка не принята", self.window.settlement_total.text())

    def test_manual_hc_displays_accepted_load_stress_sum_without_geostatic_subtraction(self):
        self.select(3)
        self.window.pile_hc_m.setText("1")
        self.window._calculate_pile()
        snapshot = self.window.project.calculation_runs["pile:3"]["snapshot"]
        block = snapshot["settlement_table"]
        total = self.assert_lecture_settlement_without_excavation(block)
        self.window._open_settlement_table("pile:3")
        self.assertIn("лекции № 5", self.window.settlement_status.text())
        self.assertNotIn("σzy", self.window.settlement_status.text())
        self.assertIn(f"Осадка s = {total:.6f} м".replace(".", ","), self.window.settlement_total.text())
        self.assertNotIn("Алгебраическая сумма по таблице: -", self.window.settlement_total.text())
        self.assertNotIn("итоговая осадка не принята", self.window.settlement_total.text())
        self.assertNotIn("Hc не принята", self.window.settlement_total.text())
        self.assertEqual(self.window.pile_status.property("status"), "success")

    def test_mass_variant_keeps_lecture_result_and_both_tables_after_reload(self):
        self.select(3)
        self.window._calculate_pile()
        lecture = deepcopy(self.window.project.calculation_runs["pile:3"])
        combo = self.window.pile_settlement_stress_mode
        combo.setCurrentIndex(combo.findData(MODE_MASS))
        self.assertTrue(self.window.pile_concrete_unit_weight_kn_m3.isEnabled())
        self.window._calculate_pile()
        project = self.window.project
        mass_key = pile_run_key(3, MODE_MASS)
        self.assertEqual(project.calculation_runs["pile:3"], lecture)
        mass = project.calculation_runs[mass_key]["snapshot"]
        block = mass["settlement_table"]
        self.assertEqual(block["stress_mode"], MODE_MASS)
        self.assertTrue(pile_snapshot_is_current(project, mass))
        self.assertEqual([s["foundation_number"] for s in self.window._pile_report_snapshots()], [3])
        self.assertEqual(self.window._pile_report_snapshots()[0]["settlement_table"]["stress_mode"], MODE_MASS)
        self.window._open_settlement_table(mass_key)
        self.assertEqual(self.window.settlement_table.columnCount(), 13)
        self.assertIn("σzy", self.window._stress_diagram_svg)
        base = Decimal(block["geometry"]["sigma_zg_base_kpa"])
        for layer in block["settlement"]["layers"]:
            self.assertAlmostEqual(Decimal(layer["sigma_zy_bottom"]["value"]),
                                   Decimal(layer["alpha_bottom"]) * base, places=25)
        self.window._open_settlement_table("pile:3")
        self.assertEqual(self.window.settlement_table.columnCount(), 10)
        self.assertNotIn("σzy", self.window._stress_diagram_svg)
        self.assertNotIn("требуется пересчёт", self.window.settlement_status.text())
        path = Path(self.directory.name) / "both-variants.oifproj"
        save_project(project, path)
        self.window.project = load_project(path)
        self.window._load_project_into_forms()
        self.assertEqual(combo.currentData(), MODE_MASS)
        self.assertEqual(self.window.project.calculation_runs["pile:3"], lecture)
        self.window._open_settlement_table(mass_key)
        self.assertEqual(self.window.settlement_table.columnCount(), 13)
        self.assertTrue(self.window._stress_diagram_svg)

    def test_concrete_weight_changes_only_mass_variant_currency_and_validates_input(self):
        self.select(3)
        self.window._calculate_pile()
        combo = self.window.pile_settlement_stress_mode
        combo.setCurrentIndex(combo.findData(MODE_MASS))
        self.window._calculate_pile()
        self.window.pile_concrete_unit_weight_kn_m3.setText("26")
        self.window._open_settlement_table(pile_run_key(3, MODE_MASS))
        self.assertIn("требуется пересчёт", self.window.settlement_status.text())
        self.assertIsNone(self.window._stress_diagram_svg)
        self.window._open_settlement_table("pile:3")
        self.assertNotIn("требуется пересчёт", self.window.settlement_status.text())
        self.assertTrue(self.window._stress_diagram_svg)
        for value in ("", "0", "-1", "NaN", "Infinity", "ошибка"):
            self.window.pile_concrete_unit_weight_kn_m3.setText(value)
            with self.assertRaisesRegex(ValueError, "железобетона"):
                self.window._read_calculation_settings()
            self.window._open_settlement_table("pile:3")
            self.assertTrue(self.window._stress_diagram_svg)


if __name__ == "__main__":
    unittest.main()
