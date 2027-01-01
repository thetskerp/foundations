"""The report table uses boundary values without changing saved settlement."""

from copy import deepcopy
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from docx import Document
from openpyxl import load_workbook

from oif.catalog import Catalog
from oif.domain import FoundationInput, FoundationKind, GeologyLayer, Project
from oif.project_io import input_fingerprint
from oif.pz_settlement import MODE_LECTURE, MODE_MASS
from oif.reports.common import ReportError
from oif.reports.excel import export_excel
from oif.reports.word import export_word
from oif.seed import install_pilot_catalog
from oif.settlement_table import (
    SETTLEMENT_TABLE_HEADERS, SETTLEMENT_TABLE_WORD_WIDTHS, SettlementTableError, format_settlement_cell,
    settlement_table_rows, settlement_table_columns, settlement_table_headers,
    settlement_table_word_widths, settlement_table_display_rows,
)
from oif.shallow import ShallowFoundationCalculator, ShallowOptions
from oif.units import Quantity


class SettlementTableTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.catalog = Catalog(self.directory / 'catalog.sqlite')
        install_pilot_catalog(self.catalog)
        self.project = Project(
            'Граница ИГЭ', scheme_number=18, scheme_variant='even', selected_soils=[29, 67],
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
        result = ShallowFoundationCalculator(self.catalog).calculate(self.project, 3, options)
        self.snapshot = result.as_snapshot()
        self.snapshot['input_hash'] = input_fingerprint(self.project)
        self.project.calculation_snapshot = self.snapshot

    def test_initial_boundary_and_layer_averages_are_not_midpoint_values(self):
        original = deepcopy(self.snapshot)
        rows = settlement_table_rows(self.snapshot)
        layers = self.snapshot['settlement']['layers']
        self.assertEqual(len(rows), len(layers) + 1)
        self.assertTrue(all(len(row) == 13 for row in rows))
        self.assertEqual(rows[0][1:5], (Decimal(0), Decimal(0), Decimal(0), Decimal(1)))
        self.assertEqual(rows[0][6], None)
        self.assertEqual(rows[0][8:10], (None, None))
        self.assertEqual(rows[0][11], rows[0][10] / 2)
        self.assertEqual(rows[0][12], Decimal(10))
        for row, layer in zip(rows[1:], layers):
            self.assertEqual(row[1], Decimal(layer['z_bottom_m']))
            self.assertEqual(row[3], Decimal(layer['xi_bottom']))
            self.assertEqual(row[4], Decimal(layer['alpha_bottom']))
            self.assertEqual(row[5], Decimal(layer['sigma_zp_bottom']['value']))
            self.assertEqual(row[6], Decimal(layer['sigma_zp']['value']))
            self.assertEqual(row[9], Decimal(layer['stress_difference']['value']))
            self.assertEqual(row[11], row[10] / 2)
        self.assertEqual(SETTLEMENT_TABLE_HEADERS[-3:], ('σzg,i, кПа', '0,5·σzg,i, кПа', 'Eᵢ, МПа'))
        self.assertNotEqual(rows[1][4], Decimal(layers[0]['alpha']))
        self.assertEqual(self.snapshot, original)

    def test_geology_boundary_keeps_the_modulus_of_the_layer_above(self):
        rows = settlement_table_rows(self.snapshot)
        boundary = next(i for i, row in enumerate(rows) if row[1] == Decimal(1))
        self.assertEqual(rows[boundary][0], 'ИГЭ-29')
        self.assertEqual(rows[boundary][12], Decimal(10))
        self.assertEqual(rows[boundary + 1][0], 'ИГЭ-67')
        self.assertNotEqual(rows[boundary + 1][12], rows[boundary][12])
        final_layer = self.snapshot['settlement']['layers'][-1]
        self.assertEqual(rows[-1][1], Decimal(self.snapshot['hc']['depth']['value']))
        self.assertEqual(rows[-1][2], Decimal(final_layer['bottom_m']) - Decimal(final_layer['top_m']))

    def test_shallow_display_helpers_preserve_the_full_table(self):
        self.assertEqual(settlement_table_columns(self.snapshot), tuple(range(13)))
        self.assertEqual(settlement_table_headers(self.snapshot), SETTLEMENT_TABLE_HEADERS)
        self.assertEqual(settlement_table_word_widths(self.snapshot), SETTLEMENT_TABLE_WORD_WIDTHS)
        self.assertEqual(settlement_table_display_rows(self.snapshot), settlement_table_rows(self.snapshot))

    def test_comparative_mass_display_has_all_thirteen_columns(self):
        mass = deepcopy(self.snapshot)
        mass['stress_mode'] = MODE_MASS
        self.assertEqual(settlement_table_columns(mass), tuple(range(13)))
        self.assertEqual(settlement_table_headers(mass), SETTLEMENT_TABLE_HEADERS)
        self.assertEqual(settlement_table_word_widths(mass), SETTLEMENT_TABLE_WORD_WIDTHS)
        self.assertEqual(settlement_table_display_rows(mass), settlement_table_rows(mass))

    def test_lecture5_display_omits_unloading_columns_and_preserves_raw_indices(self):
        lecture = deepcopy(self.snapshot)
        lecture['stress_mode'] = MODE_LECTURE
        for layer in lecture['settlement']['layers']:
            for name in ('sigma_zy_top', 'sigma_zy_bottom', 'sigma_zy_average', 'stress_difference'):
                layer[name] = None
        original = deepcopy(lecture)
        raw = settlement_table_rows(lecture)
        columns = settlement_table_columns(lecture)
        display = settlement_table_display_rows(lecture)
        self.assertEqual(columns, (0, 1, 2, 3, 4, 5, 6, 10, 11, 12))
        self.assertTrue(all(len(row) == 13 and row[7:10] == (None, None, None) for row in raw))
        self.assertTrue(all(len(row) == 10 for row in display))
        for row, source in zip(display, raw):
            self.assertEqual(row[:7], source[:7])
            self.assertEqual(row[-3:], source[10:13])
        headers = settlement_table_headers(lecture)
        self.assertEqual(len(headers), 10)
        self.assertEqual(headers[-3:], ('σzg,i, кПа', '0,5·σzg,i, кПа', 'Eᵢ, МПа'))
        self.assertTrue(all('σzy' not in header for header in headers))
        self.assertEqual(settlement_table_word_widths(lecture),
                         tuple(SETTLEMENT_TABLE_WORD_WIDTHS[index] for index in columns))
        self.assertEqual(lecture, original)
        self.assertEqual(settlement_table_display_rows({'stress_mode': MODE_LECTURE}), [])

    def test_absent_optional_stresses_are_missing_and_legacy_boundaries_require_recalculation(self):
        changed = deepcopy(self.snapshot)
        for layer in changed['settlement']['layers']:
            for key in ('sigma_zy_top', 'sigma_zy_bottom', 'sigma_zy_average',
                        'stress_difference', 'sigma_zg_top', 'sigma_zg_bottom'):
                layer[key] = None
        self.assertEqual(settlement_table_rows(changed)[1][7:12], (None, None, None, None, None))
        self.assertEqual(format_settlement_cell(None, 7), '—')
        self.assertEqual(format_settlement_cell(Decimal(0), 7), '0,00')
        del changed['settlement']['layers'][0]['xi_bottom']
        with self.assertRaisesRegex(SettlementTableError, 'повторно'):
            settlement_table_rows(changed)
        self.assertEqual(settlement_table_rows({'settlement': None}), [])
        self.project.calculation_snapshot = changed
        for export, suffix in ((export_excel, 'xlsx'), (export_word, 'docx')):
            path = self.directory / f'legacy.{suffix}'
            with self.assertRaisesRegex(ReportError, 'повторно'):
                export(self.project, path)
            self.assertFalse(path.exists())

    def test_excel_and_word_present_the_same_thirteen_cells_and_keep_settlement_total(self):
        path = self.directory / 'report.xlsx'
        docx = self.directory / 'report.docx'
        export_excel(self.project, path)
        export_word(self.project, docx)
        expected = settlement_table_rows(self.snapshot)
        book = load_workbook(path, read_only=True, data_only=True)
        try:
            sheet = book['05 Осадка']
            sheet_text = '\n'.join(str(cell.value) for row in sheet for cell in row if cell.value is not None)
            self.assertIn('σzp(z) = α(z)·p', sheet_text)
            self.assertIn('σzy(z) = α(z)·σzg(z)', sheet_text)
            self.assertIn('Δsᵢ = 0,8·(σzp,i ср − σzy,i ср)·hᵢ/Eᵢ', sheet_text)
            self.assertIn('p0 = p − σzg,0; в σzp не используется', sheet_text)
            self.assertNotIn('приведена для сопоставления', sheet_text)
            header = next(row for row in sheet if row[1].value == 'Вид грунта')
            row_number = header[1].row
            self.assertEqual(tuple(cell.value for cell in header[1:14]), SETTLEMENT_TABLE_HEADERS)
            self.assertEqual(sheet.max_column, 14)
            for i, expected_row in enumerate(expected):
                values = [sheet.cell(row_number + 2 + i, col).value for col in range(2, 15)]
                for value, reference in zip(values, expected_row):
                    if isinstance(reference, Decimal):
                        self.assertAlmostEqual(value, float(reference), places=11)
                    else:
                        self.assertEqual(value, '—' if reference is None else reference)
            total_row = next(row for row in sheet if row[1].value == 'Итого осадка Σ Δsi')
            self.assertAlmostEqual(total_row[4].value,
                                   float(self.snapshot['settlement']['total']['value']) * 1000)
        finally:
            book.close()
        document = Document(docx)
        document_text = '\n'.join(paragraph.text for paragraph in document.paragraphs)
        self.assertIn('σzp(z) = α(z)·p', document_text)
        self.assertIn('σzy(z) = α(z)·σzg(z)', document_text)
        self.assertIn('Δsᵢ = 0,8·(σzp,i ср − σzy,i ср)·hᵢ/Eᵢ', document_text)
        self.assertIn('приведено справочно; в σzp оно не используется', document_text)
        self.assertNotIn('показана в таблице для сопоставления', document_text)
        table = next(t for t in document.tables if len(t.columns) == len(SETTLEMENT_TABLE_HEADERS))
        self.assertEqual(tuple(c.text for c in table.rows[0].cells), SETTLEMENT_TABLE_HEADERS)
        for table_row, expected_row in zip(table.rows[1:], expected):
            self.assertEqual([c.text for c in table_row.cells],
                             [format_settlement_cell(v, c) for c, v in enumerate(expected_row)])
        self.assertTrue(any(section.page_width > section.page_height for section in document.sections))

    def test_negative_excel_sum_exports_without_an_accepted_settlement(self):
        project = deepcopy(self.project)
        project.selected_soils = [29]
        project.foundations = [FoundationInput(5, FoundationKind.PAD, Quantity.of(3, 'm'),
                                               Quantity.of(3, 'm'), Quantity.of(2, 'm'))]
        project.layers = [GeologyLayer('loam', 29, Decimal(0), Decimal(20))]
        options = ShallowOptions(
            combination=1, rigid_scheme=False, length_height_ratio=None,
            sand_moisture=None, loose_sand=False, strength_from_tests=True,
            moment_at_base=Quantity.of(2, 'tf*m'), moment_basis='Момент задания',
            foundation_unit_weight=Quantity.of(20, 'kN/m3'),
            gamma_below_base=Quantity.of(20, 'kN/m3'), groundwater_absent=True,
            submerged_gamma_by_soil={}, hc_step_fraction=Decimal('.2'))
        snapshot = ShallowFoundationCalculator(self.catalog).calculate(project, 5, options).as_snapshot()
        snapshot['input_hash'] = input_fingerprint(project)
        project.calculation_snapshot = snapshot
        settlement = snapshot['settlement']
        self.assertEqual(settlement['status'], 'not_calculated')
        self.assertIsNone(settlement['total'])
        raw_total = Decimal(settlement['raw_total']['value'])
        self.assertLess(raw_total, 0)
        self.assertGreater(len(settlement_table_rows(snapshot)), 1)
        path, docx = self.directory / 'negative.xlsx', self.directory / 'negative.docx'
        export_excel(project, path)
        export_word(project, docx)
        book = load_workbook(path, data_only=True)
        try:
            result = book['01 Результат']
            card = next(cell for row in result for cell in row if cell.value == 'Осадка s, мм')
            self.assertEqual(result.cell(card.row + 1, card.column).value, '—')
            self.assertEqual(result.cell(card.row + 1, card.column).fill.fgColor.rgb, '00FFF2CC')
            sheet = book['05 Осадка']
            total_row = next(row for row in sheet if row[1].value == 'Итого осадка Σ Δsi')
            self.assertEqual(total_row[4].value, '—')
            raw_row = next(row for row in sheet if str(row[1].value).startswith('Алгебраическая сумма'))
            self.assertAlmostEqual(raw_row[4].value, float(raw_total) * 1000)
            sheet_text = '\n'.join(str(cell.value) for row in sheet for cell in row if cell.value is not None)
            self.assertIn(settlement['reason'], sheet_text)
            self.assertIn('не принята как осадка', sheet_text)
        finally:
            book.close()
        document = Document(docx)
        paragraphs = '\n'.join(paragraph.text for paragraph in document.paragraphs)
        self.assertIn('Алгебраическая сумма ΣΔsᵢ:', paragraphs)
        self.assertIn('Значение не принято как итоговая осадка', paragraphs)
        self.assertIn(settlement['reason'], paragraphs)
        self.assertIn('Итого осадка: —', paragraphs)
        result_row = next(row for table in document.tables for row in table.rows
                          if row.cells[0].text == 'Осадка (s)')
        self.assertEqual(result_row.cells[1].text, '—')
        table = next(table for table in document.tables if len(table.columns) == len(SETTLEMENT_TABLE_HEADERS))
        self.assertEqual(len(table.rows), len(settlement_table_rows(snapshot)) + 1)


if __name__ == '__main__':
    unittest.main()
