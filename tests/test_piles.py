"""Контроль табличной несущей способности одиночной забивной сваи."""

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from oif.catalog import Catalog
from oif.domain import FoundationInput, FoundationKind, GeologyLayer, Project
from oif.piles import PileInputError, PileSettings, _shaft_resistance, calculate_project_pile, driven_hanging_pile_capacity
from oif.seed import install_pilot_catalog
from oif.units import Quantity


class DrivenPileTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.catalog = Catalog(Path(self.directory.name) / "catalog.sqlite")
        install_pilot_catalog(self.catalog)
        self.project = Project(
            "Контроль свай", selected_soils=[67],
            foundations=[FoundationInput(3, FoundationKind.PAD, depth=Quantity.of(2, "m"))],
            layers=[GeologyLayer("fine", 67, Decimal(0), Decimal(10))],
        )

    def test_six_meter_pile_uses_tabulated_tip_and_two_meter_shaft_segments(self):
        result = driven_hanging_pile_capacity(self.project, self.catalog, 3)
        self.assertEqual(result.tip_depth_m, Decimal(8))
        self.assertEqual([x["middle_m"] for x in result.segments], [Decimal(3), Decimal(5), Decimal(7)])
        self.assertEqual([x["fi_kpa"] for x in result.segments], [Decimal(35), Decimal(40), Decimal(43)])
        self.assertEqual(result.tip_component_kn, Decimal(222))
        self.assertEqual(result.shaft_component_kn, Decimal("283.2"))
        self.assertEqual(result.capacity_kn, Decimal("606.24"))
        self.assertIn("γc=1.2", result.gamma_c_explanation)

    def test_missing_soil_below_tip_is_not_extrapolated(self):
        self.project.layers = [GeologyLayer("fine", 67, Decimal(0), Decimal(7))]
        with self.assertRaises(PileInputError):
            driven_hanging_pile_capacity(self.project, self.catalog, 3)

    def test_teacher_default_and_explicit_gamma_c_are_both_applied(self):
        self.assertEqual(calculate_project_pile(self.project, self.catalog, 3).gamma_c, Decimal("1.2"))
        teacher_default = driven_hanging_pile_capacity(self.project, self.catalog, 3)
        user_selected = driven_hanging_pile_capacity(self.project, self.catalog, 3,
                                                     PileSettings(gamma_c=Decimal("1")))
        self.assertEqual(teacher_default.gamma_c, Decimal("1.2"))
        self.assertEqual(teacher_default.capacity_kn, Decimal("606.24"))
        self.assertEqual(user_selected.capacity_kn, Decimal("505.2"))
        self.assertEqual(teacher_default.capacity_kn, user_selected.capacity_kn * Decimal("1.2"))

    def test_loam_uses_liquidity_index_and_depth_interpolation(self):
        self.project.selected_soils = [29]
        self.project.layers = [GeologyLayer("loam", 29, Decimal(0), Decimal(10))]
        result = driven_hanging_pile_capacity(self.project, self.catalog, 3)
        self.assertEqual(result.tip_component_kn, Decimal(408))
        self.assertEqual(result.shaft_component_kn, Decimal("393.6"))
        self.assertEqual(result.capacity_kn, Decimal("961.92"))

    def test_project_gamma_and_technogenic_replacement_are_traceable(self):
        self.project.calculation_settings["pile_gamma_c"] = "1.0"
        self.project.calculation_settings["technogenic_replacement_soil_number"] = 67
        self.project.layers = [GeologyLayer("technogenic", -1, Decimal(0), Decimal(4)),
                               GeologyLayer("fine", 67, Decimal(4), Decimal(10))]
        result = calculate_project_pile(self.project, self.catalog, 3)
        self.assertEqual(result.gamma_c, Decimal(1))
        self.assertEqual(result.segments[0]["soil_number"], -1)
        self.assertEqual(result.segments[0]["effective_soil_number"], 67)

    def test_service_sand_is_not_misclassified_as_medium_density_for_pile(self):
        self.project.calculation_settings["technogenic_replacement_soil_number"] = 0
        self.project.layers = [GeologyLayer("technogenic", -1, Decimal(0), Decimal(4)),
                               GeologyLayer("fine", 67, Decimal(4), Decimal(10))]
        with self.assertRaisesRegex(PileInputError, "не относится к средней плотности"):
            calculate_project_pile(self.project, self.catalog, 3)

    def test_tip_on_contact_uses_lower_layer(self):
        self.project.layers = [GeologyLayer("fine", 67, Decimal(0), Decimal(8)),
                               GeologyLayer("loam", 29, Decimal(8), Decimal(12))]
        result = driven_hanging_pile_capacity(self.project, self.catalog, 3)
        self.assertEqual(result.tip_component_kn, Decimal(408))

    def test_low_void_ratio_loam_gets_table_7_3_note_4_shaft_increase(self):
        soil = dict(self.catalog.get("soil", "29")["data"])
        soil["rho_ii_g_cm3"] = "2.25"  # e < 0.5 при прочих характеристиках грунта №29
        self.assertEqual(_shaft_resistance(Decimal(3), soil), Decimal("55.2"))


if __name__ == "__main__":
    unittest.main()
