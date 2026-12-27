"""Regression tests for fast selection from full RMS catalogs."""
import unittest
import pandas as pd
from test_harness import select_test_batch


class LargeBatchSelectionTests(unittest.TestCase):
    def test_thousand_products_from_ten_thousand(self):
        count = 10572
        frame = pd.DataFrame({
            "RMS_SKU": [f"SKU-{i:06d}" for i in range(count)],
            "migration_status": ["READY"] * count,
            "Category_Mapped": [True] * count,
            "Supplier_Mapped": [True] * count,
            "LS_Category_Path": [f"Category-{i % 100}" for i in range(count)],
            "LS_Supplier": [f"Supplier-{i % 80}" for i in range(count)],
            "RMS_WebDescription": ["Web title" if i % 3 == 0 else "" for i in range(count)],
        })
        one = select_test_batch(frame, size=1000, random_seed=12)
        two = select_test_batch(frame, size=1000, random_seed=12)
        self.assertEqual(len(one), 1000)
        self.assertEqual(one["RMS_SKU"].tolist(), two["RMS_SKU"].tolist())
        self.assertEqual(one["RMS_SKU"].nunique(), 1000)
        self.assertGreater(one["LS_Category_Path"].nunique(), 50)
        self.assertGreater(one["LS_Supplier"].nunique(), 50)
        excluded = one["RMS_SKU"].head(50).tolist()
        three = select_test_batch(frame, size=1000, exclude_skus=excluded, random_seed=12)
        self.assertFalse(set(excluded).intersection(three["RMS_SKU"]))

    def test_ambiguous_and_blank_identity_excluded(self):
        frame = pd.DataFrame({
            "RMS_SKU": ["", "X", "x", "A", "B", "C"],
            "migration_status": ["READY"] * 6,
            "Category_Mapped": [True] * 6,
            "Supplier_Mapped": [True] * 6,
        })
        selected = select_test_batch(frame, size=100, random_seed=1)
        self.assertEqual(set(selected["RMS_SKU"]), {"A", "B", "C"})


if __name__ == "__main__":
    unittest.main()
