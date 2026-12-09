"""Подбор не более шести свай с повторной проверкой грунта острия."""

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from oif.catalog import Catalog
from oif.domain import FoundationInput, FoundationKind, GeologyLayer, Project
from oif.pile_design import PileGroupSettings, design_pile_group
from oif.piles import PileInputError
from oif.seed import install_pilot_catalog
from oif.units import Quantity


class PileDesignTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.catalog = Catalog(Path(directory.name) / "catalog.sqlite")
        install_pilot_catalog(self.catalog)
        self.project = Project(
            "Куст", scheme_number=99, scheme_variant="even", selected_soils=[67, 29],
            foundations=[FoundationInput(3, FoundationKind.PAD,
                                         width=Quantity.of("3.3", "m"), length=Quantity.of("3.4", "m"),
                                         depth=Quantity.of(2, "m"))],
            layers=[GeologyLayer("sand", 67, Decimal(0), Decimal(10)),
                    GeologyLayer("loam", 29, Decimal(10), Decimal(16))],
            calculation_settings={"pile_side_m": "0.3", "water_absent": True},
        )
        for combination in (1, 2):
            self.catalog.put("load", f"99:even:3:{combination}", 1,
                             {"N": Quantity.of(100, "tf").as_dict(),
                              "M": Quantity.of(0, "tf*m").as_dict(),
                              "T": Quantity.of(0, "tf").as_dict()}, "test")

    @staticmethod
    def loads(n, m=0):
        return {case: {"N_I_kn": n, "M_I_knm": m, "T_I_kn": 0} for case in (1, 2)}

    def test_lengthening_rechecks_tip_soil_and_embedment(self):
        result = design_pile_group(self.project, self.catalog, 3, self.loads(2500))
        self.assertEqual(result["pile"]["length_m"], "9")
        self.assertEqual(result["pile"]["tip_soil_number"], 29)
        self.assertEqual(result["pile"]["tip_embedment_m"], "1")
        self.assertEqual(result["cap"]["thickness_m"], "0.5")
        self.assertEqual((result["cap"]["width_m"], result["cap"]["length_m"]), ("3.3", "3.4"))
        self.assertLessEqual(len(result["layout"]), 6)
        self.assertEqual(result["iterations"][2]["status"], "rejected")
        self.assertIn("заглублено", result["iterations"][2]["reason"])

    def test_moment_uses_each_pile_coordinate_and_all_combinations(self):
        result = design_pile_group(self.project, self.catalog, 3, self.loads(1000, 100))
        self.assertTrue(all(case["axial_ok"] for case in result["loads"]))
        self.assertEqual(result["checks"]["horizontal"]["status"], "not_checked")
        self.assertGreater(float(result["loads"][0]["max_N_kn"]), float(result["loads"][0]["min_N_kn"]))
        self.assertEqual(sum(Decimal(force["N_kn"]) for force in result["loads"][0]["pile_forces"]),
                         Decimal(result["loads"][0]["N_total_I_kn"]))

    def test_responsibility_factor_reduces_allowable_load(self):
        result = design_pile_group(self.project, self.catalog, 3, self.loads(1000),
                                   PileGroupSettings(gamma_n=Decimal("1.1")))
        self.assertEqual(Decimal(result["pile"]["allowable_kn"]),
                         Decimal(result["pile"]["Fd_kn"]) / (Decimal("1.4") * Decimal("1.1")))
        with self.assertRaisesRegex(PileInputError, "γn"):
            design_pile_group(self.project, self.catalog, 3, self.loads(1000),
                              PileGroupSettings(gamma_n=Decimal("0.9")))

    def test_refined_force_includes_cover_and_pile_self_weight(self):
        result = design_pile_group(self.project, self.catalog, 3, self.loads(1000))
        cover = Decimal(result["cap"]["backfill_weight_kn"])
        self.assertGreater(cover, 0)
        cap = Decimal(result["cap"]["weight_kn"])
        pile = Decimal(result["pile"]["self_weight_design_kn"])
        case = result["loads"][0]
        self.assertEqual(Decimal(case["N_cap_base_I_kn"]), Decimal(1000) + cap + cover)
        self.assertEqual(Decimal(case["N_total_I_kn"]),
                         Decimal(1000) + cap + cover + len(result["layout"]) * pile)

    def test_limit_is_six_and_no_extrapolation_past_geology(self):
        with self.assertRaisesRegex(PileInputError, "средняя нагрузка на 6 свай") as error:
            design_pile_group(self.project, self.catalog, 3, self.loads(10000),
                              PileGroupSettings(max_length_m=Decimal(12)))
        self.assertIn("другие типы свай не проверялись", str(error.exception))

    def test_first_group_loads_are_required(self):
        with self.assertRaisesRegex(PileInputError, "I группы"):
            design_pile_group(self.project, self.catalog, 3, {})

    def test_horizontal_check_is_pending_if_only_second_group_has_shear(self):
        for combination in (1, 2):
            self.catalog.put("load", f"99:even:3:{combination}", 2,
                             {"N": Quantity.of(100, "tf").as_dict(),
                              "M": Quantity.of(0, "tf*m").as_dict(),
                              "T": Quantity.of(1, "tf").as_dict()}, "test")
        result = design_pile_group(self.project, self.catalog, 3, self.loads(1000))
        self.assertEqual(result["checks"]["horizontal"]["status"], "not_checked")

    def test_strip_is_not_treated_as_one_meter_pile_cap(self):
        self.project.foundations = [FoundationInput(3, FoundationKind.STRIP,
                                                    width=Quantity.of("1.8", "m"), length=Quantity.of(1, "m"),
                                                    depth=Quantity.of(2, "m"))]
        with self.assertRaisesRegex(PileInputError, "ленточного ростверка"):
            design_pile_group(self.project, self.catalog, 3, self.loads(1000))


if __name__ == "__main__":
    unittest.main()
