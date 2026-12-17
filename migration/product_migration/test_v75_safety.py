import unittest
from unittest.mock import Mock
import pandas as pd
from migration_safety import freshness_limit, require_live_source, select_tracking_skus, WRITE_FLAGS

class SafetyTests(unittest.TestCase):
    def test_read_only_and_live(self):
        self.assertEqual(freshness_limit({"MAX_RMS_EXPORT_AGE_HOURS":1000}),96)
        for flag in WRITE_FLAGS:
            self.assertEqual(freshness_limit({flag:True,"MAX_RMS_EXPORT_AGE_HOURS":1000}),6)
    def test_live_source_hash(self):
        v=Mock(return_value={"csv_sha256":"good"})
        config={"RMS_DRIVE_FILE":"test.csv","source_hash":"good"}
        require_live_source(config,v)
        v.assert_called_once_with("test.csv",max_age_hours=6,require_manifest=True)
        with self.assertRaises(RuntimeError):
            require_live_source(dict(config,source_hash="bad"),v)
    def test_tracking_modes(self):
        p=pd.DataFrame({"SKU":list("abcdefgh"),"Status":["REPAIR_ELIGIBLE"]*7+["HOLD"],"Migration ID Match":[True]*6+[False,True]})
        self.assertEqual(select_tracking_skus(p,[],"FIRST_FIVE"),list("abcde"))
        self.assertEqual(select_tracking_skus(p,[],"ALL"),list("abcdef"))
        self.assertEqual(select_tracking_skus(p,["f"],"EXPLICIT"),["f"])
        with self.assertRaises(ValueError):
            select_tracking_skus(p,["g"],"EXPLICIT")
