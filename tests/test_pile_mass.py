"""Independent volume/weight cases for the comparative mass calculation."""

from copy import deepcopy
from decimal import Decimal as D
import unittest

from oif.hc import StressLayer
from oif.pile_mass import build_weight_breakdown, concrete_unit_weight
from oif.units import Quantity, UnitConversions


class PileMassTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = {
            'cap': {'depth_m': '2', 'width_m': '2', 'length_m': '1', 'thickness_m': '.5'},
            'pile': {'side_m': '.3', 'length_m': '6', 'tip_depth_m': '8'},
            'loads': [{'N_kn': '100'}],
            'layout': [{'x_m': '-.5', 'y_m': '0'}, {'x_m': '.5', 'y_m': '0'}],
        }
        self.layers = [StressLayer(1, D(0), D(10), Quantity.of(20, 'kN/m3'), Quantity.of(10, 'kN/m3'))]
        self.conversions = UnitConversions(gravity_m_s2=D(10))

    def build(self, *, groundwater=None, concrete=D(25)):
        return build_weight_breakdown(self.snapshot, area_m2=D(4), layers=self.layers,
                                      groundwater_m=groundwater, concrete_unit_weight_kn_m3=concrete,
                                      conversions=self.conversions)

    def test_soil_counted_once_and_concrete_is_only_the_replacement_difference(self):
        original = deepcopy(self.snapshot)
        w = self.build()
        self.assertEqual(D(w['soil_weight_kn']), D(640))  # 4*8*20.
        self.assertEqual(D(w['pile_replacement_kn']), D('5.4'))  # 2*.3²*6*(25-20).
        self.assertEqual(D(w['cap_replacement_kn']), D(5))  # 2*1*.5*(25-20).
        self.assertEqual(D(w['total_weight_kn']), D('650.4'))
        self.assertEqual(D(w['full_pressure_kpa']), D('187.6'))  # (100+650.4)/4.
        self.assertEqual(D(w['net_pressure_kpa']), D('27.6'))
        self.assertEqual(w['pile_segments'][0]['count'], 2)
        self.assertEqual(D(w['pile_segments'][0]['area_m2']), D('.18'))
        self.assertEqual(self.snapshot, original)

    def test_groundwater_splits_soil_and_pile_and_is_subtracted_once(self):
        dry, wet = self.build(), self.build(groundwater=D(5))
        self.assertEqual(D(wet['water_unit_weight_kn_m3']), D(10))
        self.assertEqual(D(wet['soil_weight_kn']), D(520))  # 4*(5*20+3*10).
        self.assertEqual(D(wet['total_weight_kn']), D('530.4'))
        self.assertEqual(wet['net_pressure_kpa'], dry['net_pressure_kpa'])
        self.assertEqual([(r['top_m'], r['bottom_m'], r['submerged']) for r in wet['pile_segments']],
                         [('2', '5', False), ('5', '8', True)])
        self.assertEqual(D(wet['pile_segments'][1]['concrete_gamma_kn_m3']), D(15))

    def test_layer_boundaries_and_water_are_both_preserved(self):
        self.layers = [StressLayer(1, D(0), D(3), Quantity.of(18, 'kN/m3'), Quantity.of(8, 'kN/m3')),
                       StressLayer(2, D(3), D(10), Quantity.of(22, 'kN/m3'), Quantity.of(12, 'kN/m3'))]
        w = self.build(groundwater=D(4))
        self.assertEqual(D(w['sigma_zg_base_kpa']), D(124))  # 3*18+1*22+4*12.
        self.assertEqual(D(w['soil_weight_kn']), D(496))
        self.assertEqual(D(w['pile_replacement_kn']), D('3.96'))  # .18*(1*7+1*3+4*3).
        self.assertEqual(D(w['cap_replacement_kn']), D(7))
        self.assertEqual(D(w['net_pressure_kpa']), D('27.74'))
        self.assertEqual([D(row['bottom_m']) for row in w['pile_segments']], [D(3), D(4), D(8)])
        for component, field, expected in (
            ('soil_segments', 'soil_weight_kn', 'soil_weight_kn'),
            ('pile_segments', 'replacement_kn', 'pile_replacement_kn'),
            ('cap_segments', 'replacement_kn', 'cap_replacement_kn')):
            self.assertEqual(sum(D(row[field]) for row in w[component]), D(w[expected]))

    def test_water_inside_cap_splits_cap_without_overlapping_pile_volume(self):
        w = self.build(groundwater=D('1.75'))
        cap = w['cap_segments']
        self.assertEqual([(D(r['top_m']), D(r['bottom_m'])) for r in cap],
                         [(D('1.5'), D('1.75')), (D('1.75'), D(2))])
        self.assertEqual(D(cap[-1]['bottom_m']), D(w['pile_segments'][0]['top_m']))
        self.assertEqual(D(w['cap_replacement_kn']), D(5))

    def test_equal_soil_and_concrete_weights_have_no_replacement_addition(self):
        for water in (None, D(5)):
            w = self.build(groundwater=water, concrete=D(20))
            self.assertEqual(D(w['pile_replacement_kn']), 0)
            self.assertEqual(D(w['cap_replacement_kn']), 0)
            self.assertEqual(D(w['total_weight_kn']), D(w['soil_weight_kn']))
            self.assertEqual(D(w['net_pressure_kpa']), D(25))  # Only N/A remains.

    def test_duplicate_piles_and_overlapping_geology_are_rejected(self):
        self.snapshot['layout'].append(deepcopy(self.snapshot['layout'][0]))
        with self.assertRaisesRegex(ValueError, 'неповторяющиеся'):
            self.build()
        self.snapshot['layout'].pop()
        self.layers.append(self.layers[0])
        with self.assertRaisesRegex(ValueError, 'без наложений'):
            self.build()

    def test_concrete_setting_is_positive_finite_and_uses_project_water_conversion(self):
        self.assertEqual(concrete_unit_weight({}), D(25))
        self.assertEqual(concrete_unit_weight({'pile_concrete_unit_weight_kn_m3': '24,5'}), D('24.5'))
        for value in ('0', '-1', 'NaN', 'Infinity', '', None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                concrete_unit_weight({'pile_concrete_unit_weight_kn_m3': value})
        self.conversions = UnitConversions(gravity_m_s2=D(9), g_cm3_to_kg_m3=D(1100))
        self.assertEqual(D(self.build(groundwater=D(5))['water_unit_weight_kn_m3']), D('9.9'))


if __name__ == '__main__':
    unittest.main()
