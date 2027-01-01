"""The assignment-based PZ sequence and a fixed section during lengthening."""

import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from oif.catalog import Catalog
from oif.domain import FoundationInput, FoundationKind, GeologyLayer, Project
from oif.pile_design import CALCULATION_METHOD, PileGroupSettings, assignment_load_cases, design_pile_group, _evaluate_layout
from oif.piles import PileInputError, driven_hanging_pile_capacity
from oif.seed import install_pilot_catalog
from oif.units import Quantity


class PileDesignTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.catalog = Catalog(Path(directory.name) / 'catalog.sqlite')
        install_pilot_catalog(self.catalog)
        self.project = Project(
            'Куст', scheme_number=99, scheme_variant='even', selected_soils=[67, 29],
            foundations=[FoundationInput(3, FoundationKind.PAD, Quantity.of('3.3','m'),
                                         Quantity.of('3.4','m'), Quantity.of(2,'m'))],
            layers=[GeologyLayer('sand',67,Decimal(0),Decimal(10)),
                    GeologyLayer('loam',29,Decimal(10),Decimal(16))],
            calculation_settings={'pile_side_m':'0.3', 'water_absent':True})
        self.assignment(1000)

    def assignment(self, n, m=0, t=0, combination=None):
        """Store engineering kN inputs as the task's tf values using its factor 10."""
        for case in (combination,) if combination else (1,2):
            key = f'99:even:3:{case}'
            old = self.catalog.get('load', key)
            self.catalog.put('load', key, old['version']+1 if old else 1,
                             {'N':Quantity.of(Decimal(str(n))/10,'tf').as_dict(),
                              'M':Quantity.of(Decimal(str(m))/10,'tf*m').as_dict(),
                              'T':Quantity.of(Decimal(str(t))/10,'tf').as_dict()}, 'assignment fixture')

    def test_assignment_conversion_is_fixed_and_legacy_manual_loads_are_ignored(self):
        self.assignment(2730,182)
        self.project.calculation_settings['pile_design_loads'] = {'1':{'N':'99999','Mx':'900'}}
        self.project.calculation_settings['pile_design_loads_by_foundation'] = {'3':{'1':{'N':'99999'}}}
        cases = assignment_load_cases(self.project,self.catalog,3)
        self.assertNotEqual(self.project.unit_conversions.tf_to_kn, Decimal(10))
        self.assertEqual((cases[0]['N_kn'],cases[0]['M_knm']), (Decimal(2730),Decimal(182)))
        self.assertEqual(cases[0]['source_loads']['N']['value'], '273')
        result = design_pile_group(self.project,self.catalog,3)
        self.assertEqual(Decimal(result['loads'][0]['N_total_kn']),Decimal(2730))
        self.assertEqual(result['calculation_method'],CALCULATION_METHOD)
        self.assertEqual(len(result['loads']),1)

    def test_reference_four_piles_and_moment_equilibrium(self):
        points=[(Decimal(x),Decimal(y)) for x in ('-.5','.5') for y in ('-.5','.5')]
        case={'N_kn':Decimal(2730),'M_knm':Decimal(182),'T_kn':Decimal(50)}
        result=_evaluate_layout(points,[case],Decimal('795.37'))[0]
        self.assertEqual(result['max_N_kn'],Decimal('773.5'))
        self.assertEqual(result['min_N_kn'],Decimal('591.5'))
        self.assertEqual(sum(f['N_kn'] for f in result['pile_forces']),Decimal(2730))
        self.assertEqual(sum(f['N_kn']*y for (x,y),f in zip(points,result['pile_forces'])),Decimal(182))

    def test_reference_preliminary_count_precedes_final_axial_check(self):
        self.assignment(2730,182)
        capacity=replace(driven_hanging_pile_capacity(self.project,self.catalog,3),capacity_kn=Decimal('1113.52'))
        with patch('oif.pile_design.driven_hanging_pile_capacity',return_value=capacity):
            result=design_pile_group(self.project,self.catalog,3)
        self.assertEqual(result['preliminary_pile_count'],3)
        self.assertEqual(len(result['layout']),4)
        self.assertTrue(all(t['count']>=3 for t in result['iterations'][0]['layout_trials']))
        self.assertEqual(Decimal(result['loads'][0]['max_N_kn']),Decimal('773.5'))

    def test_reference_five_piles_rounded_up_to_supported_six_pile_plan(self):
        self.assignment(3200)
        capacity=replace(driven_hanging_pile_capacity(self.project,self.catalog,3),capacity_kn=Decimal('841.43'))
        with patch('oif.pile_design.driven_hanging_pile_capacity',return_value=capacity):
            result=design_pile_group(self.project,self.catalog,3)
        self.assertEqual(result['preliminary_pile_count'],5)
        self.assertEqual(len(result['layout']),6)
        self.assertTrue(all(t['count']==6 for t in result['iterations'][0]['layout_trials']))
        self.assertTrue(result['loads'][0]['axial_ok'])

    def test_lengthening_rechecks_tip_soil_and_keeps_section(self):
        self.assignment(3500)
        result=design_pile_group(self.project,self.catalog,3)
        self.assertEqual(result['pile']['length_m'],'8')
        self.assertEqual(result['pile']['tip_soil_number'],29)
        self.assertEqual(result['pile']['tip_embedment_m'],'0')
        self.assertEqual(result['pile']['area_m2'],'0.09')
        self.assertEqual({row['side_m'] for row in result['iterations']},{'0.3'})
        self.assertEqual(result['iterations'][0]['preliminary_pile_count'],7)
        self.assertEqual(result['iterations'][0]['layout_trials'],[])
        self.assertEqual(result['iterations'][2]['status'],'selected')
        self.assertEqual(result['cap'],{'width_m':'3.3','length_m':'3.4','thickness_m':'0.5','depth_m':'2'})
        self.assertLessEqual(len(result['layout']),6)

    def test_weights_and_shear_do_not_change_axial_results(self):
        self.assignment(1000,100)
        first=design_pile_group(self.project,self.catalog,3)
        self.assignment(1000,100,900)
        self.project.calculation_settings.update({'pile_cap_unit_weight_kn_m3':'999',
                                                 'pile_cap_weight_factor_i':'50',
                                                 'pile_self_weight_factor_i':'50',
                                                 'pile_backfill_weight_factor_i':'50'})
        second=design_pile_group(self.project,self.catalog,3)
        self.assertEqual(first['layout'],second['layout'])
        self.assertEqual(first['loads'][0]['pile_forces'],second['loads'][0]['pile_forces'])
        self.assertEqual(second['loads'][0]['N_total_kn'],'1000')
        self.assertEqual(second['loads'][0]['M_base_knm'],'100')
        self.assertNotIn('self_weight_design_kn',second['pile'])
        self.assertNotIn('settlement',second['checks'])

    def test_missing_unused_shear_does_not_block_assignment_calculation(self):
        first=design_pile_group(self.project,self.catalog,3)
        for case in (1,2):
            key=f'99:even:3:{case}'
            old=self.catalog.get('load',key)
            self.catalog.put('load',key,old['version']+1,{**old['data'],'T':None},'assignment fixture')
        second=design_pile_group(self.project,self.catalog,3)
        self.assertIsNone(second['loads'][0]['T_kn'])
        self.assertIsNone(second['loads'][0]['source_loads']['T'])
        self.assertEqual(first['loads'][0]['pile_forces'],second['loads'][0]['pile_forces'])

    def test_second_combination_does_not_change_the_pz_result(self):
        self.assignment(1000)
        self.assignment(90000,55000,combination=2)
        capacity=replace(driven_hanging_pile_capacity(self.project,self.catalog,3),capacity_kn=Decimal(630))
        with patch('oif.pile_design.driven_hanging_pile_capacity',return_value=capacity):
            result=design_pile_group(self.project,self.catalog,3)
        self.assertEqual(len(result['layout']),4)
        self.assertEqual([x['combination']for x in result['loads']],[1])
        self.assertTrue(all(case['axial_ok'] for case in result['loads']))

    def test_spacing_fixed_pz_factors_and_missing_assignment(self):
        with self.assertRaisesRegex(PileInputError,'3 сторон'):
            design_pile_group(self.project,self.catalog,3,PileGroupSettings(spacing_m=Decimal('.8')))
        with self.assertRaisesRegex(PileInputError,'γn=1'):
            design_pile_group(self.project,self.catalog,3,PileGroupSettings(gamma_n=Decimal('1.1')))
        self.project.scheme_number=98
        with self.assertRaisesRegex(PileInputError,'Нет нагрузки задания'):
            design_pile_group(self.project,self.catalog,3)

    def test_unsupported_models_and_six_pile_limit_are_explicit(self):
        for settings in (PileGroupSettings(pile_type='bored'),PileGroupSettings(capacity_method='cpt')):
            with self.assertRaises(PileInputError):
                design_pile_group(self.project,self.catalog,3,settings)
        self.assignment(10000)
        with self.assertRaisesRegex(PileInputError,'не более 6'):
            design_pile_group(self.project,self.catalog,3)

    def test_strip_vertical_result_keeps_the_unresolved_moment(self):
        self.assignment(100,20)
        self.project.foundations=[FoundationInput(3,FoundationKind.STRIP,Quantity.of('1.8','m'),Quantity.of(1,'m'),Quantity.of(2,'m'))]
        result=design_pile_group(self.project,self.catalog,3)
        self.assertEqual(len(result['layout']),1)
        self.assertEqual(result['pile']['length_m'],'6')
        self.assertEqual(result['calculation_status'],'partial')
        self.assertEqual(result['loads'][0]['M_knm'],'20')
        self.assertEqual(result['loads'][0]['pile_forces'][0]['N_kn'],'100')
        self.assertEqual(result['checks']['moment']['status'],'not_calculated')
        self.assertTrue(result['loads'][0]['axial_ok'])
        self.assignment(100)
        complete=design_pile_group(self.project,self.catalog,3)
        self.assertEqual(complete['calculation_status'],'complete')
        self.assertNotIn('moment',complete['checks'])
        self.assignment(2000)
        incomplete=design_pile_group(self.project,self.catalog,3)
        self.assertEqual(incomplete['calculation_status'],'partial')
        self.assertEqual(incomplete['checks']['axial']['status'],'fail')
        self.assertIn('layout',incomplete['checks'])
        self.assertNotIn('moment',incomplete['checks'])

    def test_pashkov_first_combination_matches_the_independent_pz_calculation(self):
        self.project.scheme_number=18
        self.project.layers=[GeologyLayer('loam29',29,Decimal(0),Decimal('4.8')),
                             GeologyLayer('loam40',40,Decimal('4.8'),Decimal('11.6')),
                             GeologyLayer('sand81',81,Decimal('11.6'),Decimal('21.6'))]
        self.project.selected_soils=[29,40,81]
        result=design_pile_group(self.project,self.catalog,3)
        self.assertEqual(result['pile']['length_m'],'14')
        self.assertEqual(len(result['layout']),6)
        self.assertEqual(result['preliminary_pile_count'],4)
        self.assertAlmostEqual(Decimal(result['Fd_kn']),Decimal('811.34016'),places=12)
        self.assertAlmostEqual(Decimal(result['loads'][0]['max_N_kn']),Decimal(3295)/6,places=12)
        self.assertAlmostEqual(Decimal(result['loads'][0]['min_N_kn']),Decimal(1405)/6,places=12)
        self.assertEqual(result['loads'][0]['sum_y2_m2'],'4')
        self.assertEqual({row['side_m']for row in result['iterations']},{'0.3'})
        self.assertEqual(result['iterations'][4]['length_m'],'10')
        self.assertEqual(result['iterations'][4]['tip_soil_number'],81)
        self.assertEqual(result['iterations'][-2]['length_m'],'13')
        self.assertEqual(result['iterations'][-2]['status'],'rejected')
        self.assertEqual([x['count']for x in result['iterations'][-1]['layout_trials']],[4,6])
        points=result['layout'];forces=result['loads'][0]['pile_forces']
        self.assertAlmostEqual(sum(Decimal(f['N_kn'])*Decimal(p['y_m'])for p,f in zip(points,forces)),Decimal(630),places=12)


if __name__=='__main__':
    unittest.main()
