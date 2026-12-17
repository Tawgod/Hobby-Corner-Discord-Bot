import unittest
import pandas as pd
from analysis import analyze_candidates
from reference_policy import verified_other,approved_missing_category_mappings,unassign_missing_brands
from test_harness import build_standard_family_payload

class ReferencePolicyTests(unittest.TestCase):
    def categories(self):
        return pd.DataFrame([{"Level 1":"General","Level 2":"No Category","Level 3":"","UUID":"other-id"}])
    def test_other_requires_unique_leaf(self):
        f=self.categories()
        self.assertEqual(verified_other(f,"General > No Category"),"General > No Category")
        self.assertEqual(verified_other(pd.concat([f,f.assign(UUID="duplicate")]),"General > No Category"),"")
        self.assertEqual(verified_other(pd.concat([f,f.assign(**{"Level 3":"Child","UUID":"child"})]),"General > No Category"),"")
    def test_missing_mapping_redirects_only_when_verified(self):
        f=self.categories()
        m={("d","c"):{"path":"General > Missing","levels":["General","Missing"]}}
        new,old=approved_missing_category_mappings(m,f,verified_other(f,"General > No Category"))
        self.assertEqual(new[("d","c")]["path"],"General > No Category")
        self.assertEqual(old[("d","c")],"General > Missing")
        self.assertEqual(approved_missing_category_mappings(m,f,"")[0],m)
    def test_category_fallback_preserves_exclusions(self):
        rows=pd.DataFrame([{"RMS_SKU":"A","RMS_Quantity":1,"RMS_Department":"Unknown","RMS_Category":"Unknown","RMS_Supplier":"","RMS_Description":"A"},
                           {"RMS_SKU":"B","RMS_Quantity":0,"RMS_Department":"Unknown","RMS_Category":"Unknown","RMS_Supplier":"","RMS_Description":"B"},
                           {"RMS_SKU":"C","RMS_Quantity":1,"RMS_Department":"Homebrew","RMS_Category":"Unknown","RMS_Supplier":"","RMS_Description":"C"}])
        out=analyze_candidates(rows,{}, {},approved_category_fallback="General > No Category")
        self.assertEqual(out["migration_status"].tolist(),["READY","EXCLUDE","EXCLUDE"])
        self.assertEqual(out.iloc[0]["LS_Category_Path"],"General > No Category")
        self.assertTrue(out.iloc[0]["Category_Mapped"])
        self.assertEqual(out["Opening_Inventory_To_Import"].sum(),0)
    def test_missing_brand_is_omitted_not_recovered_from_source(self):
        rows=pd.DataFrame([{"RMS_SKU":"A","RMS_Description":"A","LS_Category_Path":"General > No Category","LS_Supplier":"Other","Brand":"Missing","LS_Brand":"Missing","migration_status":"READY","Migration_Review_Flags":""},
                           {"RMS_SKU":"B","Brand":"Duplicate","LS_Brand":"Duplicate","migration_status":"READY","Migration_Review_Flags":""}])
        audit=pd.DataFrame([{"Brand Name":"Missing","Status":"NAME_NOT_FOUND"},{"Brand Name":"Duplicate","Status":"DUPLICATE_LIVE_NAME"}])
        cache={"missing":"stale","duplicate":"stale"}
        out=unassign_missing_brands(rows,cache,audit)
        payload=build_standard_family_payload(out.iloc[0],{"general > no category":"cat"},{"other":"sup"},cache)
        self.assertNotIn("brand_id",payload)
        self.assertTrue(out.iloc[0]["Brand_Mapped"])
        self.assertFalse(out.iloc[1]["Brand_Mapped"])
        self.assertEqual(cache,{})
