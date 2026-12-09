"""Проверка отображения геологического рисунка и редактируемого импорта."""

import os
import tempfile
import unittest
from decimal import Decimal
from importlib.resources import files
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from oif.geology_figures import BOREHOLE_DRAFTS
from oif.seed import SOILS
from oif.ui.main_window import MainWindow


class GeologyFigureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_all_variants_have_figures_and_draft_is_editable(self):
        for number in range(1, 26):
            self.assertTrue(files("oif").joinpath(f"data/geology/{number}.png").is_file())
        with tempfile.TemporaryDirectory() as directory:
            window = MainWindow(Path(directory) / "catalog.sqlite")
            window.layers_table.setRowCount(0)
            window.geology_scheme_spin.setValue(22)
            window._import_geology_borehole()
            draft = BOREHOLE_DRAFTS[(22, 2)]
            self.assertEqual(window.layers_table.rowCount(), len(draft.layers))
            self.assertEqual(window.geology_mode_combo.currentData(), "elevation")
            self.assertEqual(Decimal(window.water_edit.text()), Decimal("118"))
            window.layers_table.item(0, 2).setText("124.7")
            window.layers_table.item(1, 1).setText("124.7")
            window._forms_to_project()
            self.assertEqual(str(window.project.layers[0].bottom_m), "4.9")
            self.assertEqual(window.project.calculation_settings["technogenic_replacement_soil_number"], 0)
            self.assertEqual(window.project.calculation_settings["pile_gamma_c"], "1.2")
            window.pile_gamma_c.setText("1,05")
            window._forms_to_project()
            self.assertEqual(window.project.calculation_settings["pile_gamma_c"], "1.05")
            self.assertIn("скважина 2", window.project.calculation_settings["geology_import_source"])
            window.geology_confirmed.setChecked(True)
            window.layers_table.removeRow(2)
            self.assertFalse(window.geology_confirmed.isChecked())
            window.geology_confirmed.setChecked(True)
            window.geology_mode_combo.setCurrentIndex(window.geology_mode_combo.findData("depth"))
            self.assertFalse(window.geology_confirmed.isChecked())
            window.close()

    def test_reviewed_drafts_are_contiguous(self):
        self.assertEqual({key[0] for key in BOREHOLE_DRAFTS}, set(range(1, 26)))
        for draft in BOREHOLE_DRAFTS.values():
            self.assertEqual(draft.layers[0][1], draft.surface)
            for (_, _, bottom), (_, top, _) in zip(draft.layers, draft.layers[1:]):
                self.assertEqual(bottom, top)
            for _, top, bottom in draft.layers:
                self.assertGreater(top, bottom)
            for number, _, _ in draft.layers:
                self.assertTrue(number == -1 or number in SOILS)
            if draft.groundwater is not None:
                self.assertLessEqual(draft.groundwater, draft.surface)

    def test_every_variant_imports_as_editable_layers(self):
        with tempfile.TemporaryDirectory() as directory:
            window = MainWindow(Path(directory) / "catalog.sqlite")
            for number in range(1, 26):
                window.layers_table.setRowCount(0)
                window.geology_scheme_spin.setValue(number)
                self.assertTrue(window.geology_import.isEnabled())
                window._import_geology_borehole()
                window._forms_to_project()
                draft = BOREHOLE_DRAFTS[(number, 2)]
                self.assertEqual([layer.soil_number for layer in window.project.layers],
                                 [soil for soil, _, _ in draft.layers])
                self.assertEqual(window.layers_table.rowCount(), len(draft.layers))
                self.assertFalse(window.geology_confirmed.isChecked())
            window.close()
