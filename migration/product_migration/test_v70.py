"""v70 source delta tests using only synthetic files and temporary directories."""
import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from catalog_delta import (
    archive_validated_export, attach_migration_status, compare_catalogs,
    read_validated_export, save_delta_report, verify_same_source,
)


def frame(rows):
    return pd.DataFrame(rows, columns=[
        "RMS_ItemID", "RMS_SKU", "RMS_Supplier", "RMS_Category",
        "Brand", "RMS_UPC", "RMS_Aliases", "RMS_Quantity",
    ])


def export(path, df, *, age_hours=0, database="RMS"):
    data = df.to_csv(index=False).encode()
    path.write_bytes(data)
    manifest = {
        "schema_version": 1,
        "generated_at_utc": (datetime.now(timezone.utc) - timedelta(hours=age_hours)).isoformat(),
        "source_database": database,
        "csv_sha256": hashlib.sha256(data).hexdigest(),
        "export_row_count": len(df),
        "rms_snapshot": {"item_count": len(df)},
    }
    Path(str(path) + ".manifest.json").write_text(json.dumps(manifest))
    return manifest, data


class CatalogDeltaTests(unittest.TestCase):
    def setUp(self):
        self.old = frame([
            ["1", "00123", "Old", "Cat", "A", "000123", "00|001", "2"],
            ["2", "REMOVE", "Old", "Cat", "A", "", "", "1"],
            ["3", "SAME", "Old", "Cat", "A", "", "", "0"],
            ["4", "QTY", "Old", "Cat", "A", "", "", "1"],
        ])
        self.new = frame([
            ["1", "00456", "New", "Cat2", "B", "000456", "00|002", "2"],
            ["3", "SAME", "Old", "Cat", "A", "", "", "0"],
            ["4", "QTY", "Old", "Cat", "A", "", "", "3"],
            ["5", "NEW", "New", "Cat2", "B", "", "", "0"],
        ])

    def test_changed_sku_is_not_new_item_and_aliases_keep_zeros(self):
        delta = compare_catalogs(self.old, self.new).set_index("RMS Item ID")
        self.assertEqual(delta["Change"].to_dict(), {"5":"NEW","2":"REMOVED","1":"CHANGED","4":"CHANGED"})
        self.assertEqual(delta.at["1", "Previous SKU"], "00123")
        self.assertEqual(delta.at["1", "Current Aliases"], "00|002")
        for field in ("Brand", "RMS_Supplier", "RMS_Category", "RMS_SKU", "RMS_UPC", "RMS_Aliases"):
            self.assertIn(field, delta.at["1", "Changed Fields"])
        self.assertEqual(delta.at["4", "Changed Fields"], "RMS_Quantity")
        self.assertNotIn("3", delta.index)

    def test_order_independent_and_schema_id_validation(self):
        self.assertTrue(compare_catalogs(self.old, self.old.iloc[::-1]).empty)
        for invalid in [self.new.drop(columns=["Brand"]),
                        pd.concat([self.new, self.new.iloc[:1]], ignore_index=True),
                        self.new.assign(RMS_ItemID="")]:
            with self.assertRaises(RuntimeError):
                compare_catalogs(self.old, invalid)

    def test_archive_and_baseline_are_verified_and_never_overwritten(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "source.csv"
            manifest, data = export(path, self.old, age_hours=48)
            with self.assertRaises(RuntimeError):
                read_validated_export(path)
            loaded, baseline, payload = read_validated_export(path, max_age_hours=None)
            self.assertEqual(loaded.at[0, "RMS_SKU"], "00123")
            archived = archive_validated_export(Path(td)/"archives", loaded, baseline, payload)
            self.assertEqual(archived, archive_validated_export(Path(td)/"archives", loaded, baseline, payload))
            reread, _, _ = read_validated_export(archived, max_age_hours=None)
            pd.testing.assert_frame_equal(loaded, reread)
            archived.write_bytes(b"corrupted")
            with self.assertRaises(RuntimeError):
                archive_validated_export(Path(td)/"archives", loaded, baseline, payload)
            self.assertEqual(archived.read_bytes(), b"corrupted")
            path.write_bytes(data + b"\n")
            with self.assertRaises(RuntimeError):
                read_validated_export(path, max_age_hours=None)

    def test_compare_source_and_chronology(self):
        with tempfile.TemporaryDirectory() as td:
            old, _ = export(Path(td)/"a.csv", self.old, age_hours=24)
            new, _ = export(Path(td)/"b.csv", self.new)
            verify_same_source(old, new)
            with self.assertRaises(RuntimeError):
                verify_same_source(new, old)
            with self.assertRaises(RuntimeError):
                verify_same_source(old, dict(new, source_database="Wrong"))

    def test_recheck_exact_bytes_after_manifest_validation(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td)/"source.csv"
            manifest, _ = export(path, self.old)
            path.write_bytes(b"changed after validation")
            with patch("catalog_delta.validate_rms_export_manifest", return_value=manifest):
                with self.assertRaises(RuntimeError):
                    read_validated_export(path)

    def test_report_and_migration_status(self):
        delta = compare_catalogs(self.old, self.new)
        analyzed = self.new.assign(migration_status=["READY","READY","REVIEW","EXCLUDE"])
        result = attach_migration_status(delta, analyzed)
        self.assertEqual(result.set_index("RMS Item ID")["Current Migration Status"].to_dict(),
                         {"5":"EXCLUDE","2":"NOT_IN_CURRENT_SOURCE","1":"READY","4":"REVIEW"})
        with self.assertRaises(RuntimeError):
            attach_migration_status(delta, analyzed.iloc[:-1])
        with tempfile.TemporaryDirectory() as td:
            old, _ = export(Path(td)/"a.csv", self.old)
            new, _ = export(Path(td)/"b.csv", self.new)
            path = save_delta_report(Path(td)/"reports", result, old, new)
            read = pd.read_csv(path, dtype=str, keep_default_na=False)
            self.assertTrue(read["Baseline CSV SHA256"].eq(old["csv_sha256"]).all())
            self.assertTrue(read["Current CSV SHA256"].eq(new["csv_sha256"]).all())


if __name__ == "__main__":
    unittest.main()
