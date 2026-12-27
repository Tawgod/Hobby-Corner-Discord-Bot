import json
import unittest
from pathlib import Path

import pandas as pd
from full_import_preflight import review, post_cutoff_exceptions


class FirstImportPreflightTests(unittest.TestCase):
    def setUp(self):
        self.preview = pd.DataFrame([
            {"SKU":"A","RMS Item ID":"r1","Category UUID":"cat1","Supplier UUID":"sup1","Opening Inventory":0,"Write Enabled":False},
            {"SKU":"B","RMS Item ID":"r2","Category UUID":"cat2","Supplier UUID":"sup2","Opening Inventory":0,"Write Enabled":False},
        ])
        self.verify=pd.DataFrame([{"SKU":"A","Verification":"MISSING_NEW"},{"SKU":"B","Verification":"MISSING_RETRY"}])
        self.entries=[{"preview":{"SKU":"A"}},{"preview":{"SKU":"B"}}]

    def report(self, preview=None, audit=None):
        return review(preview if preview is not None else self.preview, [{},{}], self.verify,
            audit if audit is not None else {"pending":self.entries,"blocked":{}},
            expected_source="hash",source_hash="hash",approved_source_manifest={"csv_sha256":"hash"})

    def test_clean_read_only_candidate_is_ready(self):
        self.assertTrue(all(x["Result"]=="PASS" for x in self.report()))

    def test_sample_cannot_pass_full_import_coverage(self):
        expanded=pd.concat([self.verify,pd.DataFrame([{"SKU":"C","Verification":"MISSING_NEW"}])],ignore_index=True)
        statuses=review(self.preview,[{},{}],expanded,
            {"pending":self.entries,"blocked":{}},
            expected_source="hash",source_hash="hash",
            approved_source_manifest={"csv_sha256":"hash"})
        self.assertEqual([x["Check"] for x in statuses if x["Result"]=="BLOCK"],
                         ["Full eligible product coverage"])

    def test_missing_supplier_and_nonzero_stock_stop(self):
        copy=self.preview.copy()
        copy.loc[0,"Supplier UUID"]=""
        copy.loc[1,"Opening Inventory"]=9
        fails={r["Check"] for r in self.report(copy) if r["Result"]=="BLOCK"}
        self.assertEqual(fails,{"Supplier destination","Opening inventory"})

    def test_historical_uncertain_write_stops(self):
        results=self.report(audit={"pending":self.entries,"blocked":{"b":"uncertain product write"}})
        self.assertEqual([x["Check"] for x in results if x["Result"]=="BLOCK"],["No attempted SKU in pending work"])

    def test_december_25_cutoff_protects_new_rms_products(self):
        source = pd.DataFrame({
            "RMS_SKU": ["A", "B"],
            "RMS_ItemID": ["r1", "r2"],
            "DateCreated": ["2026-12-24T09:30:00", "2026-12-26T10:15:00"],
        })
        base = self.preview.copy()
        statuses = review(base, [{}, {}], self.verify, {"pending":self.entries,"blocked":{}},
            expected_source="hash", source_hash="hash",
            approved_source_manifest={"csv_sha256":"hash"},source_records=source)
        self.assertEqual(set(x["Check"] for x in statuses if x["Result"]=="BLOCK"),
                         {"Post-cutoff exclusions", "Full eligible product coverage", "Post-cutoff creation guard"})
        source.loc[1,"DateCreated"]="2026-12-25T15:00:00"
        statuses = review(base, [{}, {}], self.verify, {"pending":self.entries,"blocked":{}},
            expected_source="hash", source_hash="hash",
            approved_source_manifest={"csv_sha256":"hash"},source_records=source)
        self.assertTrue(all(x["Result"]=="PASS" for x in statuses))

    def test_cutoff_exception_isolated_without_approving_it(self):
        source = pd.DataFrame({
            "RMS_SKU": ["A", "B"],
            "RMS_ItemID": ["r1", "r2"],
            "DateCreated": ["2026-12-24T09:30:00", "2026-12-27T10:15:00"],
        })
        excluded = post_cutoff_exceptions(source, ["A", "B"])
        self.assertEqual(excluded["RMS_SKU"].tolist(), ["B"])
        safe_preview = self.preview.loc[self.preview["SKU"].eq("A")].copy()
        statuses = review(safe_preview, [{}], self.verify,
            {"pending":[{"preview":{"SKU":"A"}}], "blocked":{}},
            expected_source="hash",source_hash="hash",
            approved_source_manifest={"csv_sha256":"hash"},source_records=source)
        self.assertTrue(all(x["Result"]=="PASS" for x in statuses), statuses)
        unsafe = review(self.preview, [{},{}], self.verify,
            {"pending":self.entries,"blocked":{}},
            expected_source="hash",source_hash="hash",
            approved_source_manifest={"csv_sha256":"hash"},source_records=source)
        self.assertIn("Post-cutoff exclusions", [x["Check"] for x in unsafe if x["Result"]=="BLOCK"])

    def test_cutoff_exception_rejects_bad_source_dates(self):
        source = pd.DataFrame({
            "RMS_SKU": ["A"], "RMS_ItemID": ["r1"],
            "DateCreated": ["not-a-date"],
        })
        with self.assertRaises(RuntimeError):
            post_cutoff_exceptions(source, ["A"])

    def test_setup_reloads_cutoff_module_before_full_preview(self):
        p=Path(__file__).with_name("hobby_corner_product_migration.ipynb")
        cells=json.loads(p.read_text(encoding="utf8"))["cells"]
        setup="".join(cells[5]["source"])
        self.assertIn("importlib.reload(full_import_preflight)",setup)
        self.assertLess(setup.index("importlib.reload(full_import_preflight)"),
                        setup.index("post_cutoff_exceptions(candidates, retry_skus)"))
        compile(setup,"migration-setup-bootstrap.py","exec")

    def test_full_preflight_requires_last_successful_full_setup(self):
        p=Path(__file__).with_name("hobby_corner_product_migration.ipynb")
        cells=json.loads(p.read_text(encoding="utf8"))["cells"]
        setup="".join(cells[5]["source"])
        preflight="".join(next(c["source"] for c in cells if c.get("metadata",{}).get("id")=="full-import-preflight-readonly"))
        live="".join(next(c["source"] for c in cells if c.get("metadata",{}).get("id")=="resumable-import-v78"))
        self.assertIn("'SETUP_PREVIEW_MODE':SETUP_PREVIEW_MODE",setup)
        self.assertIn("'SETUP_PREVIEW_SIZE':SETUP_PREVIEW_SIZE",setup)
        self.assertIn("globals().get('SETUP_PREVIEW_MODE') != 'FULL'",preflight)
        self.assertIn("globals().get('SETUP_PREVIEW_MODE') != 'FULL'",live)
        self.assertIn("'SETUP_PREVIEW_MODE','SETUP_PREVIEW_SIZE'",setup)
        compile(preflight,"read-only-preflight.py","exec")
        compile(live,"resumable-live.py","exec")

    def test_notebook_preflight_compiles_and_before_live_cell(self):
        p=Path(__file__).with_name("hobby_corner_product_migration.ipynb")
        cells=json.loads(p.read_text(encoding="utf8"))["cells"]
        ids=[c.get("metadata",{}).get("id") for c in cells]
        self.assertLess(ids.index("full-import-preflight-readonly"),ids.index("resumable-import-v78"))
        source="".join(cells[ids.index("full-import-preflight-readonly")]["source"])
        compile(source,"full-import-preflight-readonly.py","exec")
        self.assertIn("historical_product_holds",source)
        self.assertIn("require_live_source",source)


if __name__=="__main__":
    unittest.main()
