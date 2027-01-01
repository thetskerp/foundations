"""Atomic built-in catalogue synchronization, preserving user-owned records."""

from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from oif.catalog import Catalog, CatalogError
from oif.seed import LOADS, SCHEMES, SOILS, install_pilot_catalog


class CatalogSeedTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.catalog = Catalog(Path(directory.name) / "catalog.sqlite")

    def rows(self):
        with closing(sqlite3.connect(self.catalog.path)) as db:
            return db.execute("SELECT * FROM catalog_records ORDER BY kind,record_key,version").fetchall()

    def test_seed_is_idempotent_and_uses_one_connection_and_transaction(self):
        statements = []
        original_connect = self.catalog._connect

        @contextmanager
        def traced_connect():
            with original_connect() as db:
                db.set_trace_callback(statements.append)
                yield db

        with patch.object(self.catalog, "_connect", side_effect=traced_connect) as connect:
            install_pilot_catalog(self.catalog)
        self.assertEqual(connect.call_count, 1)
        self.assertEqual(sum(sql == "BEGIN IMMEDIATE" for sql in statements), 1)
        self.assertEqual(sum(sql == "COMMIT" for sql in statements), 1)
        initial = self.rows()
        self.assertEqual(len(initial), len(SOILS) + len(SCHEMES) + len(LOADS))
        self.assertTrue(all(row[2] == 1 and row[5] == 1 for row in initial))
        statements.clear()
        with patch.object(self.catalog, "_connect", side_effect=traced_connect) as connect:
            install_pilot_catalog(self.catalog)
        self.assertEqual(connect.call_count, 1)
        self.assertEqual(self.rows(), initial)
        self.assertFalse(any(sql.startswith(("INSERT", "UPDATE", "DELETE")) for sql in statements))

    def test_seed_preserves_user_record_with_builtin_key_and_custom_versions(self):
        self.catalog.put("soil", "29", 1, {"name": "User-owned replacement"}, "User source")
        self.catalog.put("soil", "900", 1, {"name": "Original custom"}, "Custom source")
        self.catalog.put("soil", "900", 2, {"name": "Latest custom"}, "Custom source v2")
        before = {key: self.catalog.get("soil", key) for key in ("29", "900")}
        install_pilot_catalog(self.catalog)
        for key, original in before.items():
            self.assertEqual(self.catalog.get("soil", key), original)
        self.assertEqual(self.catalog.get("soil", "900", 1)["data"], {"name": "Original custom"})
        self.assertFalse(self.catalog.get("soil", "29")["builtin"])

    def test_existing_builtin_updates_in_same_latest_version(self):
        self.catalog.put("soil", "29", 4, {"name": "Old built-in"}, "Old source", builtin=True)
        install_pilot_catalog(self.catalog)
        record = self.catalog.get("soil", "29")
        self.assertEqual(record["version"], 4)
        self.assertEqual(record["data"], SOILS[29])
        self.assertTrue(record["builtin"])
        self.assertNotEqual(record["source"], "Old source")
        self.assertIsNone(self.catalog.get("soil", "29", 1))
        with self.assertRaises(CatalogError):
            self.catalog.put("soil", "29", 5, {}, "External change")

    def test_bad_record_rolls_back_prior_updates_and_inserts(self):
        self.catalog.put("soil", "old", 3, {"old": True}, "Original", builtin=True)
        before = self.rows()
        records = [
            ("soil", "old", {"updated": True}, "Updated"),
            ("soil", "new", {"new": True}, "New"),
            ("soil", "broken", {}, ""),
        ]
        with self.assertRaises(CatalogError):
            self.catalog.sync_builtins(records)
        self.assertEqual(self.rows(), before)
        # A fresh transaction can still commit after the rollback.
        self.catalog.sync_builtins(records[:2])
        self.assertEqual(self.catalog.get("soil", "old")["version"], 3)
        self.assertEqual(self.catalog.get("soil", "new")["version"], 1)

    def test_serialization_error_rolls_back_whole_batch(self):
        self.catalog.put("soil", "old", 2, {"old": True}, "Original", builtin=True)
        before = self.rows()
        with self.assertRaises(TypeError):
            self.catalog.sync_builtins([
                ("soil", "old", {"updated": True}, "Updated"),
                ("soil", "new", {"new": True}, "New"),
                ("soil", "broken", {"unsupported": object()}, "Broken"),
            ])
        self.assertEqual(self.rows(), before)


if __name__ == "__main__":
    unittest.main()
