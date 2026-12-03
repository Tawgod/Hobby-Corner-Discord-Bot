"""Read-only, local RMS product preflight. No provider or workbook mutation code."""
from __future__ import annotations

import argparse
import csv
import io
from collections import defaultdict
from datetime import datetime, timezone
import getpass
import hashlib
import json
import os
import re
from pathlib import Path

import pandas as pd
from openpyxl import load_workbook

from analysis import (
    analyze_candidates, build_category_map, build_supplier_map,
    discover_primary_supplier_mappings, find_category_mapping_sheet,
    find_supplier_mapping_sheet, is_intentional_category_exclusion, norm,
)
from catalog_delta import read_validated_export
from test_harness import (
    audit_and_reconcile_category_catalog, build_supplier_uuid_map,
    build_brand_uuid_map, build_category_uuid_map, fetch_live_supplier_catalog,
)

REQUIRED_COLUMNS = ["RMS_ItemID","RMS_SKU","RMS_Description","RMS_DepartmentID","RMS_Department","RMS_DepartmentCode","RMS_CategoryID","RMS_Category","RMS_CategoryCode","RMS_SupplierID","RMS_Supplier","RMS_SupplierCode","RMS_SupplierItemCode","RMS_SupplierListCost","Cost","LastCost","ReplacementCost","RetailPrice","MSRP","RMS_Quantity","RMS_ReorderPoint","RMS_RestockLevel","LastSold","LastReceived","DateCreated","LastUpdated","Inactive","DoNotOrder","ExtendedDescription","RMS_WebDescription","SubDescription1","SubDescription2","Brand","SubDescription3","PictureName","Weight","RMS_UPC","RMS_Aliases"]
REFERENCE_TABS = {"Mapping", "Supplier ID Map", "Brand ID Map", "Cat ID", "Brands"}
KINDS = ("Supplier", "Manufacturer", "Category")


def txt(value):
    return "" if pd.isna(value) else str(value).strip()


def read_workbook(path):
    # Preserve duplicate LS Level3 headers and cached formula results; no save.
    frames = {}
    with open(path, "rb") as handle:
        book = load_workbook(handle, read_only=True, data_only=True)
        try:
            for ws in book:
                rows = iter(ws.values)
                header = next((r for r in rows if any(txt(v) for v in r)), None)
                if header is None:
                    continue
                headers = [txt(v) for v in header]
                is_alias = (
                    any(v in headers for v in ("RMS Supplier", "RMS Supplier Name", "Old Supplier", "Supplier Alias", "Source Supplier"))
                    and any(v in headers for v in ("LS Supplier", "Lightspeed Supplier", "Mapped Lightspeed Supplier Name", "Supplier Name", "Primary Supplier"))
                )
                if ws.title in REFERENCE_TABS or is_alias:
                    values = []
                    for r in rows:
                        if not any(txt(v) for v in r):
                            continue
                        if len(r) > len(headers) and any(txt(v) for v in r[len(headers):]):
                            raise RuntimeError(f"Nonempty data beyond reference headers in {ws.title}.")
                        values.append([txt(v) for v in r[:len(headers)]] + [""] * max(0, len(headers)-len(r)))
                    frames[ws.title] = pd.DataFrame(values, columns=headers)
        finally:
            book.close()
    missing = REFERENCE_TABS.difference(frames)
    if missing:
        raise RuntimeError("Required reference tabs missing: " + ", ".join(sorted(missing)))
    return frames


def index_rows(entries):
    out = defaultdict(list)
    for name, uid in entries:
        name, uid = txt(name), txt(uid)
        if name and uid and (uid, name) not in out[norm(name)]:
            out[norm(name)].append((uid, name))
    return dict(out)


def category_entries(frame):
    for _, r in frame.iterrows():
        path = " > ".join(txt(r.get(c)) for c in ("Level 1", "Level 2", "Level 3") if txt(r.get(c)))
        yield path, r.get("UUID")


def cache_catalog(tabs):
    return {
        "Supplier": index_rows(zip(tabs["Supplier ID Map"]["Supplier Name"], tabs["Supplier ID Map"]["Supplier UUID"])),
        "Manufacturer": index_rows(zip(tabs["Brand ID Map"]["Brand Name"], tabs["Brand ID Map"]["Brand UUID"])),
        "Category": index_rows(category_entries(tabs["Cat ID"])),
    }


