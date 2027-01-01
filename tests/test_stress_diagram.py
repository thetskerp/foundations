"""The drawing uses saved boundaries and never changes the engineering result."""

from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

from PySide6.QtWidgets import QApplication

from oif.catalog import Catalog
from oif.domain import FoundationInput, FoundationKind, GeologyLayer, Project
from oif.project_io import input_fingerprint, save_project
from oif.seed import install_pilot_catalog
from oif.settlement_table import settlement_table_rows
from oif.shallow import ShallowFoundationCalculator, ShallowOptions
from oif.stress_diagram import StressDiagramError, build_stress_diagram, render_stress_svg
from oif.ui.main_window import MainWindow
from oif.ui.stress_diagram import stress_diagram_image
from oif.units import Quantity


class StressDiagramTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        warnings=patch('oif.ui.main_window.QMessageBox.warning')
        self.warning=warnings.start()
        self.addCleanup(warnings.stop)
        critical=patch('oif.ui.main_window.QMessageBox.critical')
        self.critical=critical.start()
        self.addCleanup(critical.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.catalog = Catalog(self.folder / 'catalog.sqlite')
        install_pilot_catalog(self.catalog)
        self.project = Project(
            'Эпюры', scheme_number=18, scheme_variant='even', selected_soils=[29, 67],
            foundations=[FoundationInput(3, FoundationKind.PAD, Quantity.of(3, 'm'),
                                         Quantity.of(3, 'm'), Quantity.of(2, 'm'))],
            layers=[GeologyLayer('loam', 29, Decimal(0), Decimal(3)),
                    GeologyLayer('sand', 67, Decimal(3), Decimal(25))])
        options = ShallowOptions(
            combination=1, rigid_scheme=False, length_height_ratio=None,
            sand_moisture=None, loose_sand=False, strength_from_tests=True,
            moment_at_base=Quantity.of(0, 'kN*m'), moment_basis='задано',
            foundation_unit_weight=Quantity.of(20, 'kN/m3'),
            gamma_below_base=Quantity.of(20, 'kN/m3'), groundwater_absent=True,
            submerged_gamma_by_soil={}, hc_step_fraction=Decimal('.2'))
        self.snapshot = ShallowFoundationCalculator(self.catalog).calculate(self.project, 3, options).as_snapshot()
        self.snapshot['input_hash'] = input_fingerprint(self.project)
        self.project.calculation_snapshot = self.snapshot

    def test_vertices_are_boundary_values_and_original_data_are_unchanged(self):
        original = deepcopy(self.snapshot)
        diagram = build_stress_diagram(self.project, self.snapshot)
        rows = settlement_table_rows(self.snapshot)
        self.assertEqual(len(diagram.points), len(rows))
        for point, row in zip(diagram.points, rows):
            self.assertEqual((point.z_m, point.sigma_zp_kpa, point.sigma_zg_kpa,
                              point.half_sigma_zg_kpa, point.sigma_zy_kpa),
                             (row[1], row[5], row[10], row[11], row[7]))
        self.assertNotEqual(diagram.points[1].sigma_zp_kpa, rows[1][6])
        self.assertEqual(diagram.hc_m, Decimal(self.snapshot['hc']['depth']['value']))
        self.assertEqual(self.snapshot, original)

    def test_svg_depth_increases_downwards_and_both_right_curves_share_a_scale(self):
        diagram = build_stress_diagram(self.project, self.snapshot)
        svg = ET.fromstring(render_stress_svg(diagram))
        ns = {'s':'http://www.w3.org/2000/svg'}
        lines = {node.get('id'): [tuple(map(float,p.split(','))) for p in node.get('points').split()]
                 for node in svg.findall('s:g/s:polyline', ns)}
        self.assertEqual(set(lines), {'sigma_zp', 'sigma_zg', 'half_sigma_zg', 'sigma_zy'})
        self.assertTrue(all(b[1] > a[1] for a,b in zip(lines['sigma_zp'],lines['sigma_zp'][1:])))
        self.assertTrue(all(x <= 700 for x,_ in lines['sigma_zg']))
        self.assertTrue(all(x >= 700 for x,_ in lines['sigma_zp']))
        p = diagram.points[0]
        sx=(lines['sigma_zp'][0][0]-700)/float(p.sigma_zp_kpa)
        self.assertAlmostEqual((lines['half_sigma_zg'][0][0]-700)/float(p.half_sigma_zg_kpa),sx,places=4)
        self.assertFalse(stress_diagram_image(render_stress_svg(diagram), 1400).isNull())

    def test_stale_geometry_and_missing_boundaries_do_not_produce_a_mixed_diagram(self):
        self.project.foundations[0] = replace(self.project.foundations[0], width=Quantity.of(4, 'm'))
        with self.assertRaisesRegex(StressDiagramError, 'пересчёт'):
            build_stress_diagram(self.project, self.snapshot)
        self.project.foundations[0] = replace(self.project.foundations[0], width=Quantity.of(3, 'm'))
        self.snapshot['settlement']['layers'][0]['sigma_zy_bottom'] = None
        with self.assertRaisesRegex(StressDiagramError, 'повторно'):
            build_stress_diagram(self.project, self.snapshot)
        del self.snapshot['settlement']['layers'][0]['sigma_zp_bottom']
        with self.assertRaisesRegex(StressDiagramError, 'повторно'):
            build_stress_diagram(self.project, self.snapshot)

    def test_saved_lecture_threshold_is_shown_without_replacing_the_half_curve(self):
        self.snapshot['hc']['threshold'] = '.2'
        diagram = build_stress_diagram(self.project, self.snapshot)
        svg = render_stress_svg(diagram)
        self.assertIn('id="half_sigma_zg"', svg)
        self.assertIn('id="hc_threshold"', svg)
        self.assertEqual(diagram.hc_m, Decimal(self.snapshot['hc']['depth']['value']))

    def test_ui_can_show_and_export_and_does_not_recalculate_when_reopened(self):
        window=MainWindow(self.folder/'ui-catalog.sqlite')
        self.addCleanup(window.close)
        window.project=self.project
        window._load_project_into_forms()
        window._refresh_settlement_runs('__last__')
        self.assertIsNotNone(window._stress_diagram_svg)
        saved_svg=window._stress_diagram_svg
        for name in ['Расчёт R и осадки','Таблицы осадок']:
            window._open_screen(name)
        self.assertEqual(window._stress_diagram_svg,saved_svg)
        for extension in ['svg','png']:
            path=self.folder/f'plot.{extension}'
            with patch('oif.ui.main_window.QFileDialog.getSaveFileName',return_value=(str(path),'')):
                window._save_stress_diagram(extension)
            self.assertTrue(path.is_file())
            self.assertGreater(path.stat().st_size, 100)
        self.warning.assert_not_called()
        self.project.foundations[0]=replace(self.project.foundations[0],depth=Quantity.of(3,'m'))
        window._show_settlement_table()
        self.assertIsNone(window._stress_diagram_svg)
        self.assertFalse(window.stress_svg_button.isEnabled())

    def test_calculation_opening_and_foundation_selection_build_diagrams_automatically(self):
        window=MainWindow(self.folder/'automatic-catalog.sqlite')
        self.addCleanup(window.close)
        self.project.foundations.append(FoundationInput(
            5, FoundationKind.STRIP, Quantity.of('1.8','m'), Quantity.of(1,'m'), Quantity.of(2,'m')))
        self.project.calculation_snapshot=None
        window.project=self.project
        window._load_project_into_forms()
        self.assertIsNone(window._stress_diagram_svg)
        window.calc_rigid.setCurrentIndex(window.calc_rigid.findData(False))
        window.calc_strength_tests.setCurrentIndex(window.calc_strength_tests.findData(True))
        window.calc_water_absent.setChecked(True)
        for field,value in [('calc_moment','0'),('calc_moment_basis','задано'),
                            ('calc_gamma_f','20'),('calc_gamma_below','20'),('calc_step','0.2')]:
            getattr(window,field).setText(value)
        diagrams={}
        for number in [3,5]:
            window.calc_foundation.setValue(number)
            window._calculate_shallow()
            self.warning.assert_not_called()
            self.assertIsNotNone(window._stress_diagram_svg)
            self.assertIn(f'Фундамент №{number}',window._stress_diagram_svg)
            self.assertEqual(window.settlement_run_combo.currentData(),f'18:even:{number}:1')
            diagrams[number]=window._stress_diagram_svg
        saved=self.folder/'automatic.oifproj'
        save_project(window.project,saved)
        reopened=MainWindow(self.folder/'reopened-catalog.sqlite')
        self.addCleanup(reopened.close)
        with patch('oif.ui.main_window.QFileDialog.getOpenFileName',return_value=(str(saved),'')):
            reopened._open()
        self.critical.assert_not_called()
        self.assertEqual(reopened._stress_diagram_svg,diagrams[5])
        for number in [3,5,3]:
            reopened.settlement_run_combo.setCurrentIndex(
                reopened.settlement_run_combo.findData(f'18:even:{number}:1'))
            self.assertEqual(reopened._stress_diagram_svg,diagrams[number])
        original=deepcopy(reopened.project.calculation_runs)
        reopened._open_screen('Сводные результаты')
        reopened._open_screen('Таблицы осадок')
        self.assertEqual(reopened._stress_diagram_svg,diagrams[3])
        self.assertEqual(reopened.project.calculation_runs,original)
