"""Read-only first-full-import safety assessment.

Pure function: no provider calls, file writes, or changes to Lightspeed.
The notebook owns source manifest/availability checks via existing helpers.
"""
from collections import Counter

CUTOFF_DATE = "2026-12-25"


def post_cutoff_exceptions(source_records, eligible_skus):
    """Identify new RMS products to hold for separate manual Lightspeed entry.

    Fail closed when an eligible SKU is ambiguous or an existing date malformed.
    Uses immutable source data only; returns an auditable table, never writes.
    """
    import pandas as pd
    required = {"RMS_SKU", "RMS_ItemID", "DateCreated"}
    if not required.issubset(source_records.columns):
        raise RuntimeError("Cannot check product cutoff: missing " + ", ".join(sorted(required-set(source_records.columns))))
    allowed = {str(x).strip().casefold() for x in eligible_skus}
    rows = source_records.loc[source_records["RMS_SKU"].fillna("").astype(str).str.strip().str.casefold().isin(allowed),
                              ["RMS_SKU", "RMS_ItemID", "DateCreated"]].copy()
    sku_keys = rows["RMS_SKU"].fillna("").astype(str).str.strip().str.casefold()
    if sku_keys.duplicated().any():
        raise RuntimeError("Duplicate eligible source SKU during cutoff assessment.")
    dates = rows["DateCreated"].fillna("").astype(str).str.strip().str.slice(0, 10)
    invalid = dates.ne("") & ~dates.str.fullmatch(r"\d{4}-\d{2}-\d{2}")
    if invalid.any():
        raise RuntimeError("Invalid RMS DateCreated for eligible product; review source, do not override.")
    held = rows.loc[dates.gt(CUTOFF_DATE)].copy()
    held["Reason"] = "RMS_CREATED_AFTER_DECEMBER_25_CUTOFF"
    return held.reset_index(drop=True)


def review(preview, payloads, verification, product_audit, *, expected_source, source_hash,
           approved_source_manifest, catalogue_size=None, source_records=None):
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
    # A full-import approval must never accidentally approve the old 250-item
    # rehearsal when a Colab global was changed after a previous setup.
    # A genuinely ineligible/held subset should be explicitly reported instead
    # of silently treating it as a complete plan.
    selected_keys = set(map(str, keys))
    if source_records is not None:
        excluded = post_cutoff_exceptions(source_records, allowed)
        excluded_keys = set(excluded["RMS_SKU"].astype(str).str.strip())
        if excluded_keys & selected_keys:
            add("Post-cutoff exclusions", False,
                "Post-cutoff RMS products remain in the import preview; re-run full setup.")
        else:
            add("Post-cutoff exclusions", True,
                f"{len(excluded_keys)} post-cutoff RMS creations held for manual Lightspeed entry.")
        allowed -= excluded_keys
    missing_from_preview = allowed - selected_keys
    add("Full eligible product coverage", not missing_from_preview and bool(allowed)
        and selected_keys == allowed and len(selected_keys) == len(allowed),
        f"{len(selected_keys)} preview SKUs / {len(allowed)} live eligible; "
        f"{len(missing_from_preview)} eligible SKUs omitted from preview. "
        "Re-run full setup, or review why omitted products cannot be safely migrated.")
    # December 25 RMS product cutoff: new RMS records after the cutoff
    # must be entered into Lightspeed manually, not created by migration.
    # RMS bridge DateCreated is exported as a local ISO date string.
    if source_records is not None:
        required = {"RMS_ItemID", "DateCreated"}
        if not required.issubset(source_records.columns):
            add("Post-cutoff creation guard", False, "RMS Item ID or DateCreated missing; cannot assess cutoff.")
        else:
            source_ids = source_records["RMS_ItemID"].fillna("").astype(str).str.strip()
            source_dates = source_records["DateCreated"].fillna("").astype(str).str.slice(0, 10)
            chosen_ids = set(preview["RMS Item ID"].fillna("").astype(str).str.strip()) if "RMS Item ID" in preview else set()
            in_scope = source_ids.isin(chosen_ids)
            selected = source_dates[in_scope]
            invalid = selected.ne("") & ~selected.str.fullmatch(r"\d{4}-\d{2}-\d{2}")
            new = selected.gt("2026-12-25") & ~invalid
            add("Post-cutoff creation guard", not bool(invalid.any()) and not bool(new.any()),
                f"{int(new.sum())} preview products created in RMS after 2026-12-25; {int(invalid.sum())} invalid source dates. New products must be entered into Lightspeed manually.")
    blocked = set(product_audit.get("blocked", {}))
    pending = product_audit.get("pending", [])
    add("No attempted SKU in pending work", not blocked.intersection(x["preview"]["SKU"].strip().casefold() for x in pending),
        f"{len(blocked)} held writes; {len(pending)} safe pending")
    if catalogue_size is not None:
        add("Live catalogue inspected", catalogue_size > 0, f"{catalogue_size} Lightspeed products")
    return items
