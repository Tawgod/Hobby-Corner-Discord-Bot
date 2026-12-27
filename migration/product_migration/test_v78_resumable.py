import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

import resumable_import as ri


class ResumableImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = self.temp.name
        self.store = "https://example.retail.lightspeed.app"
        self.source = "f" * 64
        self.approved = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
        self.preview = pd.DataFrame([
            {"Run ID": "TEST-PLAN-X", "SKU": "A", "RMS Item ID": "1", "Name": "Product A"},
            {"Run ID": "TEST-PLAN-X", "SKU": "B", "RMS Item ID": "2", "Name": "Product B"},
            {"Run ID": "TEST-PLAN-X", "SKU": "C", "RMS Item ID": "3", "Name": "Product C"},
        ])
        self.payloads = [{"name": f"Product {letter}"} for letter in "ABC"]
        self.manifest = {"csv_sha256": self.source, "generated_at_utc": self.approved.isoformat()}

    def make_plan(self):
        return ri.create_plan(self.root, store=self.store, source_hash=self.source,
                              preview=self.preview, payloads=self.payloads,
                              manifest=self.manifest, approved_at=self.approved)

    def load(self, path):
        return ri.load_plan(path, store=self.store, source_hash=self.source,
                            now=self.approved + timedelta(hours=8))

    def journal(self, plan, events):
        folder = Path(self.root) / "Migration Checkpoints"
        context = {k: plan[k] for k in ("store", "source_sha256", "run_id")}
        path = folder / f"session-{len(list(folder.glob('session-*.jsonl')))}.jsonl"
        records = [{"event": "START", **context}]
        records += [{"event": event, "SKU": sku, **context, **({"receipt": receipt} if receipt is not None else {})}
                    for event, sku, receipt in events]
        path.write_text("\n".join(json.dumps(x) for x in records) + "\n")
        return path

    def test_create_load_and_resume_after_six_hours(self):
        plan = self.load(self.make_plan())
        self.assertEqual(len(ri.select_chunk(ri.audit_sessions(self.root, plan), 2)), 2)
        self.assertEqual(len(ri.find_plans(self.root, store=self.store, source_hash=self.source, now=self.approved + timedelta(hours=8))), 1)
        self.assertRaises(ValueError, ri.select_chunk, ri.audit_sessions(self.root, plan), 1001)

    def test_resume_skips_verified_but_blocks_uncertain(self):
        plan = self.load(self.make_plan())
        self.journal(plan, [
            ("PRODUCT_INTENT", "A", None),
            ("PRODUCT_RECEIPT", "A", {"Status": "CREATED", "Product Fields Verified": True, "Product ID": "uuid-a"}),
            ("PRODUCT_INTENT", "B", None),
        ])
        audit = ri.audit_sessions(self.root, plan)
        self.assertEqual(list(audit["completed"]), ["a"])
        self.assertEqual(audit["blocked"], {"b": "INTENT_WITHOUT_RECEIPT"})
        self.assertEqual([x["preview"]["SKU"] for x in audit["pending"]], ["C"])

    def test_unverified_receipt_not_replayed(self):
        plan = self.load(self.make_plan())
        self.journal(plan, [
            ("PRODUCT_INTENT", "A", None),
            ("PRODUCT_RECEIPT", "A", {"Status": "ERROR", "Product Fields Verified": False}),
        ])
        self.assertEqual(ri.audit_sessions(self.root, plan)["blocked"]["a"], "UNVERIFIED_RECEIPT")

    def test_duplicate_intent_across_sessions_stops(self):
        plan = self.load(self.make_plan())
        self.journal(plan, [("PRODUCT_INTENT", "A", None)])
        self.journal(plan, [("PRODUCT_INTENT", "A", None)])
        with self.assertRaisesRegex(RuntimeError, "Repeated attempted"):
            ri.audit_sessions(self.root, plan)

    def test_plan_tamper_and_wrong_store_rejected(self):
        path = self.make_plan()
        original = path.read_text()
        record = json.loads(original)
        record["rows"][0]["preview"]["SKU"] = "CHANGED"
        path.write_text(json.dumps(record))
        with self.assertRaisesRegex(RuntimeError, "changed"):
            self.load(path)
        # Restore the immutable fixture before testing the store mismatch.
        path.write_text(original)
        with self.assertRaisesRegex(RuntimeError, "mismatch"):
            ri.load_plan(path, store="wrong.retail.lightspeed.app", source_hash=self.source,
                         now=self.approved + timedelta(hours=1))

    def test_expired_plan_rejected(self):
        path = self.make_plan()
        with self.assertRaisesRegex(RuntimeError, "expired"):
            ri.load_plan(path, store=self.store, source_hash=self.source,
                         now=self.approved + timedelta(hours=37))

    def test_resumable_reorder_tracks_verified_and_uncertain(self):
        self.preview["Reorder Point Proposed"] = [1, 2, 3]
        self.preview["Restock Level Proposed"] = [5, 6, 7]
        plan = self.load(self.make_plan())
        self.journal(plan, [
            ("PRODUCT_INTENT", "A", None),
            ("PRODUCT_RECEIPT", "A", {"Status": "CREATED", "Product Fields Verified": True, "Product ID": "uuid-a"}),
            ("PRODUCT_INTENT", "B", None),
            ("PRODUCT_RECEIPT", "B", {"Status": "CREATED", "Product Fields Verified": True, "Product ID": "uuid-b"}),
        ])
        products = ri.audit_sessions(self.root, plan)
        initial = ri.audit_reorders(self.root, plan, products)
        self.assertEqual([x["preview"]["SKU"] for x in initial["pending"]], ["A", "B"])
        self.journal(plan, [
            ("REORDER_INTENT", "A", None),
            ("REORDER_RECEIPT", "A", {"Status": "VERIFIED", "Verified": True, "Inventory Unchanged": True, "Product ID": "uuid-a"}),
            ("REORDER_INTENT", "B", None),
        ])
        state = ri.audit_reorders(self.root, plan, products)
        self.assertEqual(list(state["completed"]), ["a"])
        self.assertEqual(state["blocked"], {"b": "REORDER_INTENT_WITHOUT_RECEIPT"})
        self.assertEqual(state["pending"], [])

    def test_reorder_rejects_unverified_product(self):
        plan = self.load(self.make_plan())
        self.journal(plan, [("REORDER_INTENT", "A", None)])
        with self.assertRaisesRegex(RuntimeError, "without verified product"):
            ri.audit_reorders(self.root, plan, ri.audit_sessions(self.root, plan))

    def test_resumable_notebook_cells_compile_and_default_off(self):
        notebook = json.loads((Path(__file__).parent / "hobby_corner_product_migration.ipynb").read_text(encoding="utf-8"))
        codes = {c.get("metadata", {}).get("id"): "".join(c.get("source", [])) for c in notebook["cells"]}
        for cell_id in ("resumable-import-v78", "resumable-reorder-v78"):
            self.assertIn(cell_id, codes)
            compile(codes[cell_id], f"{cell_id}.py", "exec")
        configuration = "".join(notebook["cells"][1]["source"])
        self.assertIn("ENABLE_RESUMABLE_IMPORT = False", configuration)
        self.assertIn("ENABLE_RESUMABLE_REORDER = False", configuration)
        self.assertIn("PREPARE_FULL_IMPORT_PREVIEW = False", configuration)

    def test_previous_plan_uncertain_intent_survives_new_plan(self):
        old = self.load(self.make_plan())
        self.journal(old, [("PRODUCT_INTENT", "B", None)])
        # A new plan with a different Run ID must still hold the old uncertain SKU.
        self.preview["Run ID"] = "TEST-PLAN-NEXT"
        newer = self.load(self.make_plan())
        self.assertEqual(len(ri.audit_sessions(self.root, newer)["pending"]), 3)
        holds = ri.historical_product_holds(self.root, store=self.store)
        self.assertIn("b", holds)
        self.assertNotIn("a", holds)

    def test_historical_held_error_receipt(self):
        old = self.load(self.make_plan())
        self.journal(old, [
            ("PRODUCT_INTENT", "A", None),
            ("PRODUCT_RECEIPT", "A", {"Status": "ERROR", "Product Fields Verified": False}),
            ("PRODUCT_INTENT", "B", None),
            ("PRODUCT_RECEIPT", "B", {"Status": "CREATED", "Product Fields Verified": True, "Product ID": "uuid-b"}),
        ])
        holds = ri.historical_product_holds(self.root, store=self.store)
        self.assertIn("a", holds)
        self.assertNotIn("b", holds)

    def test_locked_source_hash(self):
        plan = self.load(self.make_plan())
        config = {"RMS_DRIVE_FILE": "dummy", "source_hash": self.source}
        def validator(path, *, max_age_hours, require_manifest):
            self.assertIsNone(max_age_hours)
            self.assertTrue(require_manifest)
            return {"csv_sha256": self.source}
        self.assertEqual(ri.verify_locked_source(config, validator, plan)["csv_sha256"], self.source)
        with self.assertRaisesRegex(RuntimeError, "changed"):
            ri.verify_locked_source(config, lambda *a, **k: {"csv_sha256": "bad"}, plan)


if __name__ == "__main__":
    unittest.main()
