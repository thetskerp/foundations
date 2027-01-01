"""The dormant settlement helper handles explicit legacy inputs only."""

import unittest
from decimal import Decimal

from oif.pile_checks import project_pile_settlement
from oif.pile_design import design_pile_group
from tests import test_pile_design


class PileProjectSettlementTests(unittest.TestCase):
    def setUp(self):
        self.fixture=test_pile_design.PileDesignTests();self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    @staticmethod
    def legacy_snapshot():
        return {
            'cap':{'width_m':'3.3','length_m':'3.4','depth_m':'2',
                   'weight_kn':'154.275','weight_factor_i':'1.1',
                   'backfill_weight_kn':'356.5','backfill_weight_factor_i':'1.15'},
            'pile':{'side_m':'0.3','length_m':'6','self_weight_design_kn':'14.85','self_weight_factor_i':'1.1'},
            'layout':[{'x_m':x,'y_m':y} for x in ('-.5','.5') for y in ('-.5','.5')],
            'loads':[{'combination':case,'N_II_kn':'1000'} for case in (1,2)]}

    def test_short_legacy_profile_is_not_calculated(self):
        f=self.fixture
        check=project_pile_settlement(f.project,f.catalog,self.legacy_snapshot())
        self.assertEqual(check['status'],'not_calculated')
        self.assertIn('16 м',check['reason'])

    def test_legacy_second_group_inputs_still_have_two_cases(self):
        f=self.fixture
        f.project.layers[1]=test_pile_design.GeologyLayer('loam',29,Decimal(10),Decimal(50))
        check=project_pile_settlement(f.project,f.catalog,self.legacy_snapshot())
        self.assertEqual(check['status'],'not_checked')
        self.assertEqual(len(check['result']['cases']),2)
        self.assertGreater(float(check['result']['settlement_m']),0)

    def test_pz_snapshot_cannot_launch_second_group_calculation(self):
        f=self.fixture
        snapshot=design_pile_group(f.project,f.catalog,3)
        self.assertNotIn('settlement',snapshot['checks'])
        check=project_pile_settlement(f.project,f.catalog,snapshot)
        self.assertEqual(check['status'],'not_calculated')
        self.assertIn('исключён',check['reason'])
        self.assertNotIn('result',check)

    def test_pz_method_family_never_falls_through_to_legacy_weights(self):
        for method in ('pz-assignment-v1', 'pz-assignment-v2', 'pz-assignment-v3'):
            with self.subTest(method=method):
                check=project_pile_settlement(self.fixture.project,self.fixture.catalog,
                                              {'calculation_method':method})
                self.assertEqual(check['status'],'not_calculated')
                self.assertIn('исключён',check['reason'])


if __name__=='__main__':
    unittest.main()
