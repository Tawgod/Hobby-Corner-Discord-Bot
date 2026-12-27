import unittest
import pandas as pd
from error_report import error_rows, summarize_error, BASE, VISIBLE, _read_rows_as_text


class ErrorArchiveTests(unittest.TestCase):
    def setUp(self):
        self.plan = {
            "run_id": "TEST-BATCH", "store": "store", "source_sha256": "x"*64,
            "sha256": "z"*64, "approved_utc": "2026-12-27T00:00:00Z",
            "rows": [
                {"preview":{"SKU":"DUB932","Name":"Same Name","RMS Item ID":"17",
                            "Retail":"10.00","Supplier UUID":"SUP1","Picture Source":"foo.jpg"},
                 "payload":{"name":"Same Name","products":[{"codes":[{"type":"CUSTOM","code":"DUB932"}]}]}},
                {"preview":{"SKU":"DUB934","Name":"Same Name","RMS Item ID":"18",
                            "Retail":"11.00","Supplier UUID":"SUP2","Picture Source":"bar.jpg"},
                 "payload":{"name":"Same Name","products":[{"codes":[{"type":"CUSTOM","code":"DUB934"}]}]}}
            ]
        }
        self.history = [
            {"SKU":"DUB932","Run ID":"TEST-BATCH","Status":"ERROR",
             "Error":"Create failed 422: name Already exists for your retailer","Product ID":""},
            {"SKU":"DUB934","Run ID":"TEST-BATCH","Status":"ERROR",
             "Error":"Read-back mismatch: supplier","Product ID":"product-uuid"},
            {"SKU":"OTHER","Run ID":"OTHER-RUN","Status":"ERROR","Error":"Ignore"},
        ]

    def test_duplicate_names_stay_separate_and_full_payload_is_preserved(self):
        records = error_rows(self.history,self.plan)
        self.assertEqual(len(records),2)
        self.assertEqual({r["SKU"] for r in records},{"DUB932","DUB934"})
        self.assertEqual({r["Item Name"] for r in records},{"Same Name"})
        self.assertIn('"code":"DUB932"',records[0]["Approved Payload JSON"])
        self.assertIn('"code":"DUB934"',records[1]["Approved Payload JSON"])
        self.assertEqual(records[1]["Preview: Supplier UUID"],"SUP2")
        self.assertEqual(records[0]["Preview: RMS Item ID"],"17")
        self.assertEqual(records[1]["Lightspeed Product ID"],"product-uuid")

    def test_prior_runs_and_manual_review_survive(self):
        prior = [{"SKU":"OLDER","Run ID":"OLD","Item Name":"Prior item","Review Status":"REVIEW LATER",
                  "Approved Payload JSON":'{"name":"prior"}'}]
        records=error_rows(self.history,self.plan,prior_rows=prior)
        self.assertEqual(len(records),3)
        self.assertEqual(records[0]["Review Status"],"REVIEW LATER")
        self.assertEqual(records[0]["Approved Payload JSON"],'{"name":"prior"}')
        records[1]["Review Status"]="DEFER TO PO MANAGER"
        again=error_rows(self.history,self.plan,prior_rows=records)
        self.assertEqual(again[1]["Review Status"],"DEFER TO PO MANAGER")

    def test_only_errors_are_archived(self):
        history=[dict(self.history[0],Status="CREATED")]
        self.assertEqual(error_rows(history,self.plan),[])
        self.assertEqual(VISIBLE,["Item Name","SKU","Issue","Lightspeed Product ID"])
        self.assertIn("Approved Payload JSON",BASE)

    def test_numeric_only_sku_is_never_numericised(self):
        class FakeTab:
            def get_all_values(self):
                return [["SKU","Run ID","Status"],["022646708713","TEST-BATCH","ERROR"]]
        records=_read_rows_as_text(FakeTab())
        self.assertEqual(records[0]["SKU"],"022646708713")

    def test_missing_source_plan_fails_closed(self):
        with self.assertRaisesRegex(RuntimeError,"Missing approved source plan"):
            error_rows([{"SKU":"UNKNOWN","Run ID":"TEST-BATCH","Status":"ERROR"}],self.plan)


if __name__=="__main__":
    unittest.main()
