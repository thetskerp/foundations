"""Проверка скальных строк таблицы 1 задания на КР."""

import tempfile
import unittest
from pathlib import Path

from oif.catalog import Catalog
from oif.seed import SOILS, install_pilot_catalog


class RockCatalogTests(unittest.TestCase):
    def test_all_rock_rows_preserve_density_and_compression_strength(self):
        expected = {
            100: ("Известняк", "1.93", "52", "41"),
            101: ("Известняк", "2.12", "44", "33"),
            102: ("Известняк", "2.15", "48", "30"),
            103: ("Известняк", "2.18", "32", "24"),
            104: ("Песчаник", "2.38", "10", None),
            105: ("Песчаник", "2.45", "12", None),
            106: ("Сланец", "2.65", "5", None),
        }
        with tempfile.TemporaryDirectory() as folder:
            catalog = Catalog(Path(folder) / "catalog.sqlite")
            install_pilot_catalog(catalog)
            for number, (name, density, natural_rc, saturated_rc) in expected.items():
                with self.subTest(number=number):
                    record = catalog.get("soil", str(number))
                    self.assertIsNotNone(record)
                    soil = record["data"]
                    self.assertEqual(soil["material_class"], "rock")
                    self.assertEqual(soil["name"], name)
                    self.assertEqual(soil["rho_ii_g_cm3"], density)
                    self.assertEqual(soil["rc_mpa"], natural_rc)
                    self.assertEqual(soil.get("rc_saturated_mpa"), saturated_rc)
                    self.assertEqual(soil, SOILS[number])


if __name__ == "__main__":
    unittest.main()
