import tempfile
import unittest
from unittest.mock import Mock, patch
import pandas as pd
from migration_rehearsal import Checkpoint, grouped_mapping_review, refresh_flag_status, tracking_preview, repair_tracking
from test_harness import execute_controlled_batch

class RehearsalTests(unittest.TestCase):
    def test_grouped_excludes_discontinued(self):
        df=pd.DataFrame([dict(migration_status=s,RMS_Supplier="A",LS_Supplier="Other",Supplier_Discovery_Status="UNMAPPED_FALLBACK",Supplier_Mapped=True,Brand="B",LS_Brand="B",Brand_Mapped=False) for s in ["REVIEW","EXCLUDE","READY"]])
        a,b=grouped_mapping_review(df)
        self.assertEqual(a.iloc[0].Total,2)
        self.assertEqual(b.iloc[0].Total,2)
    def test_flags_preserve_notes_and_manual_status(self):
        old=pd.DataFrame({"SKU":["a","b","c","d"],"Flag Type":["x"]*4,"Review Status":["Needs Review","Approved","Resolved — No Longer Detected","Needs Review"],"Resolved At":["","","old",""],"Review Notes":["note"]*4})
        out=refresh_flag_status(old,{"c||x"},{"a","b","c"},now="today")
        self.assertEqual(out["Review Status"].tolist(),["Resolved — No Longer Detected","Approved","Needs Review","Needs Review"])
        self.assertEqual(out["Review Notes"].tolist(),["note"]*4)
    @patch("test_harness.find_picture_path",return_value=None)
    @patch("test_harness.execute_controlled_product_write",return_value={"SKU":"001","Status":"CREATED"})
    def test_checkpoint_order_and_failure(self,write,picture):
        with tempfile.TemporaryDirectory() as td:
            journal=Checkpoint(td,store="store",source_hash="hash",run_id="r")
            preview=pd.DataFrame([{"SKU":"001"}])
            execute_controlled_batch(preview,[{}],api_domain="mock",token="mock",checkpoint=journal)
            self.assertEqual(len(journal.path.read_text().splitlines()),3)
            fail=Mock(side_effect=OSError("disk full"))
            write.reset_mock()
            with self.assertRaises(OSError):
                execute_controlled_batch(preview,[{}],api_domain="mock",token="mock",checkpoint=fail)
            write.assert_not_called()
    @patch("migration_rehearsal.detail",return_value={"has_inventory":False})
    def test_detail_ownership(self,detail):
        report=pd.DataFrame([{"SKU":"a","Product ID":"p","Historical IDs":"p","Verification":"PRESENT_FIELD_REVIEW","Field Differences":"inventory tracking","Unavailable Fields":""},{"SKU":"b","Product ID":"q","Historical IDs":"","Verification":"PRESENT_FIELD_REVIEW","Field Differences":"inventory tracking","Unavailable Fields":""}])
        out=tracking_preview(report,api_domain="store",token="mock")
        self.assertEqual(out.Status.tolist(),["REPAIR_ELIGIBLE","HOLD_NOT_MIGRATION_OWNED"])
    @patch("migration_rehearsal.requests.put")
    @patch("migration_rehearsal.inventory_levels",return_value={"outlet":1})
    @patch("migration_rehearsal.detail",return_value={"has_inventory":False})
    def test_nonzero_stock_blocks_repair(self,detail,inventory,put):
        preview=pd.DataFrame([{"SKU":"a","Product ID":"p","Migration ID Match":True,"Status":"REPAIR_ELIGIBLE"}])
        with self.assertRaisesRegex(RuntimeError,"nonzero"):
            repair_tracking(preview,["a"],api_domain="store",token="mock",checkpoint=Mock())
        put.assert_not_called()
