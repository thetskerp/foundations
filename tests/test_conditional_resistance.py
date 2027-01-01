import tempfile
import unittest
from decimal import Decimal as D
from pathlib import Path

from oif.catalog import Catalog
from oif.conditional_resistance import build_conditional_resistance
from oif.domain import GeologyLayer, Project
from oif.units import UnitConversions


class ConditionalResistanceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.catalog = Catalog(Path(temp.name) / "catalog.sqlite")
        self.catalog.put("soil", "999", 1, {
            "name": "Глина", "rho_ii_g_cm3": "2", "rho_s_g_cm3": "2.7", "w": "0.35",
            "wl": "0.4", "wp": "0.2", "phi_ii_deg": "0", "c_ii_kpa": "10", "e_mpa": "10",
        }, "independent arithmetic fixture")
        self.project = Project("Проверка", layers=[GeologyLayer("one", 999, D(0), D(20))],
                               calculation_settings={"water_absent": True},
                               unit_conversions=UnitConversions(gravity_m_s2=D(10)))
        self.snapshot = {"settlement_table": {"geometry": {
            "width_m": "2", "base_depth_m": "8", "pressure_kpa": "100"}}}

    def test_uniform_clay_and_pressure_check(self):
        # phi=0: Mγ=0, Mq=1, Mc=3.14; γc1/k=1 => 20*8+3.14*10=191.4 kPa.
        result = build_conditional_resistance(self.project, self.catalog, self.snapshot)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(D(result["R"]["value"]), D("191.40"))
        self.snapshot["settlement_table"]["geometry"]["pressure_kpa"] = "200"
        self.assertEqual(build_conditional_resistance(self.project, self.catalog, self.snapshot)["status"], "fail")

    def test_basement_uses_conditional_depth_instead_of_cap_depth(self):
        self.project.basement_enabled = True
        self.project.calculation_settings.update(basement_depth="1.5", basement_hcf="0.5", basement_gamma_cf="20")
        result = build_conditional_resistance(self.project, self.catalog, self.snapshot)
        values = {row["symbol"]: D(row["value"]) for row in result["parameters"]}
        self.assertEqual(values["hs"], D(6))
        self.assertEqual(values["d1"], D("6.5"))
        # phi=0 => basement member Mq-1=0: 20*6.5 + 3.14*10 = 161.4.
        self.assertEqual(D(result["R"]["value"]), D("161.40"))

    def test_missing_coverage_has_a_reason_and_no_fabricated_r(self):
        self.project.layers = [GeologyLayer("one", 999, D(0), D("8.5"))]
        result = build_conditional_resistance(self.project, self.catalog, self.snapshot)
        self.assertEqual(result["status"], "not_calculated")
        self.assertIsNone(result["R"])
        self.assertIn("осреднение", result["reason"])

    def test_nonzero_phi_and_wide_base_exercise_all_bearing_coefficients(self):
        record = self.catalog.get("soil", "999")["data"]
        record["phi_ii_deg"] = "20"
        self.catalog.put("soil", "999", 2, record, "independent phi=20 fixture")
        normal = build_conditional_resistance(self.project, self.catalog, self.snapshot)
        # .51*2*20 + 3.06*8*20 + 5.66*10.
        self.assertEqual(D(normal["R"]["value"]), D("566.60"))
        self.snapshot["settlement_table"]["geometry"]["width_m"] = "20"
        wide = build_conditional_resistance(self.project, self.catalog, self.snapshot)
        # kz=8/20+.2=.6: .51*.6*20*20 + 3.06*8*20 + 5.66*10.
        self.assertEqual(D(wide["R"]["value"]), D("668.600"))

    def test_basement_term_at_nonzero_phi(self):
        record = self.catalog.get("soil", "999")["data"]
        record["phi_ii_deg"] = "20"
        self.catalog.put("soil", "999", 2, record, "independent phi=20 fixture")
        self.project.basement_enabled = True
        self.project.calculation_settings.update(basement_depth="1.5", basement_hcf="0.5", basement_gamma_cf="20")
        result = build_conditional_resistance(self.project, self.catalog, self.snapshot)
        # .51*2*20 + 3.06*6.5*20 + (3.06-1)*1.5*20 + 5.66*10.
        self.assertEqual(D(result["R"]["value"]), D("536.60"))

    def test_groundwater_changes_weights(self):
        dry = build_conditional_resistance(self.project, self.catalog, self.snapshot)
        self.project.groundwater_m = D(0)
        self.project.calculation_settings["water_absent"] = False
        wet = build_conditional_resistance(self.project, self.catalog, self.snapshot)
        # e=2.7*1.35/2-1=.8225, gamma_sb=17/1.8225.
        expected = D(17) / D("1.8225") * 8 + D("31.4")
        self.assertAlmostEqual(D(wet["R"]["value"]), expected, places=20)
        self.assertLess(D(wet["R"]["value"]), D(dry["R"]["value"]))


if __name__ == "__main__":
    unittest.main()
