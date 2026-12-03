"""Synthetic regression tests: no Sheets, RMS database or Lightspeed writes."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import pandas as pd

from preflight import REQUIRED_COLUMNS, scan, render_report, fetch_brand_catalog, live_catalog, index_rows, normalize_api_domain, read_preflight_source, read_workbook, generate_report


def fixtures():
    tabs = {
        "Mapping": pd.DataFrame([["Trains","HO","Hobby","Trains","HO"]], columns=["RMS Department","RMS Category","LS Level 1","LS Level 2","LS Level3"]),
        "Supplier ID Map": pd.DataFrame([["Known","s1"],["Other","s0"],["ESTES","s2"]], columns=["Supplier Name","Supplier UUID"]),
        "Brand ID Map": pd.DataFrame([["Known Brand","b1"]], columns=["Brand Name","Brand UUID"]),
        "Brands": pd.DataFrame([["Known Brand","Alias"]], columns=["Clean Brand Name","Combine"]),
        "Cat ID": pd.DataFrame([["Hobby","Trains","HO","c1"]], columns=["Level 1","Level 2","Level 3","UUID"]),
    }
    catalog = {"Supplier": index_rows([("Known","s1"),("Other","s0"),("ESTES","s2"),("New Live","s3")]),
               "Manufacturer": index_rows([("Known Brand","b1")]),
               "Category": index_rows([("Hobby > Trains > HO","c1")])}
    def item(i, supplier="Known", sid="1", brand="Alias", cat="HO", qty="1", sku=None, upc=""):
        return {**dict.fromkeys(REQUIRED_COLUMNS,""), "RMS_ItemID":str(i), "RMS_SKU":sku or f"SKU-{i}",
                "RMS_Description":f"Product {i}", "RMS_Supplier":supplier, "RMS_SupplierID":sid,
                "RMS_Department":"Trains", "RMS_DepartmentID":"10","RMS_Category":cat,
                "RMS_CategoryID":"20" if cat=="HO" else "21","Brand":brand,
                "RMS_Quantity":qty,"RMS_ReorderPoint":"0","RMS_RestockLevel":"0","RMS_UPC":upc,
                "RetailPrice":"10","Cost":"5"}
    return tabs,catalog,item


class PreflightTests(unittest.TestCase):
    def test_hide_verified_and_group_duplicate_discrepancy(self):
        tabs,cat,item=fixtures()
        rows=pd.DataFrame([item(1),item(2,"Missing","9"),item(3," Missing ","9"),item(4,"New Live","8")])
        r=scan(rows,tabs,cat,verified_live=True)
        review=[g for g in r["groups"] if g["state"]=="NEEDS_REVIEW"]
        self.assertEqual(len(review),1)
        self.assertEqual(review[0]["kind"],"Supplier")
        self.assertEqual(review[0]["candidate_count"],2)
        self.assertEqual(review[0]["source_key"],["9","missing"])
        self.assertTrue(any(g["source"]=="New Live" and g["state"]=="RESOLVED" for g in r["groups"]))
        self.assertIn({"name":"New Live","uuid":"s3"},r["options"]["Supplier"])

    def test_only_lightspeed_store_host_accepted(self):
        self.assertEqual(normalize_api_domain("https://Test-Shop.retail.lightspeed.app/"), "test-shop")
        self.assertEqual(normalize_api_domain("test-shop"), "test-shop")
        for bad in ("https://other.example", "http://test-shop.retail.lightspeed.app",
                    "https://test-shop.retail.lightspeed.app.evil.example", "test-shop/path",
                    "https://test-shop.retail.lightspeed.app@evil.example"):
            with self.subTest(domain=bad):
                with self.assertRaises(RuntimeError):
                    normalize_api_domain(bad)

    def test_historical_without_manifest_and_optional_fields(self):
        tabs, cat, item = fixtures()
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"old.csv"
            pd.DataFrame([item(1,sku="00123")]).drop(columns=["RMS_UPC","RMS_Aliases"]).to_csv(path,index=False)
            with self.assertRaises(RuntimeError):
                read_preflight_source(path)
            frame,meta=read_preflight_source(path,historical_test=True)
            self.assertEqual(frame.at[0,"RMS_SKU"],"00123")
            self.assertEqual(meta["source_mode"],"HISTORICAL_NO_MANIFEST")
            self.assertIn("RMS_UPC", " ".join(meta["source_warnings"]))
            pd.DataFrame([item(1)]).drop(columns=["RMS_Quantity"]).to_csv(path,index=False)
            with self.assertRaisesRegex(RuntimeError,"RMS_Quantity"):
                read_preflight_source(path,historical_test=True)

    def test_old_manifest_allowed_but_bad_hash_rejected(self):
        from test_v70 import export
        _,_,item=fixtures()
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"old.csv"
            export(path,pd.DataFrame([item(1)]),age_hours=48)
            with self.assertRaises(RuntimeError):read_preflight_source(path)
            _,meta=read_preflight_source(path,historical_test=True)
            self.assertEqual(meta["source_mode"],"HISTORICAL_MANIFEST_VERIFIED")
            path.write_bytes(path.read_bytes()+b"\n")
            with self.assertRaises(RuntimeError):read_preflight_source(path,historical_test=True)

    def test_historical_full_report_from_workbook(self):
        from openpyxl import Workbook
        tabs,_,item=fixtures()
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            book=Workbook();book.remove(book.active)
            for name,df in tabs.items():
                sheet=book.create_sheet(name);sheet.append(df.columns.tolist())
                for row in df.itertuples(index=False,name=None):sheet.append(list(row))
            wb=root/"mapping.xlsx";book.save(wb)
            src=root/"old.csv";pd.DataFrame([item(1),item(2,"Missing","9")]).to_csv(src,index=False)
            report=generate_report(src,wb,root/"review.html",historical_test=True)
            self.assertEqual(report["products"],2)
            self.assertEqual(report["source_mode"],"HISTORICAL_NO_MANIFEST")
            self.assertIn("HISTORICAL_NO_MANIFEST",(root/"review.html").read_text())
            self.assertTrue(any(g["source"]=="Missing" and g["state"]=="NEEDS_REVIEW" for g in report["groups"]))

    def test_cached_mode_not_live_verified(self):
        tabs,cat,item=fixtures()
        r=scan(pd.DataFrame([item(1)]),tabs,cat)
        self.assertFalse(r["verified_live"])
        self.assertEqual({g["state"] for g in r["groups"]},{"CACHED"})

    def test_stale_duplicate_unmapped_and_excluded(self):
        tabs,cat,item=fixtures()
        cat["Supplier"]["known"]=[("different","Known")]
        cat["Supplier"]["new live"].append(("duplicate","New Live"))
        r=scan(pd.DataFrame([item(1),item(2,"New Live","8"),item(3,cat="New Cat"),item(4,"Missing","9",qty="0")]),tabs,cat,verified_live=True)
        issues=[g for g in r["groups"] if g["state"]=="NEEDS_REVIEW"]
        self.assertTrue(any(g["reason"]=="Stale cached UUID" for g in issues))
        self.assertTrue(any(g["reason"]=="Duplicate exact live supplier name" for g in issues))
        self.assertTrue(any(g["kind"]=="Category" and g["source"].endswith("New Cat") for g in issues))
        self.assertTrue(any(g["source"]=="Missing" and g["candidate_count"]==0 for g in issues))
        self.assertNotIn("New Live",[o["name"] for o in r["options"]["Supplier"]])

    def test_special_supplier_and_source_collision(self):
        tabs,cat,item=fixtures()
        rows=pd.DataFrame([item(1,"Horizon Hobby Rockets","77","Estes",sku="SKU-1",upc="001234"),
                           item(2,"Horizon Hobby Rockets","77","Alias",sku="SKU-2",upc="001234")])
        r=scan(rows,tabs,cat,verified_live=True)
        self.assertEqual({g["target"] for g in r["groups"] if g["kind"]=="Supplier"},{"ESTES","Other"})
        group=next(g for g in r["groups"] if g["reason"].startswith("Source code shared"))
        self.assertEqual(group["source"],"001234")
        self.assertEqual(group["candidate_count"],2)

    def test_duplicate_ids_and_conflicting_aliases_fail_closed(self):
        tabs,cat,item=fixtures()
        with self.assertRaises(RuntimeError):
            scan(pd.DataFrame([item(1),item(1)]),tabs,cat)
        tabs["Brands"]=pd.DataFrame([["A","Alias"],["B","Alias"]],columns=["Clean Brand Name","Combine"])
        with self.assertRaises(RuntimeError):
            scan(pd.DataFrame([item(1)]),tabs,cat)

    def test_html_inert_source_text_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"report.html"
            render_report({"source":"</script><script>alert(1)</script>"},path)
            self.assertNotIn("</script><script>alert(1)",path.read_text())
            self.assertIn("\\u003c/script",path.read_text())
            with self.assertRaises(FileExistsError):
                render_report({},path)

    @patch("preflight.audit_and_reconcile_category_catalog")
    @patch("preflight.fetch_brand_catalog")
    @patch("preflight.fetch_live_supplier_catalog")
    def test_live_adapter_category_create_false(self,supplier,brand,category):
        tabs,cat,_=fixtures()
        supplier.return_value=cat["Supplier"]
        brand.return_value=cat["Manufacturer"]
        category.return_value=(pd.DataFrame(),tabs["Cat ID"])
        result=live_catalog(tabs,api_domain="mock",token="mock")
        self.assertEqual(result,cat | {"Supplier":cat["Supplier"]})
        self.assertIs(category.call_args.kwargs["create_missing"],False)

    @patch("requests.post",side_effect=AssertionError("write forbidden"))
    @patch("requests.get")
    def test_brand_get_only_pagination(self,get,post):
        def response(data):
            r=Mock(ok=True);r.json.return_value={"data":data};return r
        get.side_effect=[response([{"name":"A","id":"a","version":1}]),
                         response([{"name":"B","id":"b","version":2}]),response([])]
        self.assertEqual(fetch_brand_catalog(api_domain="mock",token="mock"),{"a":[("a","A")],"b":[("b","B")]})
        self.assertEqual([c.kwargs["params"].get("after") for c in get.call_args_list],[None,1,2])
        post.assert_not_called()


if __name__=="__main__":
    unittest.main()
