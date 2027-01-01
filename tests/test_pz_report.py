"""The explanatory note preserves selection, saved boundaries and scope."""

from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.shared import Pt
from PySide6.QtGui import QGuiApplication

from oif.application import preliminary_for_foundation
from oif.pile_project import pile_run_key
from oif.project_io import input_fingerprint
from oif.pz_settlement import MODE_MASS
from oif.reports.common import ReportError
from oif.reports.pz_word import export_pz_word
from oif.settlement_table import (format_settlement_cell, settlement_table_columns,
                                  settlement_table_display_rows, settlement_table_headers)
from oif.shallow import ShallowFoundationCalculator, ShallowOptions
from oif.units import Quantity
from tests import test_pile_reports


def all_text(document):
    return "\n".join(document.element.xpath(".//w:t/text() | .//m:t/text()"))


class PzReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication(["test", "-platform", "offscreen"])

    def setUp(self):
        self.fixture = test_pile_reports.PileReportTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.project, self.catalog = self.fixture.project, self.fixture.catalog
        self.project.layers = [replace(layer, soil_number=29 if layer.soil_number == 67 else 67)
                               for layer in self.project.layers]
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.target = Path(self.folder.name) / "pz.docx"
        self.shallow = self.calculate_shallow()
        self.pile = self.fixture.calculate(3)

    def calculate_shallow(self):
        options = ShallowOptions(
            combination=1, rigid_scheme=False, length_height_ratio=None,
            sand_moisture=None, loose_sand=False, strength_from_tests=True,
            moment_at_base=Quantity.of(100, "kN*m"), moment_basis="Нагрузка на подошве",
            foundation_unit_weight=Quantity.of(20, "kN/m3"),
            gamma_below_base=None, groundwater_absent=True,
            submerged_gamma_by_soil={}, hc_step_fraction=Decimal(".2"))
        snapshot = ShallowFoundationCalculator(self.catalog).calculate(self.project, 3, options).as_snapshot()
        snapshot["input_hash"] = input_fingerprint(self.project)
        preliminary = preliminary_for_foundation(self.project, self.catalog, 3,
                                                 mean_unit_weight=options.foundation_unit_weight)
        snapshot["preliminary"] = {
            "r0": preliminary.r0.as_dict() if preliminary.r0 else None,
            "area": preliminary.area.as_dict() if preliminary.area else None,
            "r0_table": preliminary.r0_table, "r0_parameters": preliminary.r0_parameters,
            "r0_explanation": preliminary.r0_explanation, "reason": preliminary.message}
        return snapshot

    def export(self, **kwargs):
        return export_pz_word(self.project, self.target, shallow_snapshots=[self.shallow],
                              pile_snapshots=[self.pile], **kwargs)

    def test_pz_chapter_order_native_equations_and_same_boundary_tables(self):
        before = deepcopy((self.project, self.shallow, self.pile))
        self.export()
        document = Document(self.target)
        headings = [p.text for p in document.paragraphs if p.style.name == "Heading 1"]
        self.assertEqual(headings[:5], ["1 Исходные данные", "2 Определение расчётных характеристик грунтов",
                                       "3 Фундаменты мелкого заложения", "4 Свайные фундаменты", "5 Заключение"])
        self.assertEqual(document.styles["Normal"].font.name, "Times New Roman")
        self.assertEqual(document.styles["Normal"].font.size, Pt(14))
        self.assertEqual(document.styles["Normal"].paragraph_format.line_spacing, 1.5)
        self.assertGreater(len(document.element.xpath(".//m:oMath")), 6)
        self.assertEqual(len(document.inline_shapes), 2)
        self.assertTrue(any(section.orientation == WD_ORIENT.LANDSCAPE for section in document.sections))
        for snapshot in (self.shallow, self.pile["settlement_table"]):
            headers = settlement_table_headers(snapshot)
            expected = settlement_table_display_rows(snapshot)
            columns = settlement_table_columns(snapshot)
            tables = [table for table in document.tables if tuple(cell.text for cell in table.rows[0].cells) == headers]
            self.assertEqual(len(tables), 1)
            self.assertEqual([tuple(cell.text for cell in row.cells) for row in tables[0].rows[1:]], [
                tuple(format_settlement_cell(value, column) for value, column in zip(row, columns)) for row in expected])
        text = all_text(document)
        for expected in ("Предварительная площадь по R0", "R0 =", "Расчётное сопротивление грунта под условной подошвой",
                         "Fд =", "последний слой показан полностью", "0,5σzg", "Su не подтверждена"):
            self.assertIn(expected, text)
        self.assertNotIn("Su = 0,1", text)
        self.assertEqual((self.project, self.shallow, self.pile), before)

    def test_explicit_selection_filters_unselected_foundations_and_rejects_stale_results(self):
        second = self.fixture.add_strip()
        self.shallow = self.calculate_shallow()
        self.pile = self.fixture.calculate(3)
        export_pz_word(self.project, self.target, shallow_snapshots=[self.shallow],
                       pile_snapshots=[self.pile, second], foundation_numbers=[3])
        text = all_text(Document(self.target))
        self.assertNotIn("Фундамент №5", text)
        self.pile["input_hash"] = "stale"
        self.target.unlink()
        with self.assertRaisesRegex(ReportError, "повторно"):
            self.export()
        self.assertFalse(self.target.exists())

    def test_automatic_selection_supports_shallow_only_and_requires_marked_piles(self):
        self.project.calculation_runs[self.shallow["load_key"]] = {
            "snapshot": self.shallow, "settings": deepcopy(self.project.calculation_settings)}
        export_pz_word(self.project, self.target)
        text = all_text(Document(self.target))
        self.assertIn("Свайные расчёты не включены", text)
        self.assertEqual(len(Document(self.target).inline_shapes), 1)
        self.project.calculation_settings["pile_selected_foundations"] = [3]
        self.target.unlink()
        with self.assertRaisesRegex(ReportError, "отсутствует свайный расчёт"):
            export_pz_word(self.project, self.target)
        self.assertFalse(self.target.exists())
        self.project.calculation_runs[pile_run_key(3)] = {"kind": "pile", "snapshot": self.pile}
        export_pz_word(self.project, self.target)
        self.assertIn("Fд =", all_text(Document(self.target)))

    def test_partial_and_diagnostic_results_never_become_complete_checks(self):
        self.project.calculation_settings["pile_hc_m"] = "100"
        self.pile = self.fixture.calculate(3)
        self.shallow = self.calculate_shallow()
        self.export()
        text = all_text(Document(self.target))
        self.assertIn("Статус осадки: НЕ РАССЧИТАНА", text)
        self.assertIn("Итоговая осадка s: НЕ РАССЧИТАНА", text)
        self.assertIn("проверка s ≤ Su не выполнена", text)
        self.assertNotIn("Su = 100", text)

    def test_mass_balance_is_named_comparative_and_keeps_saved_weight_components(self):
        self.project.calculation_settings["pile_settlement_stress_mode"] = MODE_MASS
        self.pile = self.fixture.calculate(3)
        self.shallow = self.calculate_shallow()
        self.export()
        text = all_text(Document(self.target))
        for expected in ("Сравнительный вариант", "не полный расчёт по СП 24", "ΔGсвай", "Gгрунта",
                         "Gусл", "σzy,i", "pнетто"):
            self.assertIn(expected, text)
        self.assertNotIn("ПОЛНЫЙ РАСЧЁТ ПО СП 24", text)

    def test_missing_r0_and_conditional_resistance_are_explicit(self):
        self.shallow.pop("preliminary", None)
        self.pile.pop("conditional_resistance", None)
        self.export()
        text = all_text(Document(self.target))
        self.assertIn("R0 и предварительная площадь не сохранены", text)
        self.assertIn("R под условной подошвой не рассчитано", text)

    def test_pz_preserves_plus_minus_assignment_and_each_checked_direction(self):
        key = '99:even:3:1'
        record = self.catalog.get('load', key)
        data = deepcopy(record['data'])
        data['M'] = {'value': '±10', 'unit': 'tf*m'}
        data['T'] = {'value': '±1.2', 'unit': 'tf'}
        self.catalog.put('load', key, record['version'] + 1, data, record['source'])
        self.pile = self.fixture.calculate(3)
        self.shallow = self.calculate_shallow()
        self.export()
        text = all_text(Document(self.target))
        for expected in ('±10 тс·м', '±1,2 тс', 'направление M +', 'направление M −',
                         'в проверке M = 100 кН·м', 'в проверке M = -100 кН·м'):
            self.assertIn(expected, text)

    def test_duplicate_foundations_and_unselected_empty_results_are_rejected(self):
        for kwargs in ({"foundation_numbers": []}, {"foundation_numbers": [3, 3]}):
            with self.assertRaises(ReportError):
                self.export(**kwargs)
        with self.assertRaisesRegex(ReportError, "повторяется"):
            export_pz_word(self.project, self.target, shallow_snapshots=[self.shallow, self.shallow], pile_snapshots=[])
        self.assertFalse(self.target.exists())


if __name__ == "__main__":
    unittest.main()
