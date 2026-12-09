"""Связь проекта и расчёта осадки куста без назначенного предела."""

import unittest

from oif.pile_checks import project_pile_settlement
from oif.pile_design import design_pile_group
from tests import test_pile_design


class PileProjectSettlementTests(unittest.TestCase):
    def test_short_geological_profile_is_reported_as_not_calculated(self):
        fixture = test_pile_design.PileDesignTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        snapshot = design_pile_group(fixture.project, fixture.catalog, 3, fixture.loads(1000))
        check = project_pile_settlement(fixture.project, fixture.catalog, snapshot)
        self.assertEqual(check["status"], "not_calculated")
        self.assertIn("16 м", check["reason"])

    def test_project_soils_and_both_second_group_loads_feed_settlement(self):
        fixture = test_pile_design.PileDesignTests()
        fixture.setUp()
        fixture.project.layers[1] = test_pile_design.GeologyLayer("loam", 29, test_pile_design.Decimal(10), test_pile_design.Decimal(50))
        self.addCleanup(fixture.doCleanups)
        snapshot = design_pile_group(fixture.project, fixture.catalog, 3, fixture.loads(1000))
        check = project_pile_settlement(fixture.project, fixture.catalog, snapshot)
        self.assertEqual(check["status"], "not_checked")
        self.assertEqual(len(check["result"]["cases"]), 2)
        self.assertGreater(float(check["result"]["settlement_m"]), 0)
        self.assertEqual(check["result"]["governing_combination"], 1)


if __name__ == "__main__":
    unittest.main()
