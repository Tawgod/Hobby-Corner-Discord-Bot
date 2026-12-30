"""Read-only supplemental migration candidate planner.

Does not mutate RMS, Lightspeed, the input dataframes, or historical journals.
Creation is a separate future approval step.
"""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import re
import pandas as pd
from analysis import is_intentional_category_exclusion, boolish, parse_dt
from test_harness import build_test_preview

CUTOFF = "2026-12-25"
ALLOWED = re.compile(r"[a-zA-Z0-9_()#|.\-]+")


def txt(value):
    return "" if value is None or pd.isna(value) else str(value).strip()


def key(value):
    return txt(value).casefold()


def normalize_sku(value):
    return txt(value).replace("+", "").replace("&", "").replace("/", "-")


def source_codes(row):
    return {key(x) for x in [row.get("RMS_SKU"), row.get("RMS_UPC"),
                             *txt(row.get("RMS_Aliases")).split("|")] if key(x)}


def on_hand(value):
    """Only a finite, strictly positive RMS quantity is evidence of stock."""
    try:
        q = Decimal(txt(value))
        return q if q.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def activity_old(row, now):
    values = [row.get(c) for c in ("LastSold", "LastReceived")]
    dates = [parse_dt(v) for v in values]
    # Nonblank malformed dates are not evidence of inactivity.
    if any(txt(v) and d is None for v,d in zip(values,dates)):
        return False
    dates = [x for x in dates if x is not None and x.year >= 2000]
    return not dates or all((now-x).total_seconds()/86400 > 365.25 for x in dates)


def manual_exclusions(flag_values):
    """Read raw sheet strings; match by stable RMS ID and original SKU."""
    if not flag_values:
        raise ValueError("Flagged Items review sheet required.")
    headers = flag_values[0]
    required = {"RMS Item ID", "SKU", "Review Status"}
    if not required.issubset(headers) or len(headers)!=len(set(headers)):
        raise ValueError("Flagged Items review headers missing or ambiguous.")
    ids, skus = set(), set()
    for cells in flag_values[1:]:
        row = dict(zip(headers,cells))
        if key(row.get("Review Status")) == "do not migrate":
            if txt(row.get("RMS Item ID")):
                ids.add(txt(row["RMS Item ID"]))
            if key(row.get("SKU")):
                skus.add(key(row["SKU"]))
    return ids, skus


def attempted_identities(root, store):
    """Read every prior product intent, across plans, by original RMS identity."""
    from pathlib import Path
    import json
    from import_verification import host
    ids, skus = set(), set()
    for path in sorted((Path(root)/"Migration Checkpoints").glob("*.jsonl")):
        lines = path.read_text(encoding="utf-8").splitlines()
        if not lines:
            raise RuntimeError("Empty journal: "+path.name)
        start = json.loads(lines[0])
        if start.get("event")!="START":
            raise RuntimeError("Invalid journal: "+path.name)
        if start.get("store")!=host(store):
            continue
        for line in lines[1:]:
            event=json.loads(line)
            if event.get("event")!="PRODUCT_INTENT":
                continue
            if any(event.get(k)!=start.get(k) for k in ("store","source_sha256","run_id")):
                raise RuntimeError("Journal context mismatch: "+path.name)
            if not key(event.get("SKU")):
                raise RuntimeError("Blank journal SKU: "+path.name)
            skus.add(key(event["SKU"]))
            if txt(event.get("RMS Item ID")):
                ids.add(txt(event["RMS Item ID"]))
    return ids,skus