def normalize_api_domain(value):
    """Restrict credential-bearing requests to a Lightspeed Retail store host."""
    domain = str(value or "").strip().lower().rstrip("/")
    match = re.fullmatch(r"(?:https://)?([a-z0-9][a-z0-9-]*)(?:\.retail\.lightspeed\.app)?", domain)
    if not match:
        raise RuntimeError("Enter a Lightspeed Retail store prefix or its HTTPS retail.lightspeed.app host.")
    return match.group(1)


def fetch_brand_catalog(*, api_domain, token, timeout=45):
    """GET-only full catalog for preflight dropdowns, using existing API/cursor convention."""
    import requests
    base = f"https://{normalize_api_domain(api_domain)}.retail.lightspeed.app"
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json",
               "User-Agent": "HobbyCorner-MigrationPreflight/1.0"}
    records = []
    after = 0
    while True:
        params = {"page_size": 1000, "deleted": "false"}
        if after:
            params["after"] = after
        response = requests.get(f"{base}/api/2026-04/brands", headers=headers, params=params, timeout=timeout)
        if not response.ok:
            raise RuntimeError(f"Lightspeed brand read failed (HTTP {response.status_code}).")
        body = response.json()
        page = body.get("data") if isinstance(body, dict) else body
        if isinstance(page, dict):
            page = page.get("brands") if "brands" in page else page.get("items")
        if not isinstance(page, list):
            raise RuntimeError("Unexpected Lightspeed brand response envelope.")
        if not page:
            break
        for item in page:
            if not isinstance(item, dict) or not txt(item.get("name")) or not txt(item.get("id") or item.get("brand_id")):
                raise RuntimeError("Malformed Lightspeed brand record.")
            records.append((item["name"], item.get("id") or item.get("brand_id")))
        version = body.get("version", {}) if isinstance(body, dict) else {}
        cursor = version.get("max") if isinstance(version, dict) else None
        if cursor is None:
            cursor = max((int(x["version"]) for x in page if x.get("version") is not None), default=None)
        if cursor is None:
            if len(page) >= 1000:
                raise RuntimeError("Full brand page without pagination cursor.")
            break
        if int(cursor) <= after:
            raise RuntimeError("Brand pagination did not advance.")
        after = int(cursor)
    if not records:
        raise RuntimeError("Empty live brand catalog; refusing to treat as verified.")
    return index_rows(records)


def live_catalog(tabs, *, api_domain, token):
    # Explicitly read-only; no Sheet writes, no creation, no inventory access.
    if not token:
        raise RuntimeError("Provide an authorized Lightspeed read token.")
    api_domain = normalize_api_domain(api_domain)
    suppliers = fetch_live_supplier_catalog(api_domain=api_domain, token=token)
    brands = fetch_brand_catalog(api_domain=api_domain, token=token)
    _, categories = audit_and_reconcile_category_catalog(
        tabs["Cat ID"], [], api_domain=api_domain, token=token, create_missing=False,
    )
    return {"Supplier": suppliers, "Manufacturer": brands,
            "Category": index_rows(category_entries(categories))}


def brand_aliases(tabs):
    aliases = {}
    for _, row in tabs["Brands"].iterrows():
        canonical = txt(row.get("Clean Brand Name"))
        if not canonical:
            continue
        for source in (canonical, txt(row.get("Combine"))):
            if not source:
                continue
            key = norm(source)
            if key in aliases and norm(aliases[key]) != norm(canonical):
                raise RuntimeError(f"Conflicting brand aliases for {source!r}.")
            aliases[key] = canonical
    return aliases


def unique_entry(catalog, name):
    entries = catalog.get(norm(name), [])
    ids = {uid for uid, _ in entries}
    return entries[0] if len(ids) == 1 else None


def validate_source(candidates):
    missing = set(REQUIRED_COLUMNS).difference(candidates.columns)
    if missing or not candidates.columns.is_unique:
        raise RuntimeError("RMS bridge schema invalid; missing columns: " + ", ".join(sorted(missing)))
    for field in ("RMS_ItemID", "RMS_SKU", "RMS_Description"):
        if candidates[field].map(txt).eq("").any():
            raise RuntimeError(f"Blank {field} in source; regenerate or reconcile authoritative export.")
    if candidates["RMS_ItemID"].map(txt).duplicated().any():
        raise RuntimeError("Duplicate RMS Item IDs; investigate source join before reviewing mappings.")
    probe = candidates[candidates["RMS_SKU"].map(norm).eq("gw48-111")]
    if probe["RMS_WebDescription"].map(norm).str.contains("tenfold dungeon", regex=False).any():
        raise RuntimeError("Known wrong HQ PAM title detected; regenerate source with current bridge.")


