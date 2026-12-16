"""Independent GET-only catalog reconciliation. History is evidence, not a skip gate."""
from __future__ import annotations
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
import time
import uuid

import pandas as pd
import requests
from test_harness import build_standard_family_payload, _split_aliases


def text(v):
    return "" if v is None or pd.isna(v) else str(v).strip()


def key(v):
    return text(v).casefold()


def host(domain):
    match = re.fullmatch(r"(?:https://)?([a-z0-9][a-z0-9-]*)(?:\.retail\.lightspeed\.app)?", text(domain).lower().rstrip("/"))
    if not match:
        raise ValueError("Use the Lightspeed store prefix or HTTPS retail.lightspeed.app host.")
    return f"https://{match.group(1)}.retail.lightspeed.app"


def fetch_catalog(*, api_domain, token, session=None, page_size=1000, progress=print):
    """Legacy product representation matches existing writer/read-back. Never infer absence from a partial scan."""
    if not text(token):
        raise ValueError("Lightspeed token required.")
    if not 1 <= page_size <= 1000:
        raise ValueError("Invalid catalog page size.")
    url = host(api_domain) + "/api/2.0/products"
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json", "User-Agent": "HobbyCorner-MigrationVerification/1.0"}
    client = session if session is not None else requests.Session()
    rows = []
    ids = set()
    after = 0
    try:
        while True:
            params = {"after": after, "page_size": page_size, "deleted": "false"}
            for attempt in range(4):
                try:
                    res = client.get(url, params=params, headers=headers, timeout=60, allow_redirects=False)
                except (requests.ConnectionError, requests.Timeout):
                    if attempt == 3:
                        raise RuntimeError("Catalog GET failed after retries; no absence decisions made.") from None
                    time.sleep(2**attempt)
                    continue
                if res.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                    try: delay = min(60, max(1, float(res.headers.get("Retry-After", 2**attempt))))
                    except (TypeError, ValueError): delay = 2**attempt
                    time.sleep(delay)
                    continue
                if res.status_code != 200:
                    raise RuntimeError(f"Catalog GET returned HTTP {res.status_code}; no absence decisions made.")
                break
            body = res.json()
            if not isinstance(body, dict) or not isinstance(body.get("data"), list):
                raise RuntimeError("Unexpected catalog response; expected product data list.")
            page = body["data"]
            if not page:
                if not rows:
                    raise RuntimeError("Catalog returned no products. Verify store and permissions before allowing absence decisions.")
                return rows
            versions = []
            for row in page:
                if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not text(row["id"]):
                    raise RuntimeError("Product catalog contains an invalid product ID.")
                if row["id"] in ids or not isinstance(row.get("sku"), str):
                    raise RuntimeError("Duplicate ID or missing/non-text SKU in catalog; cannot certify a complete scan.")
                if "product_codes" not in row or (row["product_codes"] is not None and not isinstance(row["product_codes"], list)):
                    raise RuntimeError("Product-code coverage unavailable; cannot safely detect identifier conflicts.")
                for code in row["product_codes"] or []:
                    if not isinstance(code, dict) or not isinstance(code.get("code"), str) or not text(code["code"]):
                        raise RuntimeError("Malformed product code in catalog.")
                v = row.get("version")
                if isinstance(v, bool) or not re.fullmatch(r"[0-9]+", str(v)):
                    raise RuntimeError("Missing/invalid product version; pagination cannot be verified.")
                v = int(v)
                if v <= after:
                    raise RuntimeError("Product pagination did not advance.")
                versions.append(v)
                ids.add(row["id"])
                rows.append(row)
            after = max(versions)
            progress(f"Lightspeed catalog: {len(rows):,} products read (cursor {after})")
    finally:
        if session is None:
            client.close()


def records(values):
    """Read Sheets raw strings, preserving leading zeros; fail closed on malformed history."""
    if not values:
        return pd.DataFrame(columns=["SKU","Status","Product ID"])
    headers = [text(x) for x in values[0]]
    if len(headers) != len(set(headers)) or not {"SKU","Status","Product ID"}.issubset(headers):
        raise RuntimeError("Migration history headers invalid; reconcile before continuing.")
    rows = []
    for r in values[1:]:
        if not any(text(v) for v in r):
            continue
        if len(r) > len(headers):
            raise RuntimeError("Migration history has unexpected extra columns.")
        rows.append(list(r) + [""] * (len(headers)-len(r)))
    return pd.DataFrame(rows, columns=headers)


