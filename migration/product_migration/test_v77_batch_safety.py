import tempfile,json,unittest
from pathlib import Path
from batch_safety import journal_state,snapshot_results,append_unique_history
import pandas as pd
class Sheet:
    def __init__(self): self.rows=[]
    def get_all_values(self): return self.rows
    def update(self,rows,cell):
        if cell!="A1": raise ValueError(cell)
        if self.rows: self.rows[0]=list(rows[0])
        else: self.rows=[list(rows[0])]
    def append_rows(self,rows,**kwargs): self.rows.extend(rows)
class Tests(unittest.TestCase):
    def test_incomplete_intent(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"a.jsonl"
            x={"store":"https://example.retail.lightspeed.app","source_sha256":"abc","run_id":"a"}
            p.write_text("\n".join(json.dumps(i) for i in [{"event":"START",**x},{"event":"PRODUCT_INTENT","SKU":"A",**x}])+"\n")
            self.assertEqual(journal_state(p)["incomplete"],["A"])
    def test_immutable_snapshot(self):
        with tempfile.TemporaryDirectory() as d:
            snapshot_results(d,"a.jsonl",pd.DataFrame([{"SKU":"A"}]))
            with self.assertRaises(FileExistsError):
                snapshot_results(d,"a.jsonl",pd.DataFrame([{"SKU":"A"}]))
    def test_history_retry(self):
        w=Sheet();f=pd.DataFrame([{"Run ID":"r","SKU":"x"},{"Run ID":"r","SKU":"y"}])
        self.assertEqual(append_unique_history(w,f,1),2)
        self.assertEqual(append_unique_history(w,f,1),0)
