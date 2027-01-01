"""Catalogue-wide calculations and invariants, without fitted control numbers.

The main matrix crosses all 516 assignment loads with all 96 catalogue soils.
It alternates the two Hc profiles and dry/wet geology, uses the actual moment,
and checks explicit applicability failures separately from calculated results.
Additional matrices cover all first load combinations for three pile soils,
all soils at the pile tip, and contacts between all supported pile soils.
"""

from collections import Counter
from dataclasses import replace
from decimal import Decimal as D, ROUND_CEILING
from functools import lru_cache
from pathlib import Path
import tempfile
import unittest

from oif.catalog import Catalog
from oif.domain import FoundationInput, FoundationKind, GeologyLayer, Profile, Project
from oif.hc import HcError, StressLayer, geostatic_stress
from oif.pile_design import PileGroupSettings, assignment_load_cases, design_pile_group
from oif.piles import PileInputError, PileSettings, driven_hanging_pile_capacity
from oif.pile_mass import build_weight_breakdown
from oif.seed import LOADS, SOILS, install_pilot_catalog
from oif.settlement import SettlementInputError, SettlementSoilLayer, calculate_settlement, elementary_grid
from oif.shallow import ShallowFoundationCalculator, ShallowInputError, ShallowOptions
from oif.soil_properties import SoilPropertiesError
from oif.standards.alpha import AlphaSelectionError, alpha
from oif.standards.resistance import M_TABLE, ResistanceInputError, m_coefficients
from oif.standards.working_conditions import WorkingConditionsError
from oif.units import Quantity as Q, UnitConversions


SHALLOW_UNSUPPORTED = {
    **{number: "сцепление" for number in (61, 62, 63, 67, 68, 69, 75, 86)},
    **{number: "сцепление" for number in (87, 88)},
    **{number: "таблице 5.4" for number in (90, 91)},
    92: "сцепление",
    93: "phi_ii_deg",
    **{number: "скальном" for number in range(100, 107)},
}
PILE_SUPPORTED = (
    1, 2, 3, 5, 6, 7, 8, 9, 12, 18, 19, 20, 21, 22, 23, 25,
    26, 29, 30, 31, 32, 34, 35, 38, 40, 42, 43, 45, 46, 47,
    48, 49, 53, 54, 56, 67, 69, 70, 71, 72, 73, 75, 76,
    79, 80, 81, 82, 83,
)


class CalculationMatrixTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.directory.cleanup)
        cls.catalog = Catalog(Path(cls.directory.name) / "catalog.sqlite")
        install_pilot_catalog(cls.catalog)
        cls.catalog.get = lru_cache(maxsize=None)(cls.catalog.get)
        cls.calculator = ShallowFoundationCalculator(cls.catalog)

    @staticmethod
    def project(soil, *, scheme=18, variant="even", foundation=3,
                kind=FoundationKind.PAD, width=D(4), length=D(5), bottom=D(100)):
        return Project(
            "Calculation matrix", scheme_number=scheme, scheme_variant=variant,
            selected_soils=[soil],
            foundations=[FoundationInput(foundation, kind, Q(width, "m"), Q(length, "m"), Q.of(2, "m"))],
            layers=[GeologyLayer("homogeneous", soil, D(0), bottom)],
            calculation_settings={"water_absent": True, "pile_side_m": "0.3"},
        )

    @staticmethod
    def options(combination=1, moment=None, *, groundwater_absent=True):
        return ShallowOptions(
            combination, False, None, "saturated", False, True,
            moment or Q.of(0, "kN*m"), "Actual catalogue moment at base",
            Q.of(20, "kN/m3"), None, groundwater_absent, {},
        )

    def assert_shallow_invariants(self, result):
        self.assertGreater(result.resistance.value, 0)
        self.assertTrue(result.pressure.mean.value.is_finite())
        preliminary = result.as_snapshot()["preliminary"]
        if preliminary["status"] == "calculated":
            self.assertGreater(D(preliminary["r0"]["value"]), 0)
            self.assertGreater(D(preliminary["area"]["value"]), 0)
            self.assertTrue(preliminary["r0_table"])
        else:
            self.assertTrue(preliminary["reason"])
        if result.pressure.uplift:
            self.assertIsNone(result.hc)
            self.assertIsNone(result.settlement)
        else:
            self.assertIsNotNone(result.hc)
            self.assertGreater(result.hc.depth.value, 0)
            rows = result.settlement.layers
            self.assertTrue(rows)
            self.assertTrue(all(row.bottom_m > row.top_m for row in rows))
            self.assertEqual(result.settlement.total.value,
                             sum((row.settlement.value for row in rows), D(0)))
            self.assertEqual(rows[-1].z_bottom_m, result.hc.depth.value)

    def test_all_assignment_loads_cross_all_catalogue_soils(self):
        outcomes = Counter()
        for index, (key, load) in enumerate(LOADS.items()):
            scheme, variant, foundation, combination = key.split(":")
            n = Q.from_dict(load["N"]).to("kN").value
            moment = (Q.of(str(load["M"]["value"]).removeprefix("±"), load["M"]["unit"])
                      if load["M"] else Q.of(0, "kN*m"))
            m = abs(moment.to("kN*m").value)
            # Keep full contact while preserving the original N and M.
            width = max(D(1), (n / 200).sqrt(), 6 * m / n / D("1.4"))
            width = width.quantize(D("0.1"), rounding=ROUND_CEILING)
            length = D("1.4") * width
            groundwater = None if index % 2 == 0 else D("3.7")
            options = self.options(int(combination), moment, groundwater_absent=groundwater is None)
            for soil in SOILS:
                with self.subTest(load=key, soil=soil):
                    project = self.project(soil, scheme=int(scheme), variant=variant,
                                           foundation=int(foundation), width=width,
                                           length=length, bottom=2 + 6 * width + 1)
                    project.profile = tuple(Profile)[index % len(Profile)]
                    project.groundwater_m = groundwater
                    if soil in SHALLOW_UNSUPPORTED:
                        with self.assertRaises((ShallowInputError, SoilPropertiesError, WorkingConditionsError)) as caught:
                            self.calculator.calculate(project, int(foundation), options)
                        self.assertIn(SHALLOW_UNSUPPORTED[soil], str(caught.exception))
                        outcomes["unsupported"] += 1
                    else:
                        self.assert_shallow_invariants(self.calculator.calculate(project, int(foundation), options))
                        outcomes["calculated"] += 1
        self.assertEqual(outcomes, {"calculated": 516 * 75, "unsupported": 516 * 21})

    def test_strip_profiles_geology_contacts_and_groundwater(self):
        for profile in Profile:
            for water in (None, D(0), D("2.3"), D("4.7")):
                for upper, lower in ((29, 40), (40, 81), (0, 29), (81, 29)):
                    with self.subTest(profile=profile, water=water, upper=upper, lower=lower):
                        project = self.project(lower, kind=FoundationKind.STRIP, width=D(10), length=D(1))
                        project.profile = profile
                        project.selected_soils = list(dict.fromkeys((upper, lower)))
                        project.layers = [GeologyLayer("top", upper, D(0), D("2.3")),
                                          GeologyLayer("bottom", lower, D("2.3"), D(100))]
                        project.groundwater_m = water
                        result = self.calculator.calculate(project, 3,
                            self.options(groundwater_absent=water is None))
                        self.assert_shallow_invariants(result)
                        self.assertEqual(result.pressure.kern_dimension.value, D(10))
                        if result.hc.depth.value > D("0.3"):
                            self.assertIn(D("2.3"), [row.bottom_m for row in result.settlement.layers])

    def test_every_soil_at_pile_tip_and_supported_layer_contacts(self):
        for soil in SOILS:
            with self.subTest(homogeneous=soil):
                project = self.project(soil)
                if soil in PILE_SUPPORTED:
                    self.assertGreater(driven_hanging_pile_capacity(project, self.catalog, 3).capacity_kn, 0)
                else:
                    with self.assertRaises((PileInputError, SoilPropertiesError)) as caught:
                        driven_hanging_pile_capacity(project, self.catalog, 3)
                    self.assertTrue(str(caught.exception))
        for upper in PILE_SUPPORTED:
            for lower in PILE_SUPPORTED:
                with self.subTest(upper=upper, lower=lower):
                    project = self.project(lower)
                    project.selected_soils = list(dict.fromkeys((upper, lower)))
                    project.layers = [GeologyLayer("upper", upper, D(0), D(8)),
                                      GeologyLayer("lower", lower, D(8), D(50))]
                    result = driven_hanging_pile_capacity(project, self.catalog, 3)
                    self.assertEqual(result.tip_soil_number, lower)
                    self.assertGreater(result.capacity_kn, 0)
                    self.assertEqual(sum((row["bottom_m"] - row["top_m"] for row in result.segments), D(0)), D(6))

    def test_all_first_load_cases_design_for_three_reference_soils(self):
        outcomes = Counter()
        keys = [key for key, load in LOADS.items() if load["combination"] == 1]
        for key in keys:
            scheme, variant, foundation, _ = key.split(":")
            for soil in (29, 67, 81):
                with self.subTest(load=key, soil=soil):
                    project = self.project(soil, scheme=int(scheme), variant=variant,
                                           foundation=int(foundation))
                    try:
                        result = design_pile_group(project, self.catalog, int(foundation))
                    except PileInputError as exc:
                        self.assertTrue("отсутствует M" in str(exc) or "не более 6 свай" in str(exc), str(exc))
                        outcomes["diagnostic"] += 1
                        continue
                    outcomes["calculated"] += 1
                    self.assertLessEqual(len(result["layout"]), 6)
                    self.assertIn(len(result["layout"]), (4, 6))
                    self.assertEqual(result["pile"]["side_m"], "0.3")
                    self.assertEqual(result["iterations"][0]["length_m"], "6")
                    self.assertEqual([D(row["length_m"]) for row in result["iterations"]],
                                     [D(6) + index for index in range(len(result["iterations"]))])
                    for case in result["loads"]:
                        forces = [D(row["N_kn"]) for row in case["pile_forces"]]
                        self.assertAlmostEqual(sum(forces, D(0)), D(case["N_kn"]), places=20)
                        self.assertAlmostEqual(sum((force * D(point["y_m"]) for force, point in
                                                    zip(forces, result["layout"])), D(0)),
                                               D(case["M_knm"]), places=20)
                        self.assertTrue(case["axial_ok"])
        self.assertEqual(sum(outcomes.values()), len(keys) * 3)
        self.assertGreater(outcomes["calculated"], 0)

    def test_thin_overlaps_are_rejected_between_sampling_points(self):
        layers = [StressLayer(29, D(0), D(20), Q.of(20, "kN/m3")),
                  StressLayer(40, D(3), D("3.1"), Q.of(21, "kN/m3"))]
        with self.assertRaisesRegex(SettlementInputError, "пересечение"):
            list(elementary_grid(base_m=D(2), end_m=D(8), step_m=D(2), layers=layers))
        with self.assertRaisesRegex(HcError, "пересечение"):
            geostatic_stress(Q.of(8, "m"), layers, None)
        project = self.project(29)
        project.layers.append(GeologyLayer("thin-overlap", 40, D(3), D("3.1")))
        with self.assertRaisesRegex(PileInputError, "пересечение"):
            driven_hanging_pile_capacity(project, self.catalog, 3)

    def test_rock_below_a_nonrock_base_has_explicit_hc_diagnostic(self):
        project = self.project(29)
        project.selected_soils.append(100)
        project.layers = [GeologyLayer("soil", 29, D(0), D(3)),
                          GeologyLayer("rock", 100, D(3), D(100))]
        with self.assertRaisesRegex(ShallowInputError, "Hc заходит в скальный грунт №100"):
            self.calculator.calculate(project, 3, self.options())

    def test_incomplete_unused_lower_soils_do_not_change_upper_calculation(self):
        control = self.calculator.calculate(self.project(29), 3, self.options())
        self.assertLess(2 + control.hc.depth.value, D(20))
        variants = (("e_mpa", None), ("rho_s_g_cm3", None), ("name", "Ил"))
        for index, (field, value) in enumerate(variants, 9101):
            with self.subTest(field=field):
                self.catalog.put("soil", str(index), 1, {**SOILS[29], field: value}, "Unused lower soil fixture")
                project = self.project(29)
                project.selected_soils.append(index)
                project.layers = [GeologyLayer("upper", 29, D(0), D(20)),
                                  GeologyLayer("unused-lower", index, D(20), D(100))]
                result = self.calculator.calculate(project, 3, self.options())
                self.assertEqual(result.resistance, control.resistance)
                self.assertEqual(result.pressure, control.pressure)
                self.assertEqual(result.hc, control.hc)
                self.assertEqual(result.settlement, control.settlement)
                self.assertEqual(result.soil_calculations[str(index)]["derived"], {})
                self.assertTrue(result.soil_calculations[str(index)]["reason"])

    def test_missing_lower_properties_are_diagnosed_when_actually_used(self):
        for number, field, water, expected in (
                (9111, "e_mpa", None, "отсутствует E"),
                (9112, "rho_s_g_cm3", D(0), "удельный вес ниже УГВ"),
                (9113, "rho_ii_g_cm3", None, "удельный вес выше УГВ")):
            with self.subTest(field=field):
                self.catalog.put("soil", str(number), 1, {**SOILS[29], field: None}, "Used lower soil fixture")
                project = self.project(29)
                project.selected_soils.append(number)
                project.layers = [GeologyLayer("upper", 29, D(0), D(3)),
                                  GeologyLayer("lower", number, D(3), D(100))]
                project.groundwater_m = water
                with self.assertRaises((SettlementInputError, HcError)) as caught:
                    self.calculator.calculate(project, 3, self.options(groundwater_absent=water is None))
                self.assertIn(expected, str(caught.exception))

    def test_lower_soil_settlement_uses_given_modulus_without_auxiliary_beta(self):
        number = 9121
        self.catalog.put("soil", str(number), 1, {**SOILS[29], "name": "Ил"}, "Same E, no auxiliary beta fixture")
        control = self.calculator.calculate(self.project(29), 3, self.options())
        project = self.project(29)
        project.selected_soils.append(number)
        project.layers = [GeologyLayer("upper", 29, D(0), D(3)),
                          GeologyLayer("lower", number, D(3), D(100))]
        result = self.calculator.calculate(project, 3, self.options())
        self.assertEqual(result.resistance, control.resistance)
        self.assertTrue(any(row.soil_number == number for row in result.settlement.layers))
        self.assertTrue(all(row.modulus == Q.of(10, "MPa") for row in result.settlement.layers))
        self.assertEqual(result.soil_calculations[str(number)]["derived"], {})
        self.assertIn("β", result.soil_calculations[str(number)]["reason"])

    def test_preliminary_failure_does_not_block_refined_resistance(self):
        # Soil 27 has IL<0: B.3 is inapplicable, while refined R can be calculated.
        result = self.calculator.calculate(self.project(27), 3, self.options())
        self.assertGreater(result.resistance.value, 0)
        snapshot = result.as_snapshot()["preliminary"]
        self.assertEqual(snapshot["status"], "not_calculated")
        self.assertIn("IL", snapshot["reason"])
        self.assertIsNone(snapshot["r0"])
        project = self.project(29)
        project.foundations = [replace(project.foundations[0], depth=Q.of(20, "m"))]
        snapshot = self.calculator.calculate(project, 3, self.options()).as_snapshot()["preliminary"]
        self.assertEqual(snapshot["status"], "not_calculated")
        self.assertIsNotNone(snapshot["r0"])
        self.assertIsNone(snapshot["area"])
        self.assertIn("площадь", snapshot["reason"])

    def test_m_coefficients_midpoints_and_physical_table_limits(self):
        for low in range(45):
            with self.subTest(phi=low + .5):
                actual = m_coefficients(Q.of(D(low) + D("0.5"), "deg"))
                expected = tuple((left + right) / 2 for left, right in zip(M_TABLE[low], M_TABLE[low + 1]))
                self.assertEqual(actual, expected)
        for phi in ("-0.01", "45.01"):
            with self.assertRaises(ResistanceInputError):
                m_coefficients(Q.of(phi, "deg"))

    def test_plus_minus_assignment_moments_keep_both_directions(self):
        project = self.project(29, scheme=15, foundation=3)
        cases = assignment_load_cases(project, self.catalog, 3)
        self.assertEqual([case["M_knm"] for case in cases], [D(100), D(-100)])
        self.assertEqual([case["source_loads"]["M"]["value"] for case in cases], ["±10", "±10"])
        result = design_pile_group(project, self.catalog, 3)
        self.assertEqual(len(result["loads"]), 2)
        self.assertEqual(result["loads"][0]["max_N_kn"], result["loads"][1]["max_N_kn"])
        self.assertEqual([row["moment_direction"] for row in result["preliminary_cases"]], ["+", "−"])
        self.assertEqual([row["moment_direction"] for row in result["iterations"][-1]["layout_trials"][-1]["cases"]],
                         ["+", "−"])
        self.assertEqual([row["N_kn"] for row in result["loads"][0]["pile_forces"]],
                         list(reversed([row["N_kn"] for row in result["loads"][1]["pile_forces"]])))
        for key, load in LOADS.items():
            if not load["M"] or not str(load["M"]["value"]).startswith("±"):
                continue
            scheme, variant, foundation, combination = key.split(":")
            magnitude = Q.of(str(load["M"]["value"]).removeprefix("±"), load["M"]["unit"])
            project = self.project(29, scheme=int(scheme), variant=variant, foundation=int(foundation))
            positive = self.calculator.calculate(project, int(foundation), self.options(int(combination), magnitude))
            negative = self.calculator.calculate(project, int(foundation), self.options(int(combination),
                                                   Q(-magnitude.value, magnitude.unit)))
            self.assertEqual(positive.pressure, negative.pressure)

    def test_nonfinite_numeric_settings_have_domain_diagnostics(self):
        for value in (D("NaN"), D("Infinity"), D("-Infinity")):
            with self.subTest(value=value):
                for field in ("side_m", "length_m", "gamma_c"):
                    with self.assertRaises(PileInputError):
                        driven_hanging_pile_capacity(self.project(29), self.catalog, 3,
                                                    replace(PileSettings(), **{field: value}))
                with self.assertRaises(AlphaSelectionError):
                    alpha(value, FoundationKind.PAD, eta=D(1))
                with self.assertRaises(SettlementInputError):
                    calculate_settlement(kind=FoundationKind.PAD, width=Q.of(2, "m"),
                        length=Q.of(3, "m"), pressure=Q.of(100, "kPa"), base_depth=Q.of(2, "m"),
                        h_c=Q.of(2, "m"), soils=[SettlementSoilLayer(29, D(0), D(10), Q.of(10, "MPa"))],
                        step_fraction=value)

    def test_pile_length_search_keeps_the_assignment_one_metre_step(self):
        for step in ("0.1", "1e-100", "2"):
            with self.subTest(step=step), self.assertRaisesRegex(PileInputError, "— 1 м"):
                design_pile_group(self.project(29), self.catalog, 3,
                                  PileGroupSettings(length_step_m=D(step)))
        result = design_pile_group(self.project(29), self.catalog, 3,
                                   PileGroupSettings(initial_length_m=D(8)))
        self.assertEqual(result["iterations"][0]["length_m"], "8")

    def test_mass_bookkeeping_matrix_has_no_duplicate_soil_or_water(self):
        layers = [StressLayer(29, D(0), D(3), Q.of(18, "kN/m3"), Q.of(8, "kN/m3")),
                  StressLayer(40, D(3), D(50), Q.of(22, "kN/m3"), Q.of(12, "kN/m3"))]
        for count in (4, 6):
            for length in (D(6), D(12), D(20)):
                for water in (None, D(0), D("1.5"), D(2), D(4), D(8), D(40)):
                    with self.subTest(count=count, length=length, water=water):
                        snapshot = {
                            "cap": {"depth_m": "2", "width_m": "3.3", "length_m": "3.4", "thickness_m": ".5"},
                            "pile": {"side_m": ".3", "length_m": str(length), "tip_depth_m": str(length + 2)},
                            "loads": [{"N_kn": "1000"}],
                            "layout": [{"x_m": str(index), "y_m": "0"} for index in range(count)],
                        }
                        result = build_weight_breakdown(snapshot, area_m2=D(100), layers=layers,
                            groundwater_m=water, concrete_unit_weight_kn_m3=D(25),
                            conversions=UnitConversions(gravity_m_s2=D(10)))
                        # Independent volumes: the first metre of shaft is in soil 29.
                        pile_replacement = count * D(".3") ** 2 * (7 + 3 * (length - 1))
                        cap_replacement = D("3.3") * D("3.4") * D(".5") * 7
                        dry_stress = 3 * 18 + (length - 1) * 22
                        submerged_height = D(0) if water is None else max(D(0), length + 2 - water)
                        soil_weight = D(100) * (dry_stress - 10 * submerged_height)
                        self.assertEqual(D(result["soil_weight_kn"]), soil_weight)
                        self.assertEqual(D(result["pile_replacement_kn"]), pile_replacement)
                        self.assertEqual(D(result["cap_replacement_kn"]), cap_replacement)
                        self.assertEqual(D(result["total_weight_kn"]), soil_weight + pile_replacement + cap_replacement)
                        self.assertEqual(D(result["net_pressure_kpa"]),
                                         (1000 + pile_replacement + cap_replacement) / 100)


if __name__ == "__main__":
    unittest.main()