def compare_fields(payload, live):
    """Presence is distinct from field parity; compare only intended mapped fields."""
    differences = []
    unavailable = []
    def eq(label, names, expected, convert=text):
        if not isinstance(names, tuple):
            names = (names,)
        found = next((n for n in names if n in live), None)
        if found is None:
            unavailable.append(label)
            return
        try:
            if convert(live[found]) != convert(expected):
                differences.append(label)
        except (ValueError, InvalidOperation, TypeError):
            differences.append(label)
    def dec(v):
        return Decimal(text(v)) if text(v) else None
    def boolean(v):
        if isinstance(v, bool):
            return v
        if key(v) in ("true","1"): return True
        if key(v) in ("false","0"): return False
        raise ValueError("not a boolean")
    p = payload["products"][0]
    eq("name","name",payload["name"])
    if payload.get("description"):
        eq("description","description",payload["description"])
    eq("category",("product_category_id","product_type_id"),payload.get("category_id"))
    eq("brand","brand_id",payload.get("brand_id"))
    expected = {key(c["code"]) for c in p["codes"]}
    actual = {key(live["sku"])} | {key(c["code"]) for c in live["product_codes"] or []}
    if not expected.issubset(actual):
        differences.append("SKU/barcode/aliases")
    if p.get("suppliers"):
        s=p["suppliers"][0]
        eq("supplier","supplier_id",s["supplier_id"])
        if "code" in s: eq("supplier code","supplier_code",s["code"])
        if "price" in s: eq("cost","supply_price",s["price"],dec)
    for field,value in p.get("prices",{}).items(): eq("retail price",field,value,dec)
    for field,value in p.get("measurements",{}).items(): eq(field,field,value,dec if field=="weight" else lambda v:text(v).upper())
    eq("active",("is_active","active"),p["active"]["in_store"],boolean)
    eq("inventory tracking",("has_inventory","track_inventory"),payload["track_inventory"],boolean)
    return differences, unavailable


def reconcile(source, history, catalog, *, category_uuid_map, supplier_uuid_map, brand_uuid_map, default_weight_unit):
    """Return a report covering current source plus historical SKUs absent from source."""
    by_id = {}
    by_sku = defaultdict(set)
    by_code = defaultdict(set)
    for row in catalog:
        pid = row["id"]
        # Deleted records are not live, even if provider returned them.
        if row.get("deleted_at"):
            continue
        by_id[pid] = row
        if key(row["sku"]):
            by_sku[key(row["sku"])].add(pid)
            by_code[key(row["sku"])].add(pid)
        for c in row["product_codes"] or []:
            by_code[key(c["code"])].add(pid)
    old = defaultdict(set)
    old_text = {}
    for _, r in history.iterrows():
        sku = text(r.get("SKU"))
        if not sku:
            continue
        k=key(sku)
        old_text.setdefault(k,sku)
        # Include recorded IDs even on errors: a partial creation may exist.
        if text(r.get("Product ID")):
            old[k].add(text(r["Product ID"]))
        else:
            old[k]
    source_counts = Counter(key(x) for x in source["RMS_SKU"])
    work = [(r, text(r.get("RMS_SKU")), False) for _,r in source.iterrows()]
    work.extend(({},sku,True) for k,sku in old_text.items() if k not in source_counts)
    out=[]
    for r,sku,history_only in work:
        k=key(sku)
        prior=old.get(k,set())
        matches=by_sku.get(k,set())
        active_prior=prior.intersection(by_id)
        codes={k,key(r.get("RMS_UPC"))}
        codes.update(key(x) for x in _split_aliases(r.get("RMS_Aliases","")))
        codes.discard("")
        owners=set().union(*(by_code.get(c,set()) for c in codes)) if codes else set()
        source_status="HISTORY_ONLY" if history_only else text(r.get("migration_status"))
        eligible=(not history_only and source_status=="READY" and bool(r.get("Category_Mapped")) and bool(r.get("Supplier_Mapped")))
        status, note, pid, diff, unavailable = "", "", "", [], []
        if not k or (not history_only and source_counts[k]>1):
            status,note="IDENTITY_REVIEW","Blank or duplicate RMS SKU"
        elif len(matches)>1 or len(active_prior)>1:
            status,note="IDENTITY_REVIEW","Multiple live Lightspeed matches or historical IDs still present"
        elif matches:
            pid=next(iter(matches))
            actual=by_id[pid]
            if actual["sku"] != sku or (prior and pid not in prior) or (active_prior-{pid}) or (owners-{pid}):
                status,note="IDENTITY_REVIEW","SKU spelling, recorded ID or another code owner conflicts"
            elif history_only or not eligible:
                status,note="PRESENT","Exact SKU exists; field comparison not attempted for non-READY/history-only row"
            else:
                try:
                    payload=build_standard_family_payload(r,category_uuid_map,supplier_uuid_map,brand_uuid_map,default_weight_unit)
                    diff,unavailable=compare_fields(payload,actual)
                    status="PRESENT_FIELD_REVIEW" if diff or unavailable else "VERIFIED"
                    note="Existing product; never recreate to fix fields" if diff or unavailable else "Exact SKU and mapped fields agree"
                except (ValueError,TypeError,KeyError) as exc:
                    status,note="PRESENT_FIELD_REVIEW",str(exc)
        elif active_prior or owners:
            status,note="IDENTITY_REVIEW","Recorded product ID or incoming code belongs to another live SKU"
        elif history_only or not eligible:
            status,note="MISSING_NOT_ELIGIBLE","Absent from complete live catalog; not a current READY candidate"
        else:
            status,note="MISSING_RETRY" if k in old else "MISSING_NEW","No live SKU, recorded ID or code owner"
        out.append({"RMS Item ID":text(r.get("RMS_ItemID")),"SKU":sku,"Source Status":source_status,
                    "Verification":status,"Product ID":pid,"Historical IDs":" | ".join(sorted(prior)),
                    "History Recorded":k in old,"Field Differences":" | ".join(diff),
                    "Unavailable Fields":" | ".join(unavailable),"Notes":note})
    return pd.DataFrame(out, columns=["RMS Item ID","SKU","Source Status","Verification","Product ID","Historical IDs","History Recorded","Field Differences","Unavailable Fields","Notes"])


