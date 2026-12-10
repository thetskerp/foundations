"""Pile reports render saved engineering results and expose incomplete checks."""

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from docx import Document
from openpyxl import load_workbook

from oif.domain import FoundationInput, FoundationKind, Project
from oif.project_io import input_fingerprint
from oif.reports.common import ReportError
from oif.reports.pile_excel import export_pile_excel
from oif.reports.pile_word import export_pile_word
from oif.units import Quantity


class PileReportTests(unittest.TestCase):
    def setUp(self):
        self.project = Project(
            "Контроль свайного фундамента",
            foundations=[FoundationInput(3, FoundationKind.PAD, Quantity.of("3.3", "m"),
                                         Quantity.of("3.4", "m"), Quantity.of("2", "m"))],
        )
        self.snapshot = {
            "kind": "pile", "foundation_number": 3,
            "cap": {"width_m": "3.3", "length_m": "3.4", "thickness_m": "0.5",
                    "depth_m": "2", "unit_weight_kn_m3": "25", "weight_factor_i": "1",
                    "weight_kn": "140.25"},
            "pile": {"side_m": "0.3", "length_m": "6", "tip_depth_m": "8", "gamma_c": "1.2",
                     "tip_soil_number": 29, "Fd_kn": "700", "allowable_kn": "500",
                     "gamma_cg": "1.4", "gamma_n": "1", "R_kpa": "7000", "segments": [
                         {"soil_number": 29, "top_m": "2", "bottom_m": "4",
                          "middle_m": "3", "fi_kpa": "35", "fi_hi_kn_m": "70"},
                     ]},
            "layout": [{"id": 1, "x_m": "-0.6", "y_m": "0"},
                       {"id": 2, "x_m": "0.6", "y_m": "0"}],
            "loads": [{"combination": 1, "N_I_kn": "700", "M_I_knm": "50",
                       "T_I_kn": "10", "N_II_kn": "600", "M_II_knm": "45",
                       "T_II_kn": "8", "N_total_I_kn": "840.25",
                       "M_base_I_knm": "55", "pile_forces": [
                           {"id": 1, "N_kn": "350", "ok": True},
                           {"id": 2, "N_kn": "490.25", "ok": True},
                       ], "max_N_kn": "490.25", "min_N_kn": "350", "axial_ok": True}],
            "iterations": [{"length_m": "6", "tip_soil_number": 29,
                            "Fd_kn": "700", "allowable_kn": "500",
                            "status": "selected", "reason": "прошла проверку"}],
            "checks": {"settlement": {"status": "not_checked"},
                       "horizontal": {"status": "not_required"}},
            "warnings": ["Осадка ещё не рассчитана"],
            "source": "Лекция 8; СП 24.13330.2021",
            "input_hash": input_fingerprint(self.project),
        }

    def test_exports_values_and_unchecked_status(self):
        with tempfile.TemporaryDirectory() as directory:
            word_path = Path(directory) / "pile.docx"
            excel_path = Path(directory) / "pile.xlsx"
            export_pile_word(self.project, self.snapshot, word_path)
            export_pile_excel(self.project, self.snapshot, excel_path)
            document = Document(word_path)
            text = "\n".join(p.text for p in document.paragraphs)
            text += "\n" + "\n".join(cell.text for table in document.tables for row in table.rows for cell in row.cells)
            self.assertIn("A = b·l = 3,3·3,4 = 11,22 м²", text)
            self.assertIn("700/(1,4·1) = 500 кН", text)
            self.assertIn("γc = 1,2", text)
            self.assertIn("G = V·γ·γᵢ = 5,61·25·1 = 140,25 кН", text)
            self.assertIn("490,25", text)
            self.assertIn("НЕ ПРОВЕРЕНО", text)
            self.assertIn("НЕ ТРЕБУЕТСЯ", text)
            self.assertIn("ПРИНЯТО", text)
            self.assertIn("Расчёт по II группе предельных состояний не выполняется", text)
            self.assertNotIn("Осадка ещё не рассчитана", text)
            self.assertNotIn("Nᵢᵢ, кН", text)
            workbook = load_workbook(excel_path, read_only=True, data_only=True)
            try:
                self.assertEqual(workbook.sheetnames, ["01 Сводка", "02 Нагрузки", "03 Подбор", "04 Примечания"])
                summary = workbook["01 Сводка"]
                values = [summary.cell(row, 2).value for row in range(1, summary.max_row + 1)]
                self.assertIn(11.22, values)
                self.assertIn(500, values)
                self.assertIn(1.2, values)
                self.assertIn("НЕ ПРОВЕРЕНО", values)
                self.assertIn("НЕ ТРЕБУЕТСЯ", values)
                loads = workbook["02 Нагрузки"]
                self.assertTrue(any(loads.cell(row, 4).value == 490.25 for row in range(1, loads.max_row + 1)))
                self.assertFalse(any(loads.cell(row, 2).value == "Nᵢᵢ" for row in range(1, loads.max_row + 1)))
            finally:
                workbook.close()

    def test_ignores_saved_second_group_results_and_keeps_cap_results(self):
        self.snapshot["checks"]["settlement"] = {
            "status": "pass", "inputs": {"external_load_ii_kn": "660"},
            "result": {"equivalent_area_m2": "12", "external_pressure_ii_kpa": "55",
                       "settlement_m": "0.018", "elementary_layers": [
                           {"soil_number": 29, "settlement_m": "0.018"}]},
        }
        self.snapshot["checks"]["cap_strength"] = {
            "status": "fail", "inputs": {"bending_x": {"moment_kn_m": 200}},
            "result": {"status": "fail", "checks": {"bending_x": {
                "status": "fail", "demand_kn_m": 200, "capacity_kn_m": 180,
                "utilization": 1.111}}},
        }
        with tempfile.TemporaryDirectory() as directory:
            word_path = Path(directory) / "pile.docx"
            excel_path = Path(directory) / "pile.xlsx"
            export_pile_word(self.project, self.snapshot, word_path)
            export_pile_excel(self.project, self.snapshot, excel_path)
            document = Document(word_path)
            text = "\n".join(p.text for p in document.paragraphs)
            text += "\n" + "\n".join(cell.text for table in document.tables for row in table.rows for cell in row.cells)
            self.assertNotIn("0,018", text)
            self.assertNotIn("Расчёт осадки свайного куста", text)
            self.assertIn("capacity_kn_m", text)
            self.assertIn("НЕ ВЫПОЛНЕНО", text)
            workbook = load_workbook(excel_path, read_only=True, data_only=True)
            try:
                self.assertNotIn("05 Осадка", workbook.sheetnames)
                self.assertIn("05 Ростверк", workbook.sheetnames)
                self.assertFalse(any(cell.value == 0.018 for sheet in workbook for row in sheet for cell in row))
            finally:
                workbook.close()

    def test_backfill_and_pile_self_weight_are_visible_in_load_substitutions(self):
        self.snapshot["cap"]["backfill_weight_kn"] = "23"
        self.snapshot["cap"]["backfill_weight_factor_i"] = "1.15"
        self.snapshot["cap"]["backfill_assumption"] = "Грунт над всей площадью ростверка"
        self.snapshot["pile"]["self_weight_design_kn"] = "14.85"
        self.snapshot["pile"]["self_weight_factor_i"] = "1.1"
        load = self.snapshot["loads"][0]
        load.update({"M_I_knm": "0", "T_I_kn": "0", "M_base_I_knm": "0",
                     "N_cap_base_I_kn": "863.25", "N_total_I_kn": "892.95",
                     "pile_forces": [{"id": 1, "N_kn": "446.475", "ok": True},
                                     {"id": 2, "N_kn": "446.475", "ok": True}],
                     "max_N_kn": "446.475", "min_N_kn": "446.475"})
        self.snapshot["checks"]["settlement"] = {
            "status": "not_checked",
            "result": {"governing_combination": 1,
                       "equivalent_area_m2": "12",
                       "external_pressure_ii_kpa": "65.6041666667",
                       "settlement_m": "0.018"},
        }
        with tempfile.TemporaryDirectory() as directory:
            word_path = Path(directory) / "pile.docx"
            excel_path = Path(directory) / "pile.xlsx"
            export_pile_word(self.project, self.snapshot, word_path)
            export_pile_excel(self.project, self.snapshot, excel_path)
            document = Document(word_path)
            text = "\n".join(p.text for p in document.paragraphs)
            text += "\n" + "\n".join(cell.text for table in document.tables for row in table.rows for cell in row.cells)
            self.assertIn("1,15·20 = 23 кН", text)
            self.assertIn("700 + 140,25 + 23 = 863,25 кН", text)
            self.assertIn("863,25 + 2·14,85 = 892,95 кН", text)
            self.assertIn("892,95/2 + 0·-0,6/0,72 = 446,475", text)
            self.assertNotIn("pII = Nвнеш,II/Aусл", text)
            self.assertNotIn("600 + 140,25 + 20 + 2·13,5 = 787,25 кН", text)
            workbook = load_workbook(excel_path, read_only=True, data_only=True)
            try:
                summary = workbook["01 Сводка"]
                values = [summary.cell(row, 2).value for row in range(1, summary.max_row + 1)]
                self.assertIn(1.15, values)
                self.assertIn(20, values)
                self.assertIn(23, values)
                self.assertIn(14.85, values)
                load_sheet = workbook["02 Нагрузки"]
                values = [load_sheet.cell(row, 3).value for row in range(1, load_sheet.max_row + 1)]
                self.assertIn(863.25, values)
                self.assertIn(892.95, values)
            finally:
                workbook.close()

    def test_rejects_stale_or_wrong_kind(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.docx"
            self.project.foundations = [FoundationInput(3, FoundationKind.PAD, Quantity.of(4, "m"),
                                                        Quantity.of("3.4", "m"), Quantity.of(2, "m"))]
            with self.assertRaises(ReportError):
                export_pile_word(self.project, self.snapshot, path)
            with self.assertRaises(ReportError):
                export_pile_excel(self.project, self.snapshot, path.with_suffix(".xlsx"))
            self.snapshot["input_hash"] = input_fingerprint(self.project)
            self.snapshot["kind"] = "shallow"
            with self.assertRaises(ReportError):
                export_pile_word(self.project, self.snapshot, path)


if __name__ == "__main__":
    unittest.main()
