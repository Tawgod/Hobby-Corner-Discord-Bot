"""Read-only first-full-import safety assessment.

Pure function: no provider calls, file writes, or changes to Lightspeed.
The notebook owns source manifest/availability checks via existing helpers.
"""
from collections import Counter

def review(preview, payloads, verification, product_audit, *, expected_source, source_hash,
           approved_source_manifest, catalogue_size=None):
    items = []
    def add(name, passed, detail):
        items.append({"Check": name, "Result": "PASS" if passed else "BLOCK", "Detail": str(detail)})
    keys = preview["SKU"].fillna("").astype(str).str.strip() if "SKU" in preview else []
    clean = [x.casefold() for x in keys]
    add("Immutable RMS source hash", bool(source_hash) and source_hash == expected_source == approved_source_manifest.get("csv_sha256"),
        "All source hash values must match.")
    add("Preview and payload alignment", len(preview) > 0 and len(preview) == len(payloads),
        f"{len(preview)} preview rows, {len(payloads)} payloads")
    add("Unique nonblank SKU", bool(clean) and all(clean) and len(clean) == len(set(clean)),
        f"{len(clean)} SKUs; {len(set(clean))} unique normalized")
    add("RMS Item IDs", ("RMS Item ID" in preview and preview["RMS Item ID"].fillna("").astype(str).str.strip().ne("").all()
         and not preview["RMS Item ID"].fillna("").astype(str).duplicated().any()),
        "Each selected product must have one distinct RMS Item ID.")
    add("Category destination", ("Category UUID" in preview and preview["Category UUID"].fillna("").astype(str).str.strip().ne("").all()),
        "Every selected product must have a mapped or verified fallback leaf category UUID.")
    add("Supplier destination", ("Supplier UUID" in preview and preview["Supplier UUID"].fillna("").astype(str).str.strip().ne("").all()),
        "Every selected product must have a resolved Lightspeed supplier UUID.")
    add("Opening inventory", ("Opening Inventory" in preview and
         preview["Opening Inventory"].fillna("0").astype(str).isin(["0", "0.0", "0.00"]).all()),
        "No RMS stock is imported; physical count is authoritative.")
    add("Write flags", "Write Enabled" in preview and
        not preview["Write Enabled"].astype(str).str.strip().str.casefold().isin(["true","yes","1"]).any(),
        "Preview should remain read-only until explicit confirmation.")
    allowed = set(verification.loc[verification["Verification"].isin(["MISSING_NEW","MISSING_RETRY"]), "SKU"].astype(str)) if "Verification" in verification and "SKU" in verification else set()
    add("Live missing-product coverage", bool(clean) and set(map(str,keys)).issubset(allowed),
        f"{len(allowed)} eligible according to verified live catalogue")
    blocked = set(product_audit.get("blocked", {}))
    pending = product_audit.get("pending", [])
    add("No attempted SKU in pending work", not blocked.intersection(x["preview"]["SKU"].strip().casefold() for x in pending),
        f"{len(blocked)} held writes; {len(pending)} safe pending")
    if catalogue_size is not None:
        add("Live catalogue inspected", catalogue_size > 0, f"{catalogue_size} Lightspeed products")
    return items