def plan_candidates(source, verification, live_catalog, flag_values, history,
                    held_skus, *, category_uuid_map, supplier_uuid_map,
                    brand_uuid_map, default_weight_unit, now=None, attempted_ids=()):
    """Report every eligible supplemental proposal and explicit reason for holds.

    Conservative first pass: any prior write attempt is held until reconciled,
    including attempts whose SKU would change. No existing product is edited.
    """
    now = now or datetime.now(timezone.utc)
    required = {"RMS_ItemID","RMS_SKU","DateCreated","migration_status",
                "LastSold","LastReceived","Category_Mapped","Supplier_Mapped","RMS_Quantity"}
    if not required.issubset(source.columns):
        raise ValueError("Supplemental source missing: "+str(sorted(required-set(source.columns))))
    if not live_catalog:
        raise ValueError("Complete nonempty live catalog required.")
    excluded_ids, excluded_skus = manual_exclusions(flag_values)
    old_skus = {key(x) for x in history["SKU"] if key(x)}
    holds = {key(x) for x in held_skus}
    owners = defaultdict(set)
    live = defaultdict(set)
    source_ids = Counter(txt(x) for x in source["RMS_ItemID"])
    for _, row in source.iterrows():
        rid = txt(row["RMS_ItemID"])
        for code in source_codes(row) | {key(normalize_sku(row["RMS_SKU"]))}:
            if code:
                owners[code].add(rid)
    for product in live_catalog:
        if product.get("deleted_at"):
            continue
        pid = txt(product["id"])
        for c in [product["sku"], *[x["code"] for x in product["product_codes"] or []]]:
            if key(c):
                live[key(c)].add(pid)
    checked = defaultdict(list)
    for _, row in verification.iterrows():
        checked[txt(row.get("RMS Item ID"))].append(row)
    reports, prepared, payloads = [], [], []
    for _, original in source.iterrows():
        row = original.copy()
        rid, sku = txt(row["RMS_ItemID"]), txt(row["RMS_SKU"])
        proposed = normalize_sku(sku)
        changed = proposed != sku
        reason = txt(row.get("review_reason"))
        status = txt(row["migration_status"])
        old_activity = activity_old(row, now)
        flags0 = txt(row.get("Migration_Review_Flags"))
        # Include missing slash-only SKU cases even if the legacy regex permits slash.
        checks = checked.get(rid, [])
        absent = len(checks)==1 and txt(checks[0].get("Verification")).startswith("MISSING_")
        quantity = on_hand(row["RMS_Quantity"])
        # Owner correction Dec 30: supplemental creation is for remaining
        # physical stock only, not the historical zero-stock catalog.
        if not absent:
            if not changed and not (quantity is not None and quantity > 0):
                continue
        elif quantity is not None and quantity <= 0:
            continue
        no_activity = old_activity or boolish(row.get("aging_stock"))
        report = {"RMS Item ID":rid,"Original SKU":sku,"Proposed SKU":proposed,
                  "Item Name":txt(row.get("RMS_Description")),
                  "Reason":reason,"Original Status":status,
                  "Activity Exclusion":no_activity,"SKU Changed":changed,
                  "RMS On Hand":txt(row["RMS_Quantity"]),
                  "Decision":"HOLD","Detail":""}
        def hold(detail):
            report["Detail"]=detail
            reports.append(report)
        if quantity is None or quantity <= 0:
            hold("RMS on-hand quantity missing, invalid or nonpositive")
            continue
        if not rid or source_ids[rid]!=1 or not sku or not proposed or not ALLOWED.fullmatch(proposed):
            hold("Invalid/ambiguous source identity or normalized SKU")
            continue
        if rid in excluded_ids or {key(sku),key(proposed)} & excluded_skus:
            hold("Explicit Do Not Migrate decision")
            continue
        if is_intentional_category_exclusion(row.get("RMS_Department"),row.get("RMS_Category")) or txt(row.get("Supplier_Discovery_Status"))=="DISPOSITION_SKIPPED":
            hold("Explicit supplier/category exclusion")
            continue
        if status=="EXCLUDE" and not no_activity:
            hold("Positive stock cannot override another exclusion")
            continue
        if not absent:
            hold("Existing product or unresolved live identity")
            continue
        if rid in attempted_ids or {key(sku),key(proposed)} & (holds | old_skus):
            hold("Historical write/receipt requires explicit reconciliation")
            continue
        created = txt(row.get("DateCreated"))[:10]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}",created) or parse_dt(created) is None or created > CUTOFF:
            hold("Missing/invalid creation date or post-cutoff product")
            continue
        if not boolish(row["Category_Mapped"]) or not boolish(row["Supplier_Mapped"]):
            hold("Unresolved category or supplier destination")
            continue
        if "barcode_identity_conflict" in flags0:
            hold("Conflicting barcode identity")
            continue
        # Original code must remain unowned too; do not recreate a renamed product.
        codes = source_codes(row) | {key(proposed)}
        if any(owners[c]-{rid} for c in codes) or any(live[c] for c in codes):
            hold("Original/proposed SKU, barcode or alias collision")
            continue
        # Preserve other identifiers; remove only the original SKU if repeated as alias.
        # If another alias is unsupported, hold rather than silently modifying it.
        aliases = [x.strip() for x in txt(row.get("RMS_Aliases")).split("|") if x.strip()]
        if changed:
            aliases = [x for x in aliases if key(x)!=key(sku)]
        if any(not ALLOWED.fullmatch(x) for x in aliases) or (txt(row.get("RMS_UPC")) and not ALLOWED.fullmatch(txt(row.get("RMS_UPC")))):
            hold("Unsupported alternate product code; review without rewriting barcode")
            continue
        if changed and key(row.get("RMS_UPC"))==key(sku):
            hold("Original SKU is also stored as barcode; review explicitly")
            continue
        row["RMS_SKU"]=proposed
        row["RMS_Aliases"]="|".join(aliases)
        row["Opening_Inventory_To_Import"]=0
        # All supplemental stock arrivals default to no automatic replenishment.
        row["proposed_reorder_point"]=0
        row["proposed_restock_level"]=0
        internal = [x.strip() for x in re.split(r"\s*\|\s*|,",txt(row.get("Migration_Flags"))) if x.strip()]
        if no_activity and "Aging Stock" not in internal:
            internal.append("Aging Stock")
        if (changed or flags0 or not no_activity) and "Needs Review" not in internal:
            internal.append("Needs Review")
        row["Migration_Flags"]=", ".join(internal)
        try:
            preview, built=build_test_preview(pd.DataFrame([row]),category_uuid_map,supplier_uuid_map,
                        brand_uuid_map=brand_uuid_map,default_weight_unit=default_weight_unit)
            if not preview.iloc[0]["Supplier UUID"] or not preview.iloc[0]["Category UUID"]:
                raise ValueError("Missing destination UUID")
            payload=built[0]
            payload["_migration_flags"]=internal
            import json
            record=preview.iloc[0].to_dict()
            record["Payload JSON"]=json.dumps(payload,ensure_ascii=False,separators=(",",":"))
            record["Migration Flags"]=" | ".join(internal)
            record["Original RMS SKU"]=sku
            record["Supplemental Reason"]=reason
            record["Activity Exclusion"]=no_activity
            record["RMS On Hand (Eligibility Only)"]=str(quantity)
            prepared.append(record)
            payloads.append(payload)
        except (ValueError,TypeError,KeyError) as exc:
            hold("Payload validation: "+str(exc))
            continue
        report["Decision"]="READY_FOR_REVIEW"
        report["Detail"]="No live code owner; candidate only, no writes"
        reports.append(report)
    preview=pd.DataFrame(prepared)
    if len(preview):
        import uuid
        preview["Run ID"]="SUPPLEMENTAL-"+uuid.uuid4().hex[:12].upper()
    return pd.DataFrame(reports),preview,payloads