def eligible_retry_skus(report):
    return set(report.loc[report["Verification"].isin(["MISSING_NEW","MISSING_RETRY"]),"SKU"])


def save_report(root, report, *, source_hash, store, stage):
    root=Path(root)/"Import Verification"
    root.mkdir(parents=True,exist_ok=True)
    stamp=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")+"-"+uuid.uuid4().hex[:8]
    path=root/f"{stamp}-{stage}.csv"
    out=report.copy()
    out.insert(0,"Source SHA256",source_hash)
    out.insert(0,"Store",host(store))
    out.insert(0,"Verified At UTC",datetime.now(timezone.utc).isoformat())
    # Exclusive file creation; never replace a previous verification run.
    with path.open("x",encoding="utf-8-sig",newline="") as f:
        out.to_csv(f,index=False)
    return path


def archive_and_clear_history(sheet, root, *, confirmation, store):
    """Explicit Sheets-only administrative operation. Archive first, verify bytes and unchanged source."""
    if confirmation != "ARCHIVE AND CLEAR MIGRATION RUN HISTORY":
        raise ValueError("Exact history-reset confirmation required.")
    values=sheet.get_all_values()
    if not values:
        return None
    records(values)
    archive=Path(root)/"Migration History Archives"
    archive.mkdir(parents=True,exist_ok=True)
    path=archive/(datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")+"-"+uuid.uuid4().hex[:8]+".json")
    data=json.dumps({"store":host(store),"worksheet":sheet.title,"values":values},ensure_ascii=False).encode("utf-8")
    with path.open("xb") as f:
        f.write(data)
    if hashlib.sha256(path.read_bytes()).digest()!=hashlib.sha256(data).digest():
        raise RuntimeError("Archive verification failed; history not cleared.")
    if sheet.get_all_values()!=values:
        raise RuntimeError("History changed during archive; do not clear.")
    if len(values)>1:
        # Preserve header. Do not touch any failure/repair tabs or Lightspeed.
        sheet.batch_clear([f"A2:{_col(len(values[0]))}{len(values)}"])
    if sheet.get_all_values()!=[values[0]]:
        raise RuntimeError(f"History reset not verified; inspect archive {path} and worksheet before continuing.")
    return path


def _col(n):
    out=""
    while n:
        n,r=divmod(n-1,26)
        out=chr(65+r)+out
    return out
