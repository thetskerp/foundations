"""PZ reports preserve first-combination inputs and incomplete checks."""

import tempfile
import unittest
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

from docx import Document
from docx.enum.section import WD_ORIENT
from openpyxl import load_workbook

from oif.domain import FoundationInput, FoundationKind, GeologyLayer
from oif.pile_design import design_pile_group
from oif.pile_project import PILE_CALCULATION_METHOD, PILE_INPUT_HASH_KIND, pile_input_fingerprint
from oif.project_io import input_fingerprint
from oif.pz_settlement import MODE_LECTURE, MODE_MASS
from oif.reports.common import ReportError
from oif.reports.pile_excel import export_pile_excel
from oif.reports.pile_word import export_pile_word
from oif.settlement_table import (format_settlement_cell, settlement_table_columns,
                                  settlement_table_display_rows, settlement_table_headers)
from oif.units import Quantity
from tests import test_pile_design


def word_text(path):
    document = Document(path)
    return '\n'.join(p.text for p in document.paragraphs) + '\n' + '\n'.join(
        cell.text for table in document.tables for row in table.rows for cell in row.cells)


def excel_text(book):
    return '\n'.join(str(cell.value) for sheet in book for row in sheet for cell in row if cell.value is not None)


class PileReportTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_pile_design.PileDesignTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.project, self.catalog = self.fixture.project, self.fixture.catalog
        self.fixture.assignment(1000, 100, 30)
        self.snapshot = self.calculate(3)

    def calculate(self, number):
        snapshot = design_pile_group(self.project, self.catalog, number)
        self.project.catalog_snapshot = {
            'soils': {str(layer.soil_number): self.catalog.get('soil', str(layer.soil_number))
                      for layer in self.project.layers},
            'loads': {f'{self.project.scheme_number}:{self.project.scheme_variant}:{foundation.number}:{case}':
                      self.catalog.get('load', f'{self.project.scheme_number}:{self.project.scheme_variant}:{foundation.number}:{case}')
                      for foundation in self.project.foundations for case in (1, 2)},
        }
        snapshot['input_hash_kind'] = PILE_INPUT_HASH_KIND
        snapshot['input_hash'] = pile_input_fingerprint(self.project, number)
        return snapshot

    def add_strip(self):
        self.project.foundations.append(FoundationInput(5, FoundationKind.STRIP, Quantity.of('1.8', 'm'),
                                                       Quantity.of(1, 'm'), Quantity.of(2, 'm')))
        self.catalog.put('load', '99:even:5:1', 1,
                         {'N': Quantity.of(10, 'tf').as_dict(), 'M': Quantity.of(2, 'tf*m').as_dict(),
                          'T': None}, 'strip assignment')
        return self.calculate(5)

    def test_exports_first_assignment_capacity_and_actual_y_forces(self):
        self.fixture.assignment(9999, 8888, combination=2)
        snapshot = self.calculate(3)
        with tempfile.TemporaryDirectory() as directory:
            word_path, excel_path = Path(directory) / 'pile.docx', Path(directory) / 'pile.xlsx'
            export_pile_word(self.project, snapshot, word_path)
            export_pile_excel(self.project, snapshot, excel_path)
            text = word_text(word_path)
            for expected in ('100·10 = 1000 кН', '10·10 = 100 кН·м', '3·10 = 30 кН',
                             'assignment fixture', 'γc', 'γR,R', 'γR,f', '0,3² = 0,09', '4·0,3 = 1,2',
                             'n₀ = 1,2N/Fд', '1000/4 + 100·(-0,5)/1 = 200',
                             'Nmin = 200 кН; Nmax = 300 кН', 'M·yᵢ/Σyⱼ²'):
                self.assertIn(expected, text)
            for forbidden in ('Сочетание 2', '9999', '8888', 'Gроств', 'Gгрунта', 'NΣ,I', 'M·xᵢ/Σxⱼ²', 'T·h'):
                self.assertNotIn(forbidden, text)
            book = load_workbook(excel_path, read_only=True, data_only=True)
            try:
                self.assertEqual(book.sheetnames, ['01 Сводка', '02 Нагрузки', '03 Подбор', '04 Примечания', '05 Таблица осадки'])
                values = {row[0].value: row[1].value for row in book['01 Сводка'] if len(row) > 1}
                self.assertEqual(values['Площадь сечения A'], 0.09)
                self.assertEqual(values['Периметр ствола u'], 1.2)
                self.assertAlmostEqual(values['Несущая способность Fд'], float(snapshot['pile']['Fd_kn']))
                self.assertEqual(values['Принято свай'], 4)
                self.assertEqual(values['Статус расчёта'], 'ВЫПОЛНЕН ПО ГРУНТУ')
                rows = list(book['02 Нагрузки'].values)
                self.assertTrue(any(row[1:5] == ('N', '100.0 тс', 1000, 'кН') for row in rows))
                self.assertTrue(any(row[0] == 1 and row[2] == 200 and row[4] == 'ВЫПОЛНЕНО' for row in rows))
                self.assertIn('Σyⱼ²', excel_text(book))
                self.assertNotIn('Сочетание 2', excel_text(book))
            finally:
                book.close()

    def test_rounding_and_rejected_four_pile_plan_are_present(self):
        self.fixture.assignment(1000, 550)
        snapshot = self.calculate(3)
        self.assertEqual(len(snapshot['layout']), 6)
        trials = snapshot['iterations'][0]['layout_trials']
        self.assertTrue(any(trial['count'] == 4 and not trial['ok'] for trial in trials))
        with tempfile.TemporaryDirectory() as directory:
            word_path, excel_path = Path(directory) / 'pile.docx', Path(directory) / 'pile.xlsx'
            export_pile_word(self.project, snapshot, word_path)
            export_pile_excel(self.project, snapshot, excel_path)
            text = word_text(word_path)
            self.assertIn(f"n₀ = {snapshot['preliminary_pile_count']}", text)
            self.assertIn('Σyⱼ² = (-1)² + (-1)² + (0)² + (0)² + (1)² + (1)² = 4 м²', text)
            book = load_workbook(excel_path, read_only=True, data_only=True)
            try:
                raw = float(snapshot['preliminary_cases'][0]['raw'])
                row = next(row for row in book['01 Сводка'] if row[0].value == 1 and isinstance(row[1].value, (int, float)))
                self.assertAlmostEqual(row[1].value, raw, places=12)
                self.assertEqual(row[2].value, snapshot['preliminary_cases'][0]['rounded'])
                self.assertIn('НЕ ВЫПОЛНЕНО', excel_text(book))
            finally:
                book.close()

    def test_missing_unused_shear_is_reported_without_substitution_by_zero(self):
        key = '99:even:3:1'
        record = self.catalog.get('load', key)
        data = deepcopy(record['data'])
        data['T'] = None
        self.catalog.put('load', key, record['version'] + 1, data, record['source'])
        snapshot = self.calculate(3)
        self.assertIsNone(snapshot['loads'][0]['source_loads']['T'])
        self.assertIsNone(snapshot['loads'][0]['T_kn'])
        with tempfile.TemporaryDirectory() as directory:
            word_path, excel_path = Path(directory) / 'pile.docx', Path(directory) / 'pile.xlsx'
            export_pile_word(self.project, snapshot, word_path)
            export_pile_excel(self.project, snapshot, excel_path)
            self.assertIn('Не указана; в распределении осевых усилий не используется', word_text(word_path))
            book = load_workbook(excel_path, read_only=True, data_only=True)
            try:
                rows = [row for row in book['02 Нагрузки'].values if row[1] == 'T']
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0][2:4], ('—', '—'))
            finally:
                book.close()

    def test_assignment_plus_minus_loads_keep_raw_signs_and_both_checked_moments(self):
        key = '99:even:3:1'
        record = self.catalog.get('load', key)
        data = deepcopy(record['data'])
        data['M'] = {'value': '±10', 'unit': 'tf*m'}
        data['T'] = {'value': '±1.2', 'unit': 'tf'}
        self.catalog.put('load', key, record['version'] + 1, data, record['source'])
        snapshot = self.calculate(3)
        self.assertEqual(len(snapshot['loads']), 2)
        self.assertEqual({load['moment_direction'] for load in snapshot['loads']}, {'+', '−'})
        with tempfile.TemporaryDirectory() as directory:
            word_path, excel_path = Path(directory) / 'signed.docx', Path(directory) / 'signed.xlsx'
            export_pile_word(self.project, snapshot, word_path)
            export_pile_excel(self.project, snapshot, excel_path)
            text = word_text(word_path)
            for expected in ('±10 тс·м', '±1,2 тс', 'направление M +', 'направление M −',
                             'в проверке M = 100 кН·м', 'в проверке M = -100 кН·м', '±12 кН'):
                self.assertIn(expected, text)
            book = load_workbook(excel_path, read_only=True, data_only=True)
            try:
                text = excel_text(book)
                for expected in ('±10 тс·м', '±1,2 тс', 'направление M +', 'направление M −',
                                 'в проверке M = 100 кН·м', 'в проверке M = -100 кН·м'):
                    self.assertIn(expected, text)
            finally:
                book.close()

    def test_partial_strip_preserves_moment_and_does_not_claim_full_pass(self):
        snapshot = self.add_strip()
        self.assertEqual(snapshot['calculation_status'], 'partial')
        with tempfile.TemporaryDirectory() as directory:
            word_path, excel_path = Path(directory) / 'strip.docx', Path(directory) / 'strip.xlsx'
            export_pile_word(self.project, snapshot, word_path)
            export_pile_excel(self.project, snapshot, excel_path)
            text = word_text(word_path)
            for expected in ('ЧАСТИЧНЫЙ РАСЧЁТ', '2·10 = 20 кН·м', '100/1 = 100',
                             'Учёт момента не выполнен', 'Проверка только по N', 'Σyⱼ² = 0'):
                self.assertIn(expected, text)
            self.assertNotIn('100/1 + 0 = 100', text)
            self.assertNotIn('После проверки усилий принято 1 свай', text)
            book = load_workbook(excel_path, read_only=True, data_only=True)
            try:
                values = {row[0].value: row[1].value for row in book['01 Сводка'] if len(row) > 1}
                self.assertEqual(values['Статус расчёта'], 'ЧАСТИЧНЫЙ РАСЧЁТ')
                self.assertEqual(values['Проверка момента'], 'НЕ РАССЧИТАНО')
                self.assertNotIn('Принято свай', values)
                self.assertIn('Рассматривается свай', values)
                self.assertIn('2.0 × 10.0 = 20.0', excel_text(book))
                self.assertIn('Вертикальная часть Nᵢ = N/n', excel_text(book))
            finally:
                book.close()

    def test_strip_with_zero_moment_does_not_get_an_invented_moment_warning(self):
        self.add_strip()
        key = '99:even:5:1'
        record = self.catalog.get('load', key)
        data = deepcopy(record['data'])
        data['M'] = Quantity.of(0, 'tf*m').as_dict()
        self.catalog.put('load', key, record['version'] + 1, data, record['source'])
        complete = self.calculate(5)
        self.assertEqual(complete['calculation_status'], 'complete')
        data['N'] = Quantity.of(500, 'tf').as_dict()
        self.catalog.put('load', key, record['version'] + 2, data, record['source'])
        partial = self.calculate(5)
        self.assertEqual(partial['calculation_status'], 'partial')
        self.assertNotIn('moment', partial['checks'])
        with tempfile.TemporaryDirectory() as directory:
            word_path, excel_path = Path(directory) / 'layout.docx', Path(directory) / 'layout.xlsx'
            export_pile_word(self.project, partial, word_path)
            export_pile_excel(self.project, partial, excel_path)
            text = word_text(word_path)
            self.assertIn('ЧАСТИЧНЫЙ РАСЧЁТ', text)
            self.assertIn('Схема размещения свай не определена', text)
            self.assertIn('НЕ ВЫПОЛНЕНО', text)
            self.assertNotIn('Учёт момента не выполнен', text)
            self.assertNotIn('Моментное слагаемое не вычисляется', text)
            book = load_workbook(excel_path, read_only=True, data_only=True)
            try:
                values = {row[0].value: row[1].value for row in book['01 Сводка'] if len(row) > 1}
                self.assertEqual(values['Схема размещения свай'], 'НЕ РАССЧИТАНО')
                self.assertNotIn('Проверка момента', values)
            finally:
                book.close()

    def test_only_selected_foundations_are_exported_and_all_are_validated(self):
        second = self.add_strip()
        with tempfile.TemporaryDirectory() as directory:
            word_path, excel_path = Path(directory) / 'piles.docx', Path(directory) / 'piles.xlsx'
            export_pile_word(self.project, [self.snapshot, second], word_path)
            export_pile_excel(self.project, [self.snapshot, second], excel_path)
            text = word_text(word_path)
            self.assertIn('Фундамент №3.', text)
            self.assertIn('Фундамент №5.', text)
            self.assertIn('ЧАСТИЧНЫЙ РАСЧЁТ', text)
            book = load_workbook(excel_path, read_only=True)
            try:
                self.assertEqual(len(book.sheetnames), 10)
                self.assertIn('Ф3 01 Сводка', book.sheetnames)
                self.assertIn('Ф5 01 Сводка', book.sheetnames)
            finally:
                book.close()
            export_pile_word(self.project, [second], word_path)
            self.assertNotIn('Фундамент №3.', word_text(word_path))
            second['input_hash'] = 'old'
            for export in (export_pile_word, export_pile_excel):
                target = Path(directory) / 'stale-report'
                with self.assertRaisesRegex(ReportError, 'повторно'):
                    export(self.project, [self.snapshot, second], target)
                self.assertFalse(target.exists())

    def test_extra_legacy_check_results_and_weights_are_not_report_sections(self):
        self.snapshot['checks'].update({
            'settlement': {'status': 'pass', 'result': {'settlement_m': '0.018'}},
            'cap_strength': {'status': 'pass', 'result': {'capacity_kn_m': 12345}},
        })
        self.snapshot['cap']['weight_kn'] = '999999'
        self.snapshot['pile']['self_weight_design_kn'] = '999999'
        with tempfile.TemporaryDirectory() as directory:
            word_path, excel_path = Path(directory) / 'pile.docx', Path(directory) / 'pile.xlsx'
            export_pile_word(self.project, self.snapshot, word_path)
            export_pile_excel(self.project, self.snapshot, excel_path)
            text = word_text(word_path)
            for value in ('0,018', 'capacity_kn_m', '999999', 'Расчёт осадки свайного куста'):
                self.assertNotIn(value, text)
            book = load_workbook(excel_path, read_only=True, data_only=True)
            try:
                self.assertEqual(len(book.sheetnames), 5)
                self.assertFalse(any(cell.value in (0.018, 12345, 999999, '999999') for sheet in book for row in sheet for cell in row))
            finally:
                book.close()

    def test_real_assignment_pz_results_are_exported_without_second_case(self):
        p = self.project
        p.name, p.scheme_number = 'Контроль Пашков', 18
        p.selected_soils = [29, 40, 81]
        p.layers = [GeologyLayer('1', 29, Decimal(0), Decimal('4.8')),
                    GeologyLayer('2', 40, Decimal('4.8'), Decimal('11.6')),
                    GeologyLayer('3', 81, Decimal('11.6'), Decimal('21.6'))]
        p.foundations = [FoundationInput(3, FoundationKind.PAD, Quantity.of('3.3', 'm'),
                                        Quantity.of('3.4', 'm'), Quantity.of(2, 'm')),
                         FoundationInput(5, FoundationKind.STRIP, Quantity.of('1.8', 'm'),
                                         Quantity.of(1, 'm'), Quantity.of(2, 'm'))]
        first, second = self.calculate(3), self.calculate(5)
        self.assertEqual(first['calculation_method'], PILE_CALCULATION_METHOD)
        self.assertEqual(first['pile']['length_m'], '14')
        self.assertAlmostEqual(float(first['pile']['Fd_kn']), 811.34016)
        self.assertEqual(second['calculation_status'], 'partial')
        with tempfile.TemporaryDirectory() as directory:
            word_path, excel_path = Path(directory) / 'pashkov.docx', Path(directory) / 'pashkov.xlsx'
            export_pile_word(p, [first, second], word_path)
            export_pile_excel(p, [first, second], excel_path)
            text = word_text(word_path)
            for expected in ('235·10 = 2350 кН', '63·10 = 630 кН·м', '811,34 кН',
                             'Nmax = 549,167 кН', 'ЧАСТИЧНЫЙ РАСЧЁТ'):
                self.assertIn(expected, text)
            self.assertNotIn('337·10', text)
            self.assertNotIn('Сочетание 2', text)

    def test_diagnostic_settlement_table_preserves_boundaries_and_has_no_final_settlement(self):
        self.project.calculation_settings['pile_hc_m'] = '100'
        snapshot = self.calculate(3)
        block = snapshot['settlement_table']
        self.assertEqual(block['status'], 'not_calculated')
        self.assertIsNone(block['hc'])
        self.assertEqual(block['hc_origin'], 'manual')
        self.assertIsNone(block['settlement']['total'])
        expected = settlement_table_display_rows(block)
        columns = settlement_table_columns(block)
        headers = settlement_table_headers(block)
        self.assertTrue(expected)
        with tempfile.TemporaryDirectory() as directory:
            word_path, excel_path = Path(directory) / 'diagnostic.docx', Path(directory) / 'diagnostic.xlsx'
            export_pile_word(self.project, snapshot, word_path)
            export_pile_excel(self.project, snapshot, excel_path)
            document = Document(word_path)
            table = next(table for table in document.tables if len(table.columns) == len(headers))
            self.assertEqual(tuple(cell.text for cell in table.rows[0].cells), headers)
            self.assertEqual(len(table.rows), len(expected) + 1)
            for row, values in zip(table.rows[1:], expected):
                self.assertEqual(tuple(cell.text for cell in row.cells),
                                 tuple(format_settlement_cell(value, column) for column, value in zip(columns, values)))
            self.assertEqual(document.sections[-1].orientation, WD_ORIENT.LANDSCAPE)
            text = word_text(word_path)
            for expected_text in ('Статус осадки: НЕ РАССЧИТАНА', 'c = L·tg(φср/4)',
                                  'pусл = N/Aусл', 'PDF с. 6', 'Δsᵢ = 0,8·σzp,i ср·hᵢ/Eᵢ', block['reason'],
                                  'Итоговая осадка s: НЕ РАССЧИТАНА; численное значение не назначено'):
                self.assertIn(expected_text, text)
            self.assertNotIn('Расчёт осадки в этот отчёт не входит', text)
            book = load_workbook(excel_path, read_only=True, data_only=True)
            try:
                sheet = book['05 Таблица осадки']
                rows = list(sheet.values)
                index = next(index for index, row in enumerate(rows) if row == headers)
                first, last = rows[index + 2], rows[index + 1 + len(expected)]
                self.assertEqual(first[0], expected[0][0])
                self.assertEqual(first[1:3], (0, 0))
                self.assertEqual(first[6], '—')
                self.assertAlmostEqual(last[1], float(expected[-1][1]))
                self.assertAlmostEqual(first[5], float(expected[0][5]))
                self.assertAlmostEqual(first[8], first[7] / 2)
                self.assertAlmostEqual(first[9], float(expected[0][9]))
                self.assertEqual(sheet.max_column, 10)
                self.assertNotIn('σzy', excel_text(book))
                self.assertEqual(next(row[1] for row in rows if row[0] == 'Осадка s, мм'), '—')
                summary = {row[0].value: row[1].value for row in book['01 Сводка'] if len(row) > 1}
                self.assertEqual(summary['Статус осадки'], 'НЕ РАССЧИТАНА')
                self.assertEqual(summary['Осадка s'], '—')
            finally:
                book.close()

    def test_user_hc_exports_saved_load_stress_increments_without_limit_check(self):
        self.project.calculation_settings['pile_hc_m'] = '1'
        self.fixture.assignment(1200, 100, 30)
        snapshot = self.calculate(3)
        block = snapshot['settlement_table']
        self.assertEqual(block['status'], 'calculated')
        self.assertEqual(Decimal(block['hc_details']['requested_depth']['value']), 1)
        self.assertGreaterEqual(Decimal(block['hc']['value']), 1)
        self.assertEqual(Decimal(block['settlement']['layers'][-1]['z_bottom_m']), Decimal(block['hc']['value']))
        with tempfile.TemporaryDirectory() as directory:
            word_path, excel_path = Path(directory) / 'hc.docx', Path(directory) / 'hc.xlsx'
            export_pile_word(self.project, snapshot, word_path)
            export_pile_excel(self.project, snapshot, excel_path)
            text = word_text(word_path)
            self.assertIn('Статус осадки: РАССЧИТАНА ПО ОБЩЕЙ ТАБЛИЦЕ', text)
            self.assertIn('Δsᵢ = 0,8·σzp,i ср·hᵢ/Eᵢ', text)
            self.assertIn('Сжатие стволов и продавливание свай в эту сумму не входят', text)
            book = load_workbook(excel_path, read_only=True, data_only=True)
            try:
                rows = list(book['05 Таблица осадки'].values)
                total = next(row for row in rows if row[0] == 'Осадка s, мм')
                self.assertAlmostEqual(total[1], float(Decimal(block['settlement']['total']['value']) * 1000))
                self.assertIn('проверка предельной осадки не назначена', total[2])
                index = next(index for index, row in enumerate(rows) if row[:4] == ('Грунт', 'zверх, м', 'zниз, м', 'Δsᵢ, мм'))
                first_delta = Decimal(block['settlement']['layers'][0]['settlement']['value']) * 1000
                self.assertAlmostEqual(rows[index + 1][3], float(first_delta))
            finally:
                book.close()

    def test_small_load_exports_positive_settlement_without_unloading_columns(self):
        self.project.calculation_settings['pile_hc_m'] = '1'
        snapshot = self.calculate(3)
        block = snapshot['settlement_table']
        self.assertEqual(block['status'], 'calculated')
        raw_mm = Decimal(block['settlement']['raw_total']['value']) * 1000
        self.assertGreater(raw_mm, 0)
        self.assertTrue(all(layer['sigma_zy_average'] is None
                            for layer in block['settlement']['layers']))
        self.assertEqual(block['settlement']['total'], block['settlement']['raw_total'])
        with tempfile.TemporaryDirectory() as directory:
            word_path, excel_path = Path(directory) / 'positive.docx', Path(directory) / 'positive.xlsx'
            export_pile_word(self.project, snapshot, word_path)
            export_pile_excel(self.project, snapshot, excel_path)
            text = word_text(word_path)
            self.assertNotIn('Промежуточная сумма ΣΔsᵢ = (', text)
            self.assertNotIn('Значение не принято как итоговая осадка', text)
            self.assertIn('Расчёт по лекции №5, PDF с. 6', text)
            self.assertNotIn('σzy', text)
            self.assertIn('Итоговая осадка s:', text)
            self.assertNotIn('Статус осадки: РАССЧИТАНА ПО ПЗ', text)
            book = load_workbook(excel_path, read_only=True, data_only=True)
            try:
                rows = list(book['05 Таблица осадки'].values)
                self.assertFalse(any(row[0] == 'Промежуточная сумма ΣΔsᵢ, мм' for row in rows))
                self.assertAlmostEqual(next(row[1] for row in rows if row[0] == 'Осадка s, мм'), float(raw_mm))
                self.assertNotIn('σzy', excel_text(book))
                self.assertTrue(any(row[:4] == ('Грунт', 'zверх, м', 'zниз, м', 'Δsᵢ, мм') for row in rows))
            finally:
                book.close()

    def test_legacy_input_modes_cannot_switch_new_reports_from_lecture_formula(self):
        self.project.calculation_settings['pile_hc_m'] = '1'
        expected_total = None
        for legacy_mode in ('none', 'pz'):
            with self.subTest(legacy_mode=legacy_mode):
                self.project.calculation_settings['pile_settlement_stress_mode'] = legacy_mode
                snapshot = self.calculate(3)
                block = snapshot['settlement_table']
                self.assertEqual(block['stress_mode'], MODE_LECTURE)
                self.assertEqual(block['status'], 'calculated')
                total = Decimal(block['settlement']['total']['value'])
                self.assertGreater(total, 0)
                if expected_total is not None:
                    self.assertEqual(total, expected_total)
                expected_total = total
                for layer in block['settlement']['layers']:
                    for field in ('sigma_zy_top', 'sigma_zy_bottom', 'sigma_zy_average', 'stress_difference'):
                        self.assertIsNone(layer[field])
                    sigma_p = Decimal(layer['sigma_zp']['value'])
                    thickness = Decimal(layer['bottom_m']) - Decimal(layer['top_m'])
                    modulus = Quantity.from_dict(layer['modulus']).to('kPa', self.project.unit_conversions).value
                    self.assertEqual(Decimal(layer['settlement']['value']),
                                     Decimal('.8') * sigma_p * thickness / modulus)
                with tempfile.TemporaryDirectory() as directory:
                    word_path, excel_path = Path(directory) / 'lecture.docx', Path(directory) / 'lecture.xlsx'
                    export_pile_word(self.project, snapshot, word_path)
                    export_pile_excel(self.project, snapshot, excel_path)
                    text = word_text(word_path)
                    self.assertIn('Расчёт по лекции №5, PDF с. 6', text)
                    self.assertIn('Δsᵢ = 0,8·σzp,i ср·hᵢ/Eᵢ', text)
                    self.assertNotIn('σzy', text)
                    self.assertNotIn('σzp ср −', text)
                    self.assertNotIn('Промежуточная сумма ΣΔsᵢ = (', text)
                    book = load_workbook(excel_path, read_only=True, data_only=True)
                    try:
                        exported = excel_text(book)
                        self.assertIn('Лекция №5, PDF с. 6', exported)
                        self.assertNotIn('σzy', exported)
                        self.assertNotIn('σzp ср −', exported)
                        sheet = book['05 Таблица осадки']
                        self.assertEqual(sheet.max_column, 10)
                        self.assertAlmostEqual(next(row[1] for row in sheet.values if row[0] == 'Осадка s, мм'),
                                               float(total * 1000))
                    finally:
                        book.close()

    def test_batch_word_restores_portrait_between_settlement_tables(self):
        second = self.add_strip()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'batch.docx'
            export_pile_word(self.project, [self.snapshot, second], path)
            document = Document(path)
            self.assertEqual([section.orientation for section in document.sections],
                             [WD_ORIENT.PORTRAIT, WD_ORIENT.LANDSCAPE, WD_ORIENT.PORTRAIT, WD_ORIENT.LANDSCAPE])

    def test_pashkov_both_variants_export_weights_and_their_own_stress_columns(self):
        p = self.project
        p.name, p.scheme_number = 'Контроль Пашков', 18
        p.selected_soils = [29, 40, 81]
        p.groundwater_m = Decimal('11.6')
        p.calculation_settings.update(water_absent=False, pile_settlement_stress_mode=MODE_LECTURE)
        p.layers = [GeologyLayer('1', 29, Decimal(0), Decimal('4.8')),
                    GeologyLayer('2', 40, Decimal('4.8'), Decimal('11.6')),
                    GeologyLayer('3', 81, Decimal('11.6'), Decimal('21.6'))]
        p.foundations = [FoundationInput(3, FoundationKind.PAD, Quantity.of('3.3', 'm'),
                                        Quantity.of('3.4', 'm'), Quantity.of(2, 'm')),
                         FoundationInput(5, FoundationKind.STRIP, Quantity.of('1.8', 'm'),
                                         Quantity.of(1, 'm'), Quantity.of(2, 'm'))]
        lecture = [self.calculate(n) for n in (3, 5)]
        p.calculation_settings.update(pile_settlement_stress_mode=MODE_MASS,
                                      pile_concrete_unit_weight_kn_m3='25')
        mass = [self.calculate(n) for n in (3, 5)]
        for first, second in zip(lecture, mass):
            self.assertEqual(first['layout'], second['layout'])
            self.assertEqual(first['pile'], second['pile'])
            self.assertEqual(first['loads'], second['loads'])
        weights = mass[1]['settlement_table']['weight_breakdown']
        self.assertEqual(sum(Decimal(x['concrete_weight_kn']) for x in weights['pile_segments']), Decimal('13.5'))
        self.assertEqual(sum(Decimal(x['concrete_weight_kn']) for x in weights['cap_segments']), Decimal('22.5'))
        with tempfile.TemporaryDirectory() as directory:
            for mode, snapshots, column_count in ((MODE_LECTURE, lecture, 10), (MODE_MASS, mass, 13)):
                with self.subTest(mode=mode):
                    p.calculation_settings['pile_settlement_stress_mode'] = mode
                    word_path = Path(directory) / f'{mode}.docx'
                    excel_path = Path(directory) / f'{mode}.xlsx'
                    export_pile_word(p, snapshots, word_path)
                    export_pile_excel(p, snapshots, excel_path)
                    text = word_text(word_path)
                    if mode == MODE_MASS:
                        for expected in ('Сравнительный вариант', 'не полный расчёт по СП 24',
                                         'Gбетона свай с учётом УГВ', 'Gбетона ростверка с учётом УГВ',
                                         'Gзаменённого сваями грунта', 'Gзаменённого ростверком грунта',
                                         'только ΔG, а не полные веса бетона', 'γб,эфф = γб − γw',
                                         'σzy,i = αᵢ·σzg,0', 'σzp − σzy = α·pнетто'):
                            self.assertIn(expected, text)
                        self.assertTrue(any(x['submerged'] for x in mass[0]['settlement_table']['weight_breakdown']['pile_segments']))
                    else:
                        self.assertNotIn('σzy', text)
                        self.assertNotIn('Gбетона свай', text)
                    document = Document(word_path)
                    for snapshot in snapshots:
                        expected_headers = settlement_table_headers(snapshot['settlement_table'])
                        self.assertTrue(any(tuple(c.text for c in table.rows[0].cells) == expected_headers
                                            for table in document.tables))
                    book = load_workbook(excel_path, read_only=True, data_only=True)
                    try:
                        for number, snapshot in zip((3, 5), snapshots):
                            sheet = book[f'Ф{number} 05 Таблица осадки']
                            self.assertEqual(sheet.max_column, column_count)
                            rows = list(sheet.values)
                            self.assertIn(settlement_table_headers(snapshot['settlement_table']), rows)
                            self.assertAlmostEqual(next(row[1] for row in rows if row[0] == 'Осадка s, мм'),
                                                   float(Decimal(snapshot['settlement_table']['settlement']['total']['value']) * 1000))
                            if mode == MODE_MASS:
                                w = snapshot['settlement_table']['weight_breakdown']
                                self.assertAlmostEqual(next(row[1] for row in rows if row[0] == 'Gусл, кН'),
                                                       float(w['total_weight_kn']))
                                cap_weight = sum(Decimal(x['concrete_weight_kn']) for x in w['cap_segments'])
                                self.assertAlmostEqual(next(row[1] for row in rows if row[0] == 'Ростверк: Gбетона с учётом УГВ, кН'),
                                                       float(cap_weight))
                        if mode == MODE_MASS:
                            exported = excel_text(book)
                            self.assertIn('не является полным расчётом по СП 24', exported)
                            self.assertIn('pполное − σzg,0', exported)
                        else:
                            self.assertNotIn('σzy', excel_text(book))
                    finally:
                        book.close()

    def test_mass_export_rejects_missing_weights_and_mismatched_active_mode(self):
        self.project.calculation_settings.update(pile_settlement_stress_mode=MODE_MASS,
                                                  pile_concrete_unit_weight_kn_m3='25')
        snapshot = self.calculate(3)
        with tempfile.TemporaryDirectory() as directory:
            for export in (export_pile_word, export_pile_excel):
                broken = deepcopy(snapshot)
                broken['settlement_table'].pop('weight_breakdown')
                with self.assertRaisesRegex(ReportError, 'разбивка весов'):
                    export(self.project, broken, Path(directory) / 'missing-weights')
                self.project.calculation_settings['pile_settlement_stress_mode'] = MODE_LECTURE
                with self.assertRaisesRegex(ReportError, 'повторно'):
                    export(self.project, snapshot, Path(directory) / 'wrong-mode')
                self.project.calculation_settings['pile_settlement_stress_mode'] = MODE_MASS

    def test_stale_legacy_wrong_kind_empty_and_duplicate_reports_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            original_foundations = deepcopy(self.project.foundations)
            for export in (export_pile_word, export_pile_excel):
                self.project.foundations = deepcopy(original_foundations)
                for invalid in ([], [self.snapshot, self.snapshot]):
                    with self.assertRaises(ReportError):
                        export(self.project, invalid, Path(directory) / 'invalid')
                legacy = deepcopy(self.snapshot)
                legacy.pop('calculation_method')
                legacy.pop('input_hash_kind')
                legacy['input_hash'] = input_fingerprint(self.project)
                with self.assertRaisesRegex(ReportError, 'повторно'):
                    export(self.project, legacy, Path(directory) / 'legacy')
                previous = deepcopy(self.snapshot)
                previous['calculation_method'] = 'pz-assignment-v1'
                with self.assertRaisesRegex(ReportError, 'повторно'):
                    export(self.project, previous, Path(directory) / 'v1')
                old_settlement = deepcopy(self.snapshot)
                old_settlement['settlement_table']['method'] = 'lecture-conditional-no-excavation-full-layers-v3'
                with self.assertRaisesRegex(ReportError, 'повторно'):
                    export(self.project, old_settlement, Path(directory) / 'v3-settlement')
                wrong = deepcopy(self.snapshot)
                wrong['kind'] = 'shallow'
                with self.assertRaisesRegex(ReportError, 'не является'):
                    export(self.project, wrong, Path(directory) / 'wrong')
                wrong_status = deepcopy(self.snapshot)
                wrong_status['calculation_status'] = 'unknown'
                with self.assertRaisesRegex(ReportError, 'статус'):
                    export(self.project, wrong_status, Path(directory) / 'status')
                two_cases = deepcopy(self.snapshot)
                two_cases['loads'].append({**two_cases['loads'][0], 'combination': 2})
                with self.assertRaisesRegex(ReportError, 'первое сочетание'):
                    export(self.project, two_cases, Path(directory) / 'two-cases')
                missing_total = deepcopy(self.snapshot)
                missing_total['settlement_table']['status'] = 'calculated'
                missing_total['settlement_table']['settlement']['total'] = None
                with self.assertRaisesRegex(ReportError, 'Hc или итог'):
                    export(self.project, missing_total, Path(directory) / 'missing-total')
                self.project.foundations[0] = FoundationInput(3, FoundationKind.PAD, Quantity.of(4, 'm'),
                                                               Quantity.of(2, 'm'), Quantity.of(2, 'm'))
                with self.assertRaisesRegex(ReportError, 'повторно'):
                    export(self.project, self.snapshot, Path(directory) / 'stale')

    def test_saved_legacy_modes_require_recalculation_before_export(self):
        with tempfile.TemporaryDirectory() as directory:
            for old_mode in ('none', 'pz'):
                for export in (export_pile_word, export_pile_excel):
                    old_snapshot = deepcopy(self.snapshot)
                    old_snapshot['settlement_table']['stress_mode'] = old_mode
                    with self.assertRaisesRegex(ReportError, 'повторно'):
                        export(self.project, old_snapshot, Path(directory) / 'old-mode')


if __name__ == '__main__':
    unittest.main()