def scan(candidates, tabs, catalog, *, verified_live=False):
    validate_source(candidates)
    # Preserve existing mapping precedence and fail on conflicting reference rows.
    _, cat_df = find_category_mapping_sheet(tabs)
    category_map = build_category_map(cat_df)
    _, supplier_df, source_col, target_col = find_supplier_mapping_sheet(tabs)
    suppliers = build_supplier_map(supplier_df, source_col, target_col)
    excluded = {norm(r.get(source_col)) for _, r in supplier_df.iterrows()
                if norm(r.get("Disposition")) == "do not migrate"}
    cached = {
        "Supplier": build_supplier_uuid_map(tabs["Supplier ID Map"]),
        "Manufacturer": build_brand_uuid_map(tabs["Brand ID Map"]),
        "Category": build_category_uuid_map(tabs["Cat ID"]),
    }
    for name in tabs["Supplier ID Map"]["Supplier Name"]:
        if norm(name) and norm(name) not in excluded:
            suppliers.setdefault(norm(name), txt(name))
    if verified_live:
        suppliers, discovery = discover_primary_supplier_mappings(
            candidates, suppliers, catalog["Supplier"], excluded_source_names=excluded)
        discovery_status = {norm(r["Source Value"]): r["Status"] for _, r in discovery.iterrows()}
    else:
        discovery_status = {}
    aliases = brand_aliases(tabs)
    paths = catalog["Category"]
    parents = {p for p in paths if any(q.startswith(p + " > ") for q in paths)}
    # Mirror v70 parent fallback routing; never create missing leaves.
    for key, mapping in list(category_map.items()):
        path = mapping["path"]
        levels = mapping["levels"]
        if norm(path) in parents and 0 < len(levels) < 3:
            parent = levels[-1]
            fallback = ("Other " + levels[-2] if norm(parent) == "other" and len(levels) >= 2
                        else parent if norm(parent).startswith("other ") else "Other " + parent)
            category_map[key] = {"path": path + " > " + fallback, "levels": [*levels, fallback]}
    analyzed = analyze_candidates(
        candidates, category_map, suppliers,
        category_catalog_paths=[entries[0][1] for entries in paths.values() if entries],
        supplier_discovery_status=discovery_status,
    )
    groups = {}

    def add(kind, source_key, source, reason, row, *, target="", uid="", state="NEEDS_REVIEW"):
        # Group by stable source identity plus issue, never by product count.
        key = json.dumps([kind, source_key, reason, norm(target), state], ensure_ascii=False, separators=(",", ":"))
        if key not in groups:
            groups[key] = {"id": hashlib.sha256(key.encode()).hexdigest()[:24], "kind": kind,
                           "source_key": source_key, "source": source, "reason": reason,
                           "target": target, "target_uuid": uid, "state": state,
                           "items": [], "candidate_count": 0, "count": 0}
        group = groups[key]
        item_id = txt(row["RMS_ItemID"])
        group["count"] += 1
        eligible = row["migration_status"] != "EXCLUDE"
        group["candidate_count"] += int(eligible)
        group["items"].append({"id": item_id, "sku": txt(row["RMS_SKU"]),
                               "description": txt(row["RMS_Description"]),
                               "status": row["migration_status"]})

    def mapping(kind, key, source, target, row, *, reason="", allow_blank=False):
        entries = catalog[kind].get(norm(target), [])
        entry = unique_entry(catalog[kind], target)
        state = "NEEDS_REVIEW"
        issue = reason
        if not issue:
            if not target and allow_blank:
                issue, state = "Optional blank manufacturer", "RESOLVED"
            elif not target:
                issue = "Missing mapping"
            elif kind == "Category" and norm(target) in parents:
                issue = "Destination is a parent, not a leaf"
            elif len({uid for uid, _ in entries}) > 1:
                issue = "Ambiguous destination UUID"
            elif entry is None:
                issue = "Destination not found in " + ("live catalog" if verified_live else "reference cache")
            elif not verified_live:
                issue, state = "Mapped in workbook; live verification pending", "CACHED"
            elif cached[kind].get(norm(target)) not in (None, entry[0]):
                issue = "Stale cached UUID"
            else:
                issue, state = "Verified mapping" if cached[kind].get(norm(target)) else "Verified exact match; cache UUID pending", "RESOLVED"
        add(kind, key, source, issue, row, target=target, uid=entry[0] if entry else "", state=state)

    codes = defaultdict(list)
    for _, row in analyzed.iterrows():
        supplier = txt(row.get("RMS_Supplier"))
        skey = [txt(row.get("RMS_SupplierID")) or norm(supplier), norm(supplier)]
        target = txt(row.get("LS_Supplier"))
        status = txt(row.get("Supplier_Discovery_Status"))
        reason = ""
        if status == "DUPLICATE_LIVE_NAME":
            reason = "Duplicate exact live supplier name"
        elif status in ("UNMAPPED_FALLBACK", "DISPOSITION_SKIPPED") or (supplier and row.get("Supplier_Fallback_Applied") and not row.get("Supplier_Special_Route")):
            reason = "Unapproved Other fallback" if status != "DISPOSITION_SKIPPED" else "Existing disposition; review fallback"
        elif status == "BLANK_FALLBACK":
            reason = ""  # Existing approved blank-to-Other policy.
        mapping("Supplier", skey, supplier or "(blank supplier)", target, row, reason=reason)

        brand = txt(row.get("Brand"))
        mapping("Manufacturer", [norm(brand)], brand or "(blank brand)",
                aliases.get(norm(brand), brand), row, allow_blank=True)

        dept, cat = txt(row.get("RMS_Department")), txt(row.get("RMS_Category"))
        ckey = [txt(row.get("RMS_DepartmentID")) or norm(dept),
                txt(row.get("RMS_CategoryID")) or norm(cat), norm(dept), norm(cat)]
        if not is_intentional_category_exclusion(dept, cat):
            reason = ("Unmapped RMS department/category" if row.get("Category_Fallback_Applied")
                      else "Recovered category; confirm explicit mapping" if row.get("Category_Name_Recovered")
                      else "")
            mapping("Category", ckey, f"{dept or '(blank department)'} > {cat or '(blank category)'}",
                    txt(row.get("LS_Category_Path")), row, reason=reason)
        else:
            add("Category", ckey, f"{dept} > {cat}", "Intentional category exclusion", row, state="RESOLVED")

        flags = set(txt(row.get("Migration_Review_Flags")).split(","))
        if "invalid_lightspeed_sku" in flags:
            import re
            chars = "".join(sorted(set(re.sub(r"[a-zA-Z0-9_/()#|.\-]", "", txt(row["RMS_SKU"])))))
            add("Product Issues", [chars], chars or "(invalid SKU)", "Invalid SKU characters", row)
        if "barcode_identity_conflict" in flags:
            add("Product Issues", [txt(row["RMS_ItemID"])], txt(row["RMS_SKU"]),
                "Conflicting valid barcode identity; inspect ownership", row)
        if "web_description_untrusted" in flags:
            add("Product Issues", ["web_description_untrusted"], "Web description", "Untrusted description", row)
        if row["migration_status"] != "EXCLUDE":
            for code in {norm(x) for x in [row["RMS_SKU"], row["RMS_UPC"], *txt(row["RMS_Aliases"]).split("|")] if norm(x)}:
                codes[code].append(row)
            price = pd.to_numeric(row.get("RetailPrice"), errors="coerce")
            if pd.isna(price) or price <= 0:
                add("Product Issues", ["retail_price"], "Retail price", "Missing, zero or negative retail price; confirm policy", row)
            cost = pd.to_numeric(row.get("Cost"), errors="coerce")
            if not pd.isna(cost) and not pd.isna(price) and cost > price:
                add("Product Issues", ["cost_above_price"], "Cost", "Cost above retail price; confirm policy", row)
            if row["proposed_reorder_point"] > row["proposed_restock_level"]:
                add("Product Issues", ["reorder"], "Reorder settings", "Proposed minimum exceeds restock maximum", row)
            if row["migration_status"] == "REVIEW" and not flags.difference({""}):
                reason = txt(row.get("review_reason"))
                if reason:
                    add("Product Issues", [reason], reason, "Existing migration review rule", row)
    for code, owners in codes.items():
        if len(owners) > 1:
            for row in owners:
                add("Product Issues", [code], code, "Source code shared across different products; inspect ownership", row)

    options = {}
    for kind in KINDS:
        options[kind] = sorted(
            [{"name": entry[1], "uuid": entry[0]} for name in catalog[kind]
             if (entry := unique_entry(catalog[kind], name)) and (kind != "Category" or name not in parents)],
            key=lambda x: norm(x["name"]),
        )
    return {"verified_live": verified_live, "products": len(analyzed),
            "preliminary_status": analyzed["migration_status"].value_counts().to_dict(),
            "groups": sorted(groups.values(), key=lambda x: (x["state"] != "NEEDS_REVIEW", -x["candidate_count"], x["kind"], x["source"])),
            "options": options}


