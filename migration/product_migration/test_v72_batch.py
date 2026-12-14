"""v72 batch-size tests: cutover selection, picture index, early stop and per-row saving.

Offline only: synthetic frames, temporary folders and a patched writer.
"""
import os
import tempfile
import time
import unittest
from unittest.mock import patch

import pandas as pd

import test_harness as th


def ready_frame(skus, status="READY"):
    return pd.DataFrame({
        "RMS_SKU": skus,
        "migration_status": [status] * len(skus),
        "Category_Mapped": [True] * len(skus),
        "Supplier_Mapped": [True] * len(skus),
        "LS_Category_Path": ["Games > Board"] * len(skus),
        "LS_Supplier": ["Other"] * len(skus),
    })


class CutoverSelectionTests(unittest.TestCase):
    def test_cutover_is_sku_ordered_and_skips_prior_and_duplicates(self):
        df = ready_frame(["C3", "a1", "B2", "b2", "D4", ""])
        df.loc[len(df)] = ["Z9", "REVIEW", True, True, "x", "y"]
        batch = th.select_test_batch(df, size=10, exclude_skus=["d4"], mode="CUTOVER")
        self.assertEqual(batch["RMS_SKU"].tolist(), ["a1", "B2", "C3"])

    def test_cutover_respects_size_and_resumes(self):
        df = ready_frame([f"S{i:05d}" for i in range(10)])
        first = th.select_test_batch(df, size=4, mode="CUTOVER")["RMS_SKU"].tolist()
        second = th.select_test_batch(df, size=4, exclude_skus=first, mode="CUTOVER")["RMS_SKU"].tolist()
        self.assertEqual(first, ["S00000", "S00001", "S00002", "S00003"])
        self.assertEqual(second, ["S00004", "S00005", "S00006", "S00007"])

    def test_cutover_is_fast_for_large_catalog(self):
        df = ready_frame([f"S{i:06d}" for i in range(30000)])
        start = time.monotonic()
        batch = th.select_test_batch(df, size=30000, mode="CUTOVER")
        self.assertEqual(len(batch), 30000)
        self.assertLess(time.monotonic() - start, 10)

    def test_unknown_mode_rejected_and_sample_still_default(self):
        df = ready_frame(["A", "B", "C"])
        with self.assertRaises(ValueError):
            th.select_test_batch(df, size=2, mode="ALL")
        self.assertEqual(len(th.select_test_batch(df, size=2, random_seed=1)), 2)


class PictureIndexTests(unittest.TestCase):
    def test_index_matches_original_lookup(self):
        with tempfile.TemporaryDirectory() as tmp:
            high = os.path.join(tmp, "Ready")
            low = os.path.join(tmp, "Pictures")
            for path in [
                os.path.join(high, "top.jpg"),
                os.path.join(high, "sub", "Mixed.JPG"),
                os.path.join(high, "sub", "stem.png"),
                os.path.join(high, "a", "dup.png"),
                os.path.join(high, "b", "dup.webp"),
                os.path.join(low, "lowonly.jpg"),
                os.path.join(low, "top.jpg"),
            ]:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                open(path, "wb").close()
            roots = [high, low, os.path.join(tmp, "missing")]
            index = th.build_picture_index(roots)
            for name in ["top.jpg", "mixed.jpg", "stem.jpg", "dup.jpg", "lowonly.jpg", "none.jpg", ""]:
                self.assertEqual(
                    th.find_picture_path(name, roots, index=index),
                    th.find_picture_path(name, roots),
                    name,
                )


class BatchStopAndSaveTests(unittest.TestCase):
    def setUp(self):
        self.preview = pd.DataFrame({
            "SKU": ["A", "B", "C", "D"],
            "Run ID": ["R"] * 4,
            "Picture Source": [""] * 4,
            "Review Flags": [""] * 4,
        })
        self.payloads = [{"name": s} for s in "ABCD"]

    def run_batch(self, outcomes, **kwargs):
        saved = []
        calls = iter(outcomes)

        def fake_write(payload, **_):
            result = {"SKU": payload["name"], "Status": "CREATED", "Error": ""}
            result.update(next(calls))
            return result

        with patch.object(th, "execute_controlled_product_write", side_effect=fake_write):
            out = th.execute_controlled_batch(
                self.preview, self.payloads, api_domain="x", token="y",
                on_result=saved.append, **kwargs,
            )
        return out, saved

    def test_rate_limit_stops_batch(self):
        out, saved = self.run_batch([{}, {"Status": "ERROR", "Error": "Create failed 429: slow down"}])
        self.assertEqual(out["Status"].tolist(), ["CREATED", "ERROR", "NOT_ATTEMPTED", "NOT_ATTEMPTED"])
        self.assertEqual([r["SKU"] for r in saved], ["A", "B"])

    def test_connection_error_and_http_status_stop(self):
        out, _ = self.run_batch([{"Status": "ERROR", "Error": "x", "Error Type": "ReadTimeout"}])
        self.assertEqual(out["Status"].tolist()[1:], ["NOT_ATTEMPTED"] * 3)
        out, _ = self.run_batch([{"Status": "ERROR", "Error": "401 Client Error", "HTTP Status": 401}])
        self.assertEqual(out["Status"].tolist()[1:], ["NOT_ATTEMPTED"] * 3)

    def test_product_validation_error_does_not_stop(self):
        out, saved = self.run_batch([
            {"Status": "ERROR", "Error": "Create failed 400: bad field"}, {}, {}, {},
        ])
        self.assertEqual(out["Status"].tolist(), ["ERROR", "CREATED", "CREATED", "CREATED"])
        self.assertEqual(len(saved), 4)

    def test_stop_can_be_disabled(self):
        out, _ = self.run_batch(
            [{"Status": "ERROR", "Error": "Create failed 429"}, {}, {}, {}],
            stop_on_service_error=False,
        )
        self.assertNotIn("NOT_ATTEMPTED", out["Status"].tolist())


if __name__ == "__main__":
    unittest.main()
