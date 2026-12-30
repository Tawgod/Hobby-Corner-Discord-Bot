import unittest
from datetime import datetime,timezone
import pandas as pd
from unittest.mock import patch
from supplemental_migration import normalize_sku,plan_candidates

class SupplementalTests(unittest.TestCase):
    def setUp(self):
        self.row={"RMS_ItemID":"1","RMS_SKU":"K+S/001","RMS_Description":"Tube",
            "RMS_Quantity":"3","DateCreated":"2020-01-01","migration_status":"EXCLUDE","LastSold":"2020-01-01",
            "LastReceived":"2020-01-01","Category_Mapped":True,"Supplier_Mapped":True,
            "LS_Category_Path":"General > No Category","LS_Supplier":"Other",
            "proposed_reorder_point":8,"proposed_restock_level":12}
        self.now=datetime(2026,12,30,tzinfo=timezone.utc)
    def run_plan(self,rows=None,flags=None,held=(),ids=(),live=None):
        source=pd.DataFrame(rows or [self.row])
        verification=pd.DataFrame([{"RMS Item ID":x,"Verification":"MISSING_NOT_ELIGIBLE"} for x in source.RMS_ItemID])
        def builder(frame,*args,**kwargs):
            r=frame.iloc[0]
            return pd.DataFrame([{"SKU":r.RMS_SKU,"Supplier UUID":"s","Category UUID":"c",
                "Reorder Point Proposed":r.proposed_reorder_point,"Restock Level Proposed":r.proposed_restock_level}]),[{"name":"Tube"}]
        with patch("supplemental_migration.build_test_preview",side_effect=builder):
            return plan_candidates(source,verification,live or [{"id":"live","sku":"unrelated","product_codes":[]}],
                flags or [["RMS Item ID","SKU","Review Status"]],pd.DataFrame(columns=["SKU"]),held,
                category_uuid_map={},supplier_uuid_map={},brand_uuid_map={},default_weight_unit="LB",
                attempted_ids=ids,now=self.now)
    def test_normalize_and_zero_reorder(self):
        self.assertEqual(normalize_sku("K+S&/001"),"KS-001")
        report,preview,payload=self.run_plan()
        self.assertEqual(preview.iloc[0]["SKU"],"KS-001")
        self.assertEqual(preview.iloc[0]["Original RMS SKU"],"K+S/001")
        self.assertEqual(preview.iloc[0]["Reorder Point Proposed"],0)
        self.assertEqual(preview.iloc[0]["Restock Level Proposed"],0)
        self.assertIn("Aging Stock",payload[0]["_migration_flags"])
    def test_original_hold_and_stable_id(self):
        for kwargs in ({"held":["K+S/001"]},{"ids":["1"]}):
            report,preview,_=self.run_plan(**kwargs)
            self.assertTrue(preview.empty)
            self.assertIn("Historical write",report.iloc[0].Detail)
    def test_manual_exclusion(self):
        report,preview,_=self.run_plan(flags=[["RMS Item ID","SKU","Review Status"],["1","old","Do Not Migrate"]])
        self.assertTrue(preview.empty)
        self.assertIn("Explicit Do Not Migrate",report.iloc[0].Detail)
    def test_live_alias_collision(self):
        report,preview,_=self.run_plan(live=[{"id":"live","sku":"other","product_codes":[{"code":"KS-001"}]}])
        self.assertTrue(preview.empty)
        self.assertIn("collision",report.iloc[0].Detail)
    def test_source_collision(self):
        other=dict(self.row,RMS_ItemID="2",RMS_SKU="KS-001")
        report,preview,_=self.run_plan(rows=[self.row,other])
        self.assertTrue(preview.empty)
    def test_zero_negative_and_invalid_stock_never_selected(self):
        for qty in ("0","-1","","NaN","Infinity","bad"):
            _,preview,_=self.run_plan(rows=[dict(self.row,RMS_Quantity=qty)])
            self.assertTrue(preview.empty,qty)

    def test_positive_stock_without_sku_change_is_considered(self):
        _,preview,_=self.run_plan(rows=[dict(self.row,RMS_SKU="ABC123",migration_status="READY")])
        self.assertEqual(len(preview),1)
        self.assertEqual(preview.iloc[0]["Reorder Point Proposed"],0)

    def test_cutoff(self):
        report,preview,_=self.run_plan(rows=[dict(self.row,DateCreated="2026-12-26")])
        self.assertTrue(preview.empty)
        self.assertIn("post-cutoff",report.iloc[0].Detail)

if __name__=="__main__":
    unittest.main()