def render_report(report, output):
    template = Path(__file__).with_name("preflight_report.html").read_text(encoding="utf-8")
    # Prevent source text from closing the inert JSON script element.
    data = json.dumps(report, ensure_ascii=True, allow_nan=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    if template.count("__PREFLIGHT_DATA__") != 1:
        raise RuntimeError("Preflight report template invalid.")
    with Path(output).open("x", encoding="utf-8") as handle:
        handle.write(template.replace("__PREFLIGHT_DATA__", data))


# Test compatibility only. Missing decision-critical columns are never fabricated.
HISTORICAL_ALIASES = {
    "RMS_ItemID": ("ItemID", "ID"),
    "RMS_SKU": ("ItemLookupCode", "Item Lookup Code", "SKU"),
    "RMS_Description": ("Description", "ItemDescription"),
    "RMS_Department": ("Department", "DepartmentName", "Department Name", "RMS_DepartmentName"),
    "RMS_Category": ("Category", "CategoryName", "Category Name", "RMS_CategoryName"),
    "RMS_Supplier": ("Supplier", "SupplierName", "Supplier Name", "RMS_SupplierName"),
    "RMS_Quantity": ("Quantity", "On Hand", "OnHand"),
    "RMS_ReorderPoint": ("ReorderPoint", "reorder_point"),
    "RMS_RestockLevel": ("RestockLevel", "restock_level"),
    "RMS_WebDescription": ("WebDescription", "Web Description"),
    "Brand": ("SubDescription3", "Manufacturer"),
    "RetailPrice": ("Price", "Retail Price"),
    "RMS_UPC": ("UPC",),
    "RMS_Aliases": ("Aliases",),
    "DoNotOrder": ("Do Not Order",),
}
HISTORICAL_REQUIRED = {"RMS_ItemID", "RMS_SKU", "RMS_Description", "RMS_Department",
                       "RMS_Category", "RMS_Supplier", "RMS_Quantity", "RMS_ReorderPoint",
                       "RMS_RestockLevel", "Brand", "Inactive", "DoNotOrder",
                       "LastSold", "LastReceived", "RetailPrice", "Cost"}


def read_preflight_source(path, *, historical_test=False, max_age_hours=6.0):
    path = Path(path)
    if not historical_test:
        frame, manifest, payload = read_validated_export(path, max_age_hours=max_age_hours)
        return frame, {"source_hash": manifest["csv_sha256"], "source_time": manifest["generated_at_utc"],
                       "source_mode": "FRESH_MANIFEST_VERIFIED", "source_warnings": []}
    sidecar = Path(str(path) + ".manifest.json")
    if sidecar.exists():
        # Historical age allowed; invalid manifest/hash/count is still a hard failure.
        frame, manifest, payload = read_validated_export(path, max_age_hours=None)
        mode = "HISTORICAL_MANIFEST_VERIFIED"
        stamp = manifest["generated_at_utc"]
        warnings = ["Historical test only: freshness is not required. Not approved for migration."]
    else:
        payload = path.read_bytes()
        frame = pd.read_csv(io.BytesIO(payload), dtype=str, keep_default_na=False, encoding="utf-8-sig")
        mode = "HISTORICAL_NO_MANIFEST"
        stamp = "Unknown (no source manifest)"
        warnings = ["Historical test only: no manifest; source age, hash provenance and RMS completeness are unverified."]
    # CSV parsing must not silently accept duplicate headers, malformed or shifted rows.
    reader = csv.reader(io.StringIO(payload.decode("utf-8-sig"), newline=""), strict=True)
    header = next(reader, [])
    if not header or len(set(header)) != len(header):
        raise RuntimeError("Missing or duplicate source CSV headers.")
    for line, row in enumerate(reader, start=2):
        if row and len(row) != len(header):
            raise RuntimeError(f"Malformed CSV record {line}: expected {len(header)} fields, got {len(row)}.")
    if frame.empty:
        raise RuntimeError("No product records in source CSV.")
    rename = {}
    for field, aliases in HISTORICAL_ALIASES.items():
        if field in frame:
            continue
        matches = [a for a in aliases if a in frame]
        if len(matches) > 1:
            raise RuntimeError(f"Ambiguous historical column aliases for {field}: {matches}")
        if matches:
            rename[matches[0]] = field
    # SubDescription3 is an original source field as well; copy instead of removing it.
    for old, new in rename.items():
        frame[new] = frame[old]
    missing = HISTORICAL_REQUIRED.difference(frame.columns)
    if missing:
        raise RuntimeError("Historical source lacks required decision fields: " + ", ".join(sorted(missing)))
    optional_missing = sorted(set(REQUIRED_COLUMNS).difference(frame.columns))
    if optional_missing:
        warnings.append("Unavailable fields (related checks incomplete): " + ", ".join(optional_missing))
        for name in optional_missing:
            frame[name] = ""
    if rename:
        warnings.append("Historical headers recognized: " + ", ".join(f"{a} -> {b}" for a,b in sorted(rename.items())))
    return frame, {"source_hash": hashlib.sha256(payload).hexdigest(), "source_time": stamp,
                   "source_mode": mode, "source_warnings": warnings}


def generate_report(csv_path, workbook, output, *, historical_test=False, live=False,
                    domain="", token="", max_age_hours=6.0, progress=lambda message: None):
    progress("Validating product CSV...")
    candidates, source = read_preflight_source(csv_path, historical_test=historical_test, max_age_hours=max_age_hours)
    progress("Reading mapping workbook...")
    workbook_before = hashlib.sha256(Path(workbook).read_bytes()).hexdigest()
    tabs = read_workbook(workbook)
    if hashlib.sha256(Path(workbook).read_bytes()).hexdigest() != workbook_before:
        raise RuntimeError("Mapping workbook changed while being read.")
    progress("Reading Lightspeed references (GET only)..." if live else "Using workbook reference cache...")
    catalog = live_catalog(tabs, api_domain=domain, token=token) if live else cache_catalog(tabs)
    progress(f"Analyzing {len(candidates):,} products and grouping discrepancies...")
    report = scan(candidates, tabs, catalog, verified_live=live)
    report.update(source, workbook_hash=workbook_before, report_time=datetime.now(timezone.utc).isoformat())
    progress("Writing local browser report...")
    render_report(report, output)
    return report


def main():
    parser = argparse.ArgumentParser(description="Generate a private local RMS preflight browser report; never writes Lightspeed or Sheets.")
    parser.add_argument("--csv", required=True, help="Fresh authoritative bridge CSV; matched manifest required.")
    parser.add_argument("--workbook", required=True, help="Current downloaded LS: importer XLSX (values/formula caches).")
    parser.add_argument("--output", default="rms-preflight.html")
    parser.add_argument("--live", action="store_true", help="Read Lightspeed reference catalogs using authorized credentials; no mutations.")
    parser.add_argument("--historical-test", action="store_true", help="Allow old or absent manifest for TEST ONLY; present invalid manifest still fails.")
    parser.add_argument("--max-age-hours", type=float, default=6.0)
    args = parser.parse_args()
    if not 0 < args.max_age_hours <= 24:
        parser.error("Max age must be positive and no more than 24 hours; final cutover policy is separate.")
    domain = token = ""
    if args.live:
        domain = os.environ.get("LIGHTSPEED_DOMAIN") or input("Lightspeed store domain: ").strip()
        token = os.environ.get("LIGHTSPEED_TOKEN") or getpass.getpass("Authorized Lightspeed API token: ")
    report = generate_report(args.csv, args.workbook, args.output, historical_test=args.historical_test,
                             live=args.live, domain=domain, token=token,
                             max_age_hours=args.max_age_hours, progress=print)
    print(f"Local report: {args.output} (open in browser; contains product data; do not publish)")
    print("Unique candidate discrepancies:", sum(g["state"] == "NEEDS_REVIEW" and g["candidate_count"] > 0 for g in report["groups"]))


if __name__ == "__main__":
    main()
