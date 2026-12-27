"""Durable, bounded RMS product-import plans for Colab restarts.

No automatic replay of a SKU with an attempted write or an uncertain receipt.
Only an approved immutable snapshot can be used; all sessions are separately journaled.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from batch_safety import SUCCESS
from import_verification import host

MAX_CONTINUATION_HOURS = 36
MAX_CHUNK = 1000


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _digest(value):
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _now():
    return datetime.now(timezone.utc)


def _plan_dir(root):
    folder = Path(root) / "Migration Checkpoints" / "Full Import Plans"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def create_plan(root, *, store, source_hash, preview, payloads, manifest, approved_at=None):
    """Write-once approved plan; never use fresh, reordered previews to resume it."""
    approved_at = approved_at or _now()
    if approved_at.tzinfo is None:
        raise ValueError("Approval time must include timezone.")
    if not source_hash or manifest.get("csv_sha256") != source_hash:
        raise ValueError("Validated manifest and source hash must agree.")
    if len(preview) != len(payloads) or len(preview) == 0:
        raise ValueError("Plan requires a nonempty aligned preview and payload list.")
    if not {"SKU", "Run ID", "RMS Item ID"}.issubset(preview.columns):
        raise ValueError("Missing plan identity fields.")
    skus = [str(x).strip() for x in preview["SKU"]]
    if any(not x for x in skus) or len(set(x.casefold() for x in skus)) != len(skus):
        raise ValueError("Blank or duplicate SKU in full plan.")
    if len(set(str(x) for x in preview["Run ID"])) != 1:
        raise ValueError("Multiple preview run IDs.")
    rows = json.loads(preview.to_json(orient="records", date_format="iso"))
    body = {
        "schema": 1, "store": host(store), "source_sha256": source_hash,
        "approved_utc": approved_at.astimezone(timezone.utc).isoformat(),
        "expires_utc": (approved_at + timedelta(hours=MAX_CONTINUATION_HOURS)).astimezone(timezone.utc).isoformat(),
        "source_generated_utc": manifest.get("generated_at_utc"),
        "run_id": str(preview.iloc[0]["Run ID"]),
        "rows": [{"preview": row, "payload": payload} for row, payload in zip(rows, payloads)],
    }
    # Ensure all content can be safely serialized before creating an irreversible file.
    body = json.loads(_canonical(body))
    body["sha256"] = _digest(body)
    path = _plan_dir(root) / (body["run_id"] + "-" + body["sha256"][:12] + ".json")
    with path.open("x", encoding="utf-8") as f:
        f.write(_canonical(body) + "\n")
        f.flush()
        os.fsync(f.fileno())
    return path


def load_plan(path, *, store, source_hash, now=None):
    """Require intact plan, same store/source, and bounded continuation window."""
    body = json.loads(Path(path).read_text(encoding="utf-8"))
    signature = body.pop("sha256", None)
    if not signature or _digest(body) != signature:
        raise RuntimeError("Import plan content changed; stop and investigate.")
    body["sha256"] = signature
    if body.get("schema") != 1 or body.get("store") != host(store) or body.get("source_sha256") != source_hash:
        raise RuntimeError("Approved plan store/source mismatch.")
    now = now or _now()
    approved = datetime.fromisoformat(body["approved_utc"])
    expires = datetime.fromisoformat(body["expires_utc"])
    if now < approved - timedelta(minutes=15) or now > expires or expires - approved > timedelta(hours=MAX_CONTINUATION_HOURS):
        raise RuntimeError("Approved import window expired or invalid; make a fresh RMS export and new plan.")
    rows = body.get("rows")
    if not rows or any(not isinstance(x, dict) or "preview" not in x or "payload" not in x for x in rows):
        raise RuntimeError("Invalid plan entries.")
    keys = [str(x["preview"].get("SKU", "")).strip().casefold() for x in rows]
    if not all(keys) or len(keys) != len(set(keys)):
        raise RuntimeError("Invalid or duplicate plan identities.")
    return body


def find_plans(root, *, store, source_hash, now=None):
    """Inspect plans for this source without silently approving a different one.

    A caller-supplied clock permits deterministic expiry tests. Runtime calls
    still use the current UTC clock.
    """
    out = []
    for path in _plan_dir(root).glob("*.json"):
        try:
            plan = load_plan(path, store=store, source_hash=source_hash, now=now)
            out.append((path, plan))
        except (ValueError, KeyError, RuntimeError, OSError, json.JSONDecodeError):
            continue
    return out


def audit_sessions(root, plan):
    """Fail closed on malformed journals and on all uncertain product attempts."""
    folder = Path(root) / "Migration Checkpoints"
    completed = {}
    blocked = {}
    sessions = 0
    for path in sorted(folder.glob("*.jsonl")):
        lines = path.read_text(encoding="utf-8").splitlines()
        if not lines:
            continue
        start = json.loads(lines[0])
        if start.get("event") != "START" or start.get("run_id") != plan["run_id"]:
            continue
        if start.get("store") != plan["store"] or start.get("source_sha256") != plan["source_sha256"]:
            raise RuntimeError(f"Journal context conflict: {path.name}")
        sessions += 1
        intents, receipts = {}, {}
        for line in lines[1:]:
            item = json.loads(line)
            if item.get("event") not in {"PRODUCT_INTENT", "PRODUCT_RECEIPT"}:
                continue
            if any(item.get(k) != plan[k] for k in ("store", "source_sha256", "run_id")):
                raise RuntimeError(f"Journal context changed: {path.name}")
            sku = str(item.get("SKU", "")).strip().casefold()
            if not sku or (item["event"] == "PRODUCT_INTENT" and sku in intents) or (item["event"] == "PRODUCT_RECEIPT" and (sku not in intents or sku in receipts)):
                raise RuntimeError(f"Malformed journal: {path.name}")
            if item["event"] == "PRODUCT_INTENT":
                intents[sku] = item
            else:
                receipts[sku] = item.get("receipt") or {}
        for sku, entry in intents.items():
            if sku in completed or sku in blocked:
                raise RuntimeError(f"Repeated attempted SKU across journals: {sku}. Stop and reconcile.")
            receipt = receipts.get(sku)
            if receipt and receipt.get("Status") in SUCCESS and receipt.get("Product Fields Verified") is True and receipt.get("Product ID"):
                completed[sku] = receipt
            else:
                blocked[sku] = "UNVERIFIED_RECEIPT" if receipt else "INTENT_WITHOUT_RECEIPT"
    allowed = {str(x["preview"]["SKU"]).strip().casefold() for x in plan["rows"]}
    if (set(completed) | set(blocked)) - allowed:
        raise RuntimeError("Journal contains a SKU outside the approved plan.")
    pending = [x for x in plan["rows"] if str(x["preview"]["SKU"]).strip().casefold() not in completed and str(x["preview"]["SKU"]).strip().casefold() not in blocked]
    return {"completed": completed, "blocked": blocked, "pending": pending, "sessions": sessions}


def select_chunk(audit, chunk_size):
    if type(chunk_size) is not int or not 1 <= chunk_size <= MAX_CHUNK:
        raise ValueError(f"Chunk size must be between 1 and {MAX_CHUNK}.")
    return audit["pending"][:chunk_size]


def verify_locked_source(config, validator, plan):
    """Continue a previously approved source past six hours, never accept changed bytes."""
    manifest = validator(config["RMS_DRIVE_FILE"], max_age_hours=None, require_manifest=True)
    if manifest["csv_sha256"] != plan["source_sha256"] or config.get("source_hash") != plan["source_sha256"]:
        raise RuntimeError("RMS source changed since approval. Stop; do not resume this plan.")
    return manifest


def audit_reorders(root, plan, product_audit):
    """Reorder intents are never retried blindly after a timeout or disconnect.

    Only verified product receipts supply the authoritative Lightspeed Product ID.
    Reorders without complete proposed values are reported as unavailable.
    """
    done, blocked = {}, {}
    for path in sorted((Path(root) / "Migration Checkpoints").glob("*.jsonl")):
        lines = path.read_text(encoding="utf-8").splitlines()
        if not lines:
            continue
        start = json.loads(lines[0])
        if start.get("event") != "START" or start.get("run_id") != plan["run_id"]:
            continue
        if start.get("store") != plan["store"] or start.get("source_sha256") != plan["source_sha256"]:
            raise RuntimeError(f"Reorder journal context conflict: {path.name}")
        intents, receipts = {}, {}
        for line in lines[1:]:
            item = json.loads(line)
            event = item.get("event")
            if event not in {"REORDER_INTENT", "REORDER_RECEIPT"}:
                continue
            if any(item.get(k) != plan[k] for k in ("store", "source_sha256", "run_id")):
                raise RuntimeError(f"Reorder journal context changed: {path.name}")
            sku = str(item.get("SKU", "")).strip().casefold()
            if not sku or (event == "REORDER_INTENT" and sku in intents) or (event == "REORDER_RECEIPT" and (sku not in intents or sku in receipts)):
                raise RuntimeError(f"Malformed reorder journal: {path.name}")
            if event == "REORDER_INTENT":
                intents[sku] = item
            else:
                receipts[sku] = item.get("receipt") or {}
        for sku in intents:
            if sku in done or sku in blocked:
                raise RuntimeError(f"Repeated reorder attempt across journals: {sku}")
            receipt = receipts.get(sku)
            product_receipt = product_audit["completed"].get(sku)
            if not product_receipt:
                raise RuntimeError(f"Reorder attempt without verified product receipt: {sku}")
            if (receipt and receipt.get("Status") == "VERIFIED"
                    and receipt.get("Verified") is True
                    and receipt.get("Inventory Unchanged") is True
                    and receipt.get("Product ID") == product_receipt.get("Product ID")):
                done[sku] = receipt
            else:
                blocked[sku] = "REORDER_UNVERIFIED" if receipt else "REORDER_INTENT_WITHOUT_RECEIPT"
    pending, unavailable = [], []
    for entry in plan["rows"]:
        sku = str(entry["preview"]["SKU"]).strip().casefold()
        if sku not in product_audit["completed"] or sku in done or sku in blocked:
            continue
        row = entry["preview"]
        rp, rl = row.get("Reorder Point Proposed"), row.get("Restock Level Proposed")
        if rp is None or rl is None or str(rp).strip() == "" or str(rl).strip() == "":
            unavailable.append(row["SKU"])
            continue
        pending.append({"preview": row, "product_id": product_audit["completed"][sku]["Product ID"]})
    return {"completed": done, "blocked": blocked, "pending": pending, "unavailable": unavailable}


def historical_product_holds(root, *, store):
    """Protect uncertain product writes from *all* earlier runs, not only this plan.

    A replacement plan must never forget an unresolved intent when its old
    approval window expires. The only way to remove a hold is an explicit,
    separately audited reconciliation; deleting journals is never a remedy.
    """
    target = host(store)
    held = {}
    folder = Path(root) / "Migration Checkpoints"
    if not folder.exists():
        return held
    for path in sorted(folder.glob("*.jsonl")):
        lines = path.read_text(encoding="utf-8").splitlines()
        if not lines:
            raise RuntimeError(f"Empty migration journal: {path.name}")
        start = json.loads(lines[0])
        if start.get("event") != "START":
            raise RuntimeError(f"Invalid migration journal start: {path.name}")
        if start.get("store") != target:
            continue
        context = {k: start.get(k) for k in ("store", "source_sha256", "run_id")}
        intents, receipts = {}, {}
        for line in lines[1:]:
            item = json.loads(line)
            event = item.get("event")
            if event not in {"PRODUCT_INTENT", "PRODUCT_RECEIPT"}:
                continue
            if any(item.get(k) != v for k, v in context.items()):
                raise RuntimeError(f"Product journal context mismatch: {path.name}")
            sku = str(item.get("SKU", "")).strip().casefold()
            if not sku:
                raise RuntimeError(f"Blank product journal SKU: {path.name}")
            if event == "PRODUCT_INTENT":
                if sku in intents:
                    raise RuntimeError(f"Duplicate product intent: {path.name}")
                intents[sku] = item
            else:
                if sku not in intents or sku in receipts:
                    raise RuntimeError(f"Orphan or duplicate product receipt: {path.name}")
                receipts[sku] = item.get("receipt") or {}
        for sku in intents:
            receipt = receipts.get(sku)
            if (receipt is None or receipt.get("Status") not in SUCCESS
                    or receipt.get("Product Fields Verified") is not True
                    or not receipt.get("Product ID")):
                held[sku] = str(path)
    return held
