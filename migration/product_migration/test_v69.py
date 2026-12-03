"""v69 regression coverage; synthetic data and mocked HTTP only."""
import unittest
from unittest.mock import Mock, patch

import pandas as pd

from analysis import (
    analyze_candidates, build_source_freshness_audit,
    build_supplier_map, discover_primary_supplier_mappings,
    validate_rms_catalog_row_count,
)
from test_harness import fetch_live_supplier_catalog, resolve_supplier_uuids_from_api


class SupplierDiscoveryTests(unittest.TestCase):
    def setUp(self):
        names = [
            "  NEW   Distributor ", "New Distributor", "Alias", "Explicit Other",
            "Duplicate", "New Distributorr", "", "Horizon Hobby Rockets",
            "Horizon Hobby Rockets", "Suppressed", "Cached",
        ]
        self.candidates = pd.DataFrame([
            {
                "RMS_ItemID": str(i), "RMS_SKU": f"SKU-{i}",
                "RMS_Description": f"Product {i}", "RMS_Department": "Trains",
                "RMS_Category": "HO Scale", "RMS_Supplier": name,
                "Brand": "Estes" if i == 7 else "Brand",
                "RMS_Quantity": "1", "RMS_ReorderPoint": "0",
                "RMS_RestockLevel": "0",
            }
            for i, name in enumerate(names)
        ])
        self.category_map = {("trains", "ho scale"): {"path": "Classic Hobby > Trains > HO Scale"}}
        self.catalog = {
            "new distributor": [("new-id", "New Distributor")],
            "alias": [("not-intended", "Alias")],
            "explicit other": [("not-intended-2", "Explicit Other")],
            "duplicate": [("dup-1", "Duplicate"), ("dup-2", " DUPLICATE ")],
            "horizon hobby rockets": [("legacy", "Horizon Hobby Rockets")],
            "suppressed": [("suppressed-id", "Suppressed")],
            "cached": [("fresh-id", "Cached")],
            "other": [("other-id", "Other")],
            "estes": [("estes-id", "ESTES")],
        }

    def test_primary_routing_and_review(self):
        explicit = build_supplier_map(pd.DataFrame([
            {"RMS Supplier": "Alias", "LS Supplier": "Cached"},
            {"RMS Supplier": "Explicit Other", "LS Supplier": "Other"},
            {"RMS Supplier": "Suppressed", "LS Supplier": "Other", "Disposition": "Do Not Migrate"},
        ]), "RMS Supplier", "LS Supplier")
        explicit["cached"] = "Cached"
        mapping, audit = discover_primary_supplier_mappings(
            self.candidates, explicit, self.catalog, excluded_source_names=["Suppressed"],
        )
        from analysis import norm
        status = {norm(row["Source Value"]): row["Status"] for _, row in audit.iterrows()}
        result = analyze_candidates(
            self.candidates, self.category_map, mapping, supplier_discovery_status=status,
        )
        self.assertEqual(result["LS_Supplier"].tolist(), [
            "New Distributor", "New Distributor", "Cached", "Other", "Duplicate",
            "Other", "Other", "ESTES", "Other", "Other", "Cached",
        ])
        self.assertEqual(result.loc[4, "migration_status"], "REVIEW")
        self.assertFalse(result.loc[4, "Supplier_Mapped"])
        self.assertEqual(result.loc[5, "migration_status"], "READY")
        self.assertIn("unmapped_supplier_fallback", result.loc[5, "Migration_Review_Flags"])
        self.assertEqual(result["Opening_Inventory_To_Import"].sum(), 0)
        self.assertEqual(audit.loc[audit["Status"] == "LIVE_EXACT_DISCOVERED", "Product Rows"].tolist(), [2])
        freshness = build_source_freshness_audit(
            self.candidates, self.category_map, mapping, known_brand_values=set(),
            supplier_discovery_audit=audit,
        )
        self.assertIn("Manufacturer / Brand", freshness["Dimension"].tolist())
        self.assertNotIn("Cached", freshness["Source Value"].tolist())
        self.assertIn("DUPLICATE_LIVE_NAME", freshness["Status"].tolist())
        self.assertEqual(explicit["explicit other"], "Other")
        self.assertNotIn("new distributor", explicit)

    def test_uuid_correction_and_ambiguity_without_second_request(self):
        with patch("requests.get", side_effect=AssertionError("Unexpected HTTP")):
            out, corrections, unresolved, audit = resolve_supplier_uuids_from_api(
                {"cached": "old-id", "duplicate": "stale-id", "new distributorr": "stale"},
                ["New Distributor", "Cached", "Duplicate", "New Distributorr", "Other"],
                api_domain="fake", token="mock", live_catalog=self.catalog,
            )
        self.assertEqual(out["new distributor"], "new-id")
        self.assertEqual(out["cached"], "fresh-id")
        self.assertEqual(corrections["New Distributor"], "new-id")
        self.assertEqual(corrections["Cached"], "fresh-id")
        self.assertNotIn("duplicate", out)
        self.assertNotIn("new distributorr", out)
        self.assertEqual(set(unresolved), {"Duplicate", "New Distributorr"})
        self.assertEqual(set(audit["Status"]), {"MISSING_FROM_CACHE", "UUID_MISMATCH", "DUPLICATE_LIVE_NAME", "NAME_NOT_FOUND"})

    @patch("requests.get")
    def test_paginated_catalog(self, get):
        def response(data):
            r = Mock(ok=True)
            r.json.return_value = {"data": data}
            return r
        get.side_effect = [
            response([{"id": "1", "name": "Other", "version": 1}]),
            response([{"id": "2", "name": "New", "version": 2}]),
            response([]),
        ]
        catalog = fetch_live_supplier_catalog(api_domain="fake", token="mock")
        self.assertEqual(catalog["new"], [("2", "New")])
        self.assertEqual([x.kwargs["params"].get("after") for x in get.call_args_list], [None, 1, 2])

    @patch("requests.get")
    def test_failed_and_malformed_catalog_fail_closed(self, get):
        for body in ({"wrong": "shape"}, {"data": []}, {"data": [{"name": "No ID"}]}):
            with self.subTest(body=body):
                get.return_value = Mock(ok=True)
                get.return_value.json.return_value = body
                with self.assertRaises(RuntimeError):
                    fetch_live_supplier_catalog(api_domain="fake", token="mock")
        get.return_value = Mock(ok=False, status_code=503, text="Unavailable")
        with self.assertRaises(RuntimeError):
            fetch_live_supplier_catalog(api_domain="fake", token="mock")


class CatalogCountTests(unittest.TestCase):
    def test_matched_and_mismatched_counts(self):
        validate_rms_catalog_row_count({"export_row_count": 2, "rms_snapshot": {"item_count": 2}}, 2)
        for manifest, rows in [
            ({"export_row_count": 2, "rms_snapshot": {"item_count": 3}}, 2),
            ({"export_row_count": 3, "rms_snapshot": {"item_count": 2}}, 2),
            ({"export_row_count": 0, "rms_snapshot": {"item_count": 0}}, 0),
            ({"export_row_count": 2}, 2),
        ]:
            with self.subTest(manifest=manifest):
                with self.assertRaises(RuntimeError):
                    validate_rms_catalog_row_count(manifest, rows)


if __name__ == "__main__":
    unittest.main()
