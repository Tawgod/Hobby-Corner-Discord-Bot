import unittest
import pandas as pd
from migration_safety import select_tracking_skus, periodic_source_guard
from unittest.mock import Mock
class V76Tests(unittest.TestCase):
    def test_batch_cap(self):
        p=pd.DataFrame({"SKU":[str(i) for i in range(30)],"Status":["REPAIR_ELIGIBLE"]*30,"Migration ID Match":[True]*30})
        self.assertEqual(len(select_tracking_skus(p,[]," all ",25)),25)
        with self.assertRaises(ValueError):
            select_tracking_skus(p,[],"ALL",0)
    def test_guard(self):
        v=Mock(return_value={"csv_sha256":"a"})
        check=periodic_source_guard({"RMS_DRIVE_FILE":"x","source_hash":"a"},v)
        check()
        check()
        self.assertEqual(v.call_count,1)
