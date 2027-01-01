"""Pile sections and plans use the same saved result as the settlement table."""

from copy import deepcopy
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from oif.domain import FoundationInput, FoundationKind, GeologyLayer, Project
from oif.project_io import load_project, save_project
from oif.pile_project import pile_run_key, pile_snapshot_is_current
from oif.pz_settlement import MODE_LECTURE, MODE_MASS
from oif.settlement_table import settlement_table_rows
from oif.stress_diagram import StressDiagramError, build_stress_diagram, render_stress_svg
from oif.ui.main_window import MainWindow
from oif.units import Quantity


class PileStressDiagramTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.window = MainWindow(self.folder/'catalog.sqlite')
        self.addCleanup(self.window.close)
        self.window.project = Project(
            'Свайные эпюры', scheme_number=18, scheme_variant='even', selected_soils=[29, 40, 81],
            foundations=[FoundationInput(3, FoundationKind.PAD, Quantity.of('3.3', 'm'),
                                         Quantity.of('3.4', 'm'), Quantity.of(2, 'm')),
                         FoundationInput(5, FoundationKind.STRIP, Quantity.of('1.8', 'm'),
                                         Quantity.of(1, 'm'), Quantity.of(2, 'm'))],
            layers=[GeologyLayer('a', 29, D(0), D('4.8')),
                    GeologyLayer('b', 40, D('4.8'), D('11.6')),
                    GeologyLayer('c', 81, D('11.6'), D('21.6'))],
            groundwater_m=D('11.6'), calculation_settings={'pile_gamma_c': '1.2'})
        self.window._load_project_into_forms()
        for row in range(self.window.pile_foundations_table.rowCount()):
            self.window.pile_foundations_table.item(row, 0).setCheckState(Qt.CheckState.Checked)
        self.window._calculate_pile()
        self.project = self.window.project

    def snapshot(self, number, mode=MODE_LECTURE):
        return self.project.calculation_runs[pile_run_key(number, mode)]['snapshot']

    def test_pile_diagram_uses_conditional_geometry_and_saved_boundary_values(self):
        for number, count, total_mm in ((3, 6, '11.69794181057677'), (5, 1, '2.09796725836302')):
            with self.subTest(number=number):
                snapshot = self.snapshot(number)
                before = deepcopy(snapshot)
                diagram = build_stress_diagram(self.project, snapshot)
                block = snapshot['settlement_table']
                self.assertEqual(len(diagram.pile.positions), count)
                self.assertEqual(diagram.depth_m, D(snapshot['pile']['tip_depth_m']))
                self.assertEqual(diagram.width_m, D(block['geometry']['width_m']))
                self.assertEqual(diagram.hc_m, D(block['hc']['value']))
                self.assertAlmostEqual(float(D(block['settlement']['total']['value'])*1000), float(total_mm), places=9)
                for point, row in zip(diagram.points, settlement_table_rows(block)):
                    self.assertEqual((point.z_m, point.sigma_zp_kpa, point.sigma_zy_kpa,
                                      point.sigma_zg_kpa, point.half_sigma_zg_kpa),
                                     (row[1], row[5], None, row[10], row[11]))
                self.assertEqual(snapshot, before)

    def test_plans_show_every_pile_while_sections_project_the_rows(self):
        ns = {'s': 'http://www.w3.org/2000/svg'}
        template = build_stress_diagram(self.project, self.snapshot(3))
        layouts = [
            [(0, 0)], [(-.5, 0), (.5, 0)], [(-.5, -.5), (.5, -.5), (0, .5)],
            [(-.5, -.5), (.5, -.5), (-.5, .5), (.5, .5)],
            [(-1, 0), (0, 0), (1, 0), (0, -1), (0, 1)],
            [(-.5, -1), (.5, -1), (-.5, 0), (.5, 0), (-.5, 1), (.5, 1)],
        ]
        for positions in layouts:
            positions = tuple(tuple(D(str(v)) for v in point) for point in positions)
            pile = replace(template.pile, positions=positions)
            svg = ET.fromstring(render_stress_svg(replace(template, pile=pile)))
            plan = svg.find('.//s:g[@id="pile-plan"]', ns)
            self.assertEqual(plan.get('data-pile-count'), str(len(positions)))
            self.assertEqual(len(plan.findall('s:rect', ns))-1, len(positions))
            section = [n for n in svg.findall('.//s:path', ns) if (n.get('id') or '').startswith('pile-section-')]
            self.assertEqual(len(section), len({p[pile.section_axis] for p in positions}))
            if len(positions) in (1, 4, 6):
                self.assertEqual(len(section), 1 if len(positions) == 1 else 2)

    def test_pile_svg_stresses_use_one_scale_and_depth_starts_at_tips(self):
        svg = ET.fromstring(render_stress_svg(build_stress_diagram(self.project, self.snapshot(3))))
        ns = {'s': 'http://www.w3.org/2000/svg'}
        lines = {n.get('id'): [tuple(map(float, p.split(','))) for p in n.get('points').split()]
                 for n in svg.findall('s:g/s:polyline', ns)}
        self.assertEqual(set(lines), {'sigma_zp', 'sigma_zg', 'half_sigma_zg'})
        self.assertTrue(all(b[1] > a[1] for a, b in zip(lines['sigma_zp'], lines['sigma_zp'][1:])))
        self.assertNotIn('σzy', ET.tostring(svg, encoding='unicode'))
        p = build_stress_diagram(self.project, self.snapshot(3)).points[0]
        sx = (lines['sigma_zp'][0][0]-700)/float(p.sigma_zp_kpa)
        self.assertAlmostEqual((lines['half_sigma_zg'][0][0]-700)/float(p.half_sigma_zg_kpa), sx, places=4)
        self.assertIn('Острия · условная подошва · z = 0', ET.tostring(svg, encoding='unicode'))

    def test_old_methods_and_changed_inputs_require_recalculation(self):
        snapshot = deepcopy(self.snapshot(3))
        snapshot['settlement_table']['method'] = 'shared-conditional-full-layers-v2'
        with self.assertRaisesRegex(StressDiagramError, 'пересчёт'):
            build_stress_diagram(self.project, snapshot)
        self.project.foundations[0] = replace(self.project.foundations[0], width=Quantity.of(4, 'm'))
        with self.assertRaisesRegex(StressDiagramError, 'пересчёт'):
            build_stress_diagram(self.project, self.snapshot(3))
        self.window._refresh_settlement_runs('pile:3')
        self.assertIsNone(self.window._stress_diagram_svg)
        self.assertFalse(self.window.stress_svg_button.isEnabled())

    def test_calculation_selection_reopening_and_exports_work_automatically(self):
        self.assertEqual(self.window.settlement_run_combo.currentData(), 'pile:3')
        self.assertIsNotNone(self.window._stress_diagram_svg)
        diagrams = {}
        for number in (3, 5):
            self.window._refresh_settlement_runs(f'pile:{number}')
            self.assertIsNotNone(self.window._stress_diagram_svg)
            self.assertIn('σzp', self.window.stress_diagram_note.text())
            self.assertNotIn('σzy', self.window.stress_diagram_note.text())
            diagrams[number] = self.window._stress_diagram_svg
        path = self.folder/'saved.oifproj'
        save_project(self.project, path)
        self.window.project = load_project(path)
        self.window._load_project_into_forms()
        with patch('oif.ui.main_window.design_pile_group', side_effect=AssertionError('unexpected recalculation')):
            for number in (3, 5, 3):
                self.window._refresh_settlement_runs(f'pile:{number}')
                self.assertEqual(self.window._stress_diagram_svg, diagrams[number])
                self.window._open_screen('Сводные результаты')
                self.window._open_screen('Таблицы осадок')
                self.assertEqual(self.window._stress_diagram_svg, diagrams[number])
            for extension in ('svg', 'png'):
                target = self.folder/f'piles.{extension}'
                with patch('oif.ui.main_window.QFileDialog.getSaveFileName', return_value=(str(target), '')):
                    self.window._save_stress_diagram(extension)
                self.assertTrue(target.is_file())
                self.assertGreater(target.stat().st_size, 100)

    def test_nonstandard_hc_profile_keeps_its_threshold_curve_without_sigma_zy(self):
        diagram = build_stress_diagram(self.project, self.snapshot(3))
        svg = ET.fromstring(render_stress_svg(replace(diagram, threshold=D('.2'))))
        ns = {'s': 'http://www.w3.org/2000/svg'}
        curves = {n.get('id') for n in svg.findall('s:g/s:polyline', ns)}
        self.assertEqual(curves, {'sigma_zp', 'sigma_zg', 'half_sigma_zg', 'hc_threshold'})
        self.assertNotIn('σzy', ET.tostring(svg, encoding='unicode'))

    def test_legacy_saved_pz_result_is_stale_until_recalculated_with_lecture_formula(self):
        for number in (3, 5):
            snapshot = self.snapshot(number)
            snapshot['settlement_table']['stress_mode'] = 'pz'
            snapshot['settlement_table']['method'] = 'conditional-stress-modes-full-layers-v4'
        self.window._refresh_settlement_runs('pile:3')
        self.assertIsNone(self.window._stress_diagram_svg)
        self.assertFalse(self.window.stress_svg_button.isEnabled())
        self.assertEqual(self.window.pile_settlement_stress_mode.currentData(), MODE_LECTURE)
        self.assertIn('σzp', self.window.pile_settlement_formula_note.text())
        self.assertNotIn('σzy', self.window.pile_settlement_formula_note.text())
        self.window._calculate_pile()
        for number, total_mm in ((3, '11.69794181057677'), (5, '2.09796725836302')):
            block = self.snapshot(number)['settlement_table']
            self.assertEqual(block['stress_mode'], MODE_LECTURE)
            self.assertAlmostEqual(float(block['settlement']['total']['value']) * 1000, float(total_mm), places=9)
            self.window._refresh_settlement_runs(f'pile:{number}')
            self.assertIsNotNone(self.window._stress_diagram_svg)
            self.assertNotIn('σzy', self.window._stress_diagram_svg)
            diagram = build_stress_diagram(self.project, self.snapshot(number))
            self.assertEqual(diagram.pile_stress_mode, MODE_LECTURE)
            self.assertTrue(all(p.sigma_zy_kpa is None for p in diagram.points))

    def test_legacy_input_mode_round_trip_cannot_change_new_calculation(self):
        for legacy_mode in ('none', 'pz'):
            with self.subTest(legacy_mode=legacy_mode):
                self.project.calculation_settings['pile_settlement_stress_mode'] = legacy_mode
                path = self.folder / f'legacy-{legacy_mode}.oifproj'
                save_project(self.project, path)
                self.window.project = load_project(path)
                self.project = self.window.project
                self.window._load_project_into_forms()
                self.assertEqual(self.window.pile_settlement_stress_mode.currentData(), MODE_LECTURE)
                self.assertIn('σzp', self.window.pile_settlement_formula_note.text())
                self.window._calculate_pile()
                block = self.snapshot(3)['settlement_table']
                self.assertEqual(block['stress_mode'], MODE_LECTURE)
                self.assertTrue(pile_snapshot_is_current(self.project, self.snapshot(3)))
                self.assertAlmostEqual(float(block['settlement']['total']['value']) * 1000, 11.69794181057677, places=9)
                self.assertTrue(all(x['sigma_zy_average'] is None for x in block['settlement']['layers']))
                for extension in ('svg', 'png'):
                    target = self.folder / f'lecture-{legacy_mode}.{extension}'
                    with patch('oif.ui.main_window.QFileDialog.getSaveFileName', return_value=(str(target), '')):
                        self.window._save_stress_diagram(extension)
                    self.assertTrue(target.is_file())
                    self.assertGreater(target.stat().st_size, 100)

    def test_mass_mode_draws_saved_full_pressure_and_constant_reference_stress(self):
        lecture = {n: deepcopy(self.snapshot(n)) for n in (3, 5)}
        self.window.pile_settlement_stress_mode.setCurrentIndex(
            self.window.pile_settlement_stress_mode.findData(MODE_MASS))
        self.window.pile_concrete_unit_weight_kn_m3.setText('25')
        self.window._calculate_pile()
        ns = {'s': 'http://www.w3.org/2000/svg'}
        for number in (3, 5):
            with self.subTest(number=number):
                snapshot = self.snapshot(number, MODE_MASS)
                block = snapshot['settlement_table']
                self.assertEqual(block['stress_mode'], MODE_MASS)
                self.assertEqual(snapshot['layout'], lecture[number]['layout'])
                self.assertEqual(snapshot['pile'], lecture[number]['pile'])
                self.assertEqual(self.snapshot(number), lecture[number])
                diagram = build_stress_diagram(self.project, snapshot)
                sigma_base = D(block['geometry']['sigma_zg_base_kpa'])
                for point, row in zip(diagram.points, settlement_table_rows(block)):
                    self.assertEqual(point.sigma_zp_kpa, row[5])
                    self.assertEqual(point.sigma_zy_kpa, row[7])
                    self.assertEqual(point.sigma_zy_kpa, row[4] * sigma_base)
                self.assertEqual(diagram.points[0].sigma_zp_kpa, D(block['weight_breakdown']['full_pressure_kpa']))
                rendered = render_stress_svg(diagram)
                svg = ET.fromstring(rendered)
                curves = {n.get('id'): n for n in svg.findall('s:g/s:polyline', ns)}
                self.assertEqual(set(curves), {'sigma_zp', 'sigma_zg', 'half_sigma_zg', 'sigma_zy'})
                self.assertTrue(all(float(pair.split(',')[0]) > 700 for pair in curves['sigma_zy'].get('points').split()))
                self.assertIn('Вариант 2, сравнительный', rendered)
                self.assertIn('Hc: σzp−σzy = α·pнет', rendered)
                self.assertIn('полная σzp для поиска не используется', rendered)
                self.window._refresh_settlement_runs(pile_run_key(number, MODE_MASS))
                self.assertEqual(self.window._stress_diagram_svg, rendered)

    def test_two_modes_round_trip_and_concrete_weight_edit_only_invalidates_mass(self):
        self.window._refresh_settlement_runs('pile:3')
        lecture_svg = self.window._stress_diagram_svg
        control = self.window.pile_settlement_stress_mode
        control.setCurrentIndex(control.findData(MODE_MASS))
        self.window._calculate_pile()
        mass_key = pile_run_key(3, MODE_MASS)
        self.window._refresh_settlement_runs(mass_key)
        mass_svg = self.window._stress_diagram_svg
        path = self.folder / 'two-modes.oifproj'
        save_project(self.project, path)
        self.window.project = load_project(path)
        self.project = self.window.project
        self.window._load_project_into_forms()
        self.assertEqual(control.currentData(), MODE_MASS)
        for key, svg in (('pile:3', lecture_svg), (mass_key, mass_svg)):
            self.window._refresh_settlement_runs(key)
            self.assertEqual(self.window._stress_diagram_svg, svg)
        self.window.pile_concrete_unit_weight_kn_m3.setText('26')
        self.window._refresh_settlement_runs(mass_key)
        self.assertIsNone(self.window._stress_diagram_svg)
        self.window._refresh_settlement_runs('pile:3')
        self.assertEqual(self.window._stress_diagram_svg, lecture_svg)
