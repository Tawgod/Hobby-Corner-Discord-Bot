"""Mock-only tests for complete catalog reconciliation and safe history reset."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import pandas as pd
import import_verification as v
from test_harness import build_test_preview


def prod(sku,pid,version=1,codes=(),**extra):
    return dict(id=pid,sku=sku,version=version,product_codes=[{"type":"CUSTOM","code":c} for c in codes],**extra)


def source(*skus):
    return pd.DataFrame([dict(RMS_SKU=s,RMS_ItemID=str(i),RMS_Description="Product "+s,
        RMS_UPC="",RMS_Aliases="",migration_status="READY",Category_Mapped=True,Supplier_Mapped=True,
        LS_Category_Path="General",LS_Supplier="Supplier") for i,s in enumerate(skus)])


def reconcile(src,hist,live):
    return v.reconcile(src,hist,live,category_uuid_map={"general":"cat"},supplier_uuid_map={"supplier":"sup"},
                       brand_uuid_map={},default_weight_unit="LB")


class VerificationTests(unittest.TestCase):
    def test_retries_and_new_items_without_recreating_existing(self):
        old=v.records([["SKU","Status","Product ID"],["0001","CREATED","missing"],["0002","CREATED","present"]])
        report=reconcile(source("0001","0002","0003"),old,[prod("0002","present",name="Product 0002",product_category_id="cat",brand_id=None,supplier_id="sup",is_active=True,has_inventory=True)])
        self.assertEqual(v.eligible_retry_skus(report),{"0001","0003"})
        self.assertEqual(report["Verification"].tolist(),["MISSING_RETRY","VERIFIED","MISSING_NEW"])

    def test_conflicts_are_not_retried(self):
        old=v.records([["SKU","Status","Product ID"],["001","CREATED","moved"],["002","CREATED","old"]])
        src=source("001","002","003","004","005")
        src.loc[2,"RMS_UPC"]="abc"
        src.loc[4,"migration_status"]="REVIEW"
        live=[prod("different","moved"),prod("002","replacement"),prod("x","x",codes=["abc"]),prod("004","four")]
        out=reconcile(src,old,live)
        self.assertEqual(out["Verification"].tolist(),["IDENTITY_REVIEW","IDENTITY_REVIEW","IDENTITY_REVIEW","PRESENT_FIELD_REVIEW","MISSING_NOT_ELIGIBLE"])
        self.assertEqual(v.eligible_retry_skus(out),set())

    def test_duplicate_source_and_case_mismatch(self):
        out=reconcile(source("ABC","abc","001"),v.records([]),[prod("001","p"),prod("ABC","q")])
        self.assertEqual(out["Verification"].tolist()[:2],["IDENTITY_REVIEW"]*2)
        self.assertEqual(v.eligible_retry_skus(out),set())

    def test_recreated_product_with_old_extinct_history_id(self):
        old=v.records([["SKU","Status","Product ID"],["001","CREATED","gone"],["001","CREATED","new"]])
        out=reconcile(source("001"),old,[prod("001","new")])
        self.assertEqual(out.iloc[0]["Verification"],"PRESENT_FIELD_REVIEW")
        self.assertEqual(v.eligible_retry_skus(out),set())

    def test_history_only_missing_never_recreates(self):
        out=reconcile(source("new"),v.records([["SKU","Status","Product ID"],["removed","CREATED","gone"]]),[])
        self.assertEqual(out["Verification"].tolist(),["MISSING_NEW","MISSING_NOT_ELIGIBLE"])

    def test_pagination_requires_explicit_empty_page(self):
        session=Mock()
        def response(rows):
            r=Mock(status_code=200);r.json.return_value={"data":rows};return r
        session.get.side_effect=[response([prod("a","a",7)]),response([prod("b","b",10)]),response([])]
        self.assertEqual(len(v.fetch_catalog(api_domain="store",token="x",session=session,progress=lambda _:None)),2)
        self.assertEqual([c.kwargs["params"]["after"] for c in session.get.call_args_list],[0,7,10])

    def test_partial_catalog_fails_closed(self):
        session=Mock()
        r=Mock(status_code=200);r.json.return_value={"data":[prod("a","a",7)]}
        bad=Mock(status_code=403)
        session.get.side_effect=[r,bad]
        with self.assertRaisesRegex(RuntimeError,"403"):
            v.fetch_catalog(api_domain="store",token="x",session=session,progress=lambda _:None)
        session.get.side_effect=[r,r]
        with self.assertRaises(RuntimeError):
            v.fetch_catalog(api_domain="store",token="x",session=session,progress=lambda _:None)

    def test_empty_preview_is_valid(self):
        frame,payloads=build_test_preview(pd.DataFrame(),{}, {})
        self.assertEqual(payloads,[])
        self.assertIn("Opening Inventory",frame)
        self.assertEqual(frame["Opening Inventory"].sum(),0)

    def test_reset_archive_and_confirm(self):
        sheet=Mock(title="Migration Run History")
        values=[["SKU","Status","Product ID"],["001","CREATED","p"]]
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(ValueError):
                v.archive_and_clear_history(sheet,td,confirmation="no",store="store")
            sheet.batch_clear.assert_not_called()
            sheet.get_all_values.side_effect=[values,values,[values[0]]]
            path=v.archive_and_clear_history(sheet,td,confirmation="ARCHIVE AND CLEAR MIGRATION RUN HISTORY",store="store")
            self.assertTrue(path.is_file())
            self.assertIn('"001"',path.read_text())
            sheet.batch_clear.assert_called_once_with(["A2:C2"])

    def test_reset_refuses_changed_history(self):
        sheet=Mock(title="Migration Run History")
        values=[["SKU","Status","Product ID"],["001","CREATED","p"]]
        sheet.get_all_values.side_effect=[values,values+[["002","CREATED","q"]]]
        with tempfile.TemporaryDirectory() as td, self.assertRaisesRegex(RuntimeError,"changed"):
            v.archive_and_clear_history(sheet,td,confirmation="ARCHIVE AND CLEAR MIGRATION RUN HISTORY",store="store")
        sheet.batch_clear.assert_not_called()
