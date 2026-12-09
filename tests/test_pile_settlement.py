"""Проверки геометрии приложения Е и явных границ расчёта осадки куста."""

import json
import unittest
from decimal import Decimal as D

from oif.pile_settlement import (
    PileSettlementInputError,
    PileSettlementSoilLayer,
    calculate_pile_group_settlement,
)


SOIL = PileSettlementSoilLayer(1, D(0), D(40), D(30), D(20000), D(18))
GRID = [(D(0), D(0)), (D(2), D(0)), (D(0), D(2)), (D(2), D(2))]


def calculation(**changes):
    values = {
        "pile_positions_m": GRID,
        "pile_side_m": D("0.3"),
        "pile_length_m": D(6),
        "cap_base_depth_m": D(1),
        "soils": [SOIL],
        "external_load_ii_kn": D(3000),
        "equivalent_soil_weight_ii_kn": D(100),
        "resistance_ii_kpa": D(500),
        "excavation_width_m": D(3),
        "excavation_length_m": D(3),
        "excavation_depth_m": D(1),
    }
    values.update(changes)
    return calculate_pile_group_settlement(**values)


class PileGroupSettlementTests(unittest.TestCase):
    def test_appendix_e_geometry_and_layer_summation(self):
        result = calculation()
        self.assertAlmostEqual(float(result.spread_each_side_m), 6 * 0.13165249758739583)
        self.assertAlmostEqual(float(result.equivalent_width_m), 2 + 0.3 + 2 * 6 * 0.13165249758739583)
        self.assertEqual(result.pile_tip_depth_m, D(7))
        self.assertAlmostEqual(float(result.external_pressure_ii_kpa), 3000 / float(result.equivalent_area_m2))
        self.assertEqual(result.excavated_stress_0_kpa, D(18))
        self.assertTrue(result.resistance_ok)
        self.assertGreater(result.settlement_m, 0)
        self.assertGreater(result.compression_depth_m, D("2.011"))
        self.assertAlmostEqual(float(result.compression_boundary_stress_kpa), 10.0, places=10)
        self.assertEqual(sum(row["settlement_m"] for row in result.elementary_layers), result.settlement_m)
        self.assertTrue(all(row["sigma_zy_kpa"] > 0 for row in result.elementary_layers))
        self.assertTrue(all(row["net_stress_kpa"] < row["sigma_zp_kpa"] for row in result.elementary_layers))
        json.dumps(result.as_dict())

    def test_phi_is_weighted_only_over_embedded_pile_length(self):
        soils = [
            PileSettlementSoilLayer(1, D(0), D(4), D(20), D(20000), D(18)),
            PileSettlementSoilLayer(2, D(4), D(40), D(40), D(20000), D(18)),
        ]
        result = calculation(soils=soils)
        self.assertEqual(result.phi_ii_mean_deg, D(30))

    def test_rejects_non_rectangular_layout_and_more_than_six_piles(self):
        with self.assertRaisesRegex(PileSettlementInputError, "прямоугольной сетки"):
            calculation(pile_positions_m=GRID + [(D(1), D(1))])
        with self.assertRaisesRegex(PileSettlementInputError, "2–6"):
            calculation(pile_positions_m=GRID + [(D(4), D(0)), (D(4), D(2)), (D(6), D(0))])

    def test_six_piles_and_length_limit(self):
        six = GRID + [(D(4), D(0)), (D(4), D(2))]
        result = calculation(pile_positions_m=six, pile_length_m=D(12),
                             excavation_width_m=D(6), excavation_length_m=D(6),
                             external_load_ii_kn=D(12000))
        self.assertEqual(result.pile_count, 6)
        self.assertEqual(result.pile_tip_depth_m, D(13))
        with self.assertRaisesRegex(PileSettlementInputError, "ξ вне таблицы 5.8"):
            calculation(pile_positions_m=six, pile_length_m=D(12),
                        excavation_width_m=D(4), excavation_length_m=D(5),
                        external_load_ii_kn=D(12000))
        with self.assertRaisesRegex(PileSettlementInputError, "≤12"):
            calculation(pile_positions_m=six, pile_length_m=D(13))

    def test_rejects_missing_geology_and_reports_pressure_above_resistance(self):
        shallow = PileSettlementSoilLayer(1, D(0), D(7), D(30), D(20000), D(18))
        with self.assertRaisesRegex(PileSettlementInputError, "ниже острия"):
            calculation(soils=[shallow])
        self.assertFalse(calculation(resistance_ii_kpa=D(20)).resistance_ok)

    def test_settlement_does_not_require_optional_footing_pressure_check(self):
        result = calculation(equivalent_soil_weight_ii_kn=None, resistance_ii_kpa=None)
        self.assertGreater(result.settlement_m, 0)
        self.assertIsNone(result.gross_pressure_ii_kpa)
        self.assertIsNone(result.resistance_ok)

    def test_excavation_footprint_changes_unloading_and_settlement(self):
        narrow = calculation()
        wide = calculation(excavation_width_m=D(6), excavation_length_m=D(6))
        self.assertGreater(wide.elementary_layers[0]["sigma_zy_kpa"], narrow.elementary_layers[0]["sigma_zy_kpa"])
        self.assertLess(wide.settlement_m, narrow.settlement_m)

    def test_rejects_missing_or_deep_excavation_and_secondary_loading_branch(self):
        with self.assertRaisesRegex(PileSettlementInputError, "размеры и глубина котлована"):
            calculation(excavation_width_m=None)
        with self.assertRaisesRegex(PileSettlementInputError, "глубиной 0–5 м"):
            calculation(cap_base_depth_m=D(5), excavation_depth_m=D(5))
        with self.assertRaisesRegex(PileSettlementInputError, "p≤σzg,0"):
            calculation(external_load_ii_kn=D(500))

    def test_requires_submerged_unit_weight_when_water_is_present(self):
        with self.assertRaisesRegex(PileSettlementInputError, "ниже УГВ"):
            calculation(groundwater_depth_m=D(3))


if __name__ == "__main__":
    unittest.main()
