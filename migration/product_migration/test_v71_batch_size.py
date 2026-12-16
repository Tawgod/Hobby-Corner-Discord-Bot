"""Offline tests for the opt-in bounded or full eligible batch selector."""
import unittest
import pandas as pd
from test_harness import select_test_batch, execute_controlled_batch, apply_controlled_reorder_batch
from unittest.mock import patch


class BatchSizingTests(unittest.TestCase):
    def fixture(self):
        rows=[dict(RMS_SKU=f"{i:05}", migration_status="READY", Category_Mapped=True, Supplier_Mapped=True) for i in range(130)]
        rows.extend([
            dict(RMS_SKU="review",migration_status="REVIEW",Category_Mapped=True,Supplier_Mapped=True),
            dict(RMS_SKU="exclude",migration_status="EXCLUDE",Category_Mapped=True,Supplier_Mapped=True),
            dict(RMS_SKU="unmapped",migration_status="READY",Category_Mapped=False,Supplier_Mapped=True),
            dict(RMS_SKU="supplier",migration_status="READY",Category_Mapped=True,Supplier_Mapped=False),
            dict(RMS_SKU="",migration_status="READY",Category_Mapped=True,Supplier_Mapped=True),
            dict(RMS_SKU="DUP",migration_status="READY",Category_Mapped=True,Supplier_Mapped=True),
            dict(RMS_SKU="dup",migration_status="READY",Category_Mapped=True,Supplier_Mapped=True),
        ])
        return pd.DataFrame(rows)

    def test_all_eligible_preserves_codes_and_exclusions(self):
        frame=self.fixture()
        batch=select_test_batch(frame,size=None,exclude_skus=["00000"])
        self.assertEqual(len(batch),129)
        self.assertEqual(batch.RMS_SKU.tolist(),[f"{i:05}" for i in range(1,130)])
        self.assertNotIn("_sku",batch.columns)

    def test_bounded_sample_still_works(self):
        self.assertEqual(len(select_test_batch(self.fixture().iloc[:130],size=75,random_seed=1)),75)

    def test_bad_limits_rejected(self):
        for size in (0,-1,True,1.5):
            with self.subTest(size=size), self.assertRaises(ValueError):
                select_test_batch(self.fixture(),size=size)

    @patch("test_harness.find_picture_path",return_value=None)
    @patch("test_harness.execute_controlled_product_write",return_value={"Status":"CREATED"})
    def test_unlimited_writer_dispatches_full_preview(self,write,picture):
        preview=pd.DataFrame([{"Run ID":"test"}]*75)
        payloads=[{"sku":str(i)} for i in range(75)]
        with self.assertRaises(ValueError):
            execute_controlled_batch(preview,payloads,api_domain="mock",token="mock",max_writes=50)
        write.assert_not_called()
        result=execute_controlled_batch(preview,payloads,api_domain="mock",token="mock",max_writes=None)
        self.assertEqual(write.call_count,75)
        self.assertEqual(len(result),75)

    @patch("test_harness.set_and_verify_reorder_points",return_value={"Verified":True})
    def test_unlimited_reorder_dispatch(self,write):
        rows=pd.DataFrame([{"SKU":str(i),"Product ID":str(i),"Reorder Point Proposed":1,"Restock Level Proposed":2} for i in range(75)])
        with self.assertRaises(ValueError):
            apply_controlled_reorder_batch(rows,api_domain="mock",token="mock",outlet_id="mock",max_writes=50)
        write.assert_not_called()
        self.assertEqual(len(apply_controlled_reorder_batch(rows,api_domain="mock",token="mock",outlet_id="mock",max_writes=None)),75)
        self.assertEqual(write.call_count,75)
