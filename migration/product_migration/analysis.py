from __future__ import annotations

import re
import hashlib
import json
import os
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Iterable, Optional

import pandas as pd

from rules import decide_product


CATEGORY_REQUIRED = {"RMS Department", "RMS Category"}
CATEGORY_LS_PREFIX = "LS Level"

SUPPLIER_SOURCE_HEADERS = [
    "RMS Supplier",
    "RMS Supplier Name",
    "Old Supplier",
    "Supplier Alias",
    "Source Supplier",
]
SUPPLIER_TARGET_HEADERS = [
    "LS Supplier",
    "Lightspeed Supplier",
    "Mapped Lightspeed Supplier Name",
    "Supplier Name",
    "Primary Supplier",
]

DEFAULT_UNMAPPED_PRIMARY_SUPPLIER = "Other"

# RMS categories intentionally left without a Lightspeed product-category mapping.
# These are empty/legacy/special-system categories and should never be treated as
# migration mapping errors. The LS: importer Mapping sheet remains authoritative
# for all normal product categories.
INTENTIONAL_CATEGORY_EXCLUSIONS = {
    ("games", "rental"),
    ("gift cards", ""),
    ("media", "videos"),
    ("other", "discount"),
    ("other", "online only"),
    ("rewards", "store credit voucher"),
    ("special orders", ""),
}

INTENTIONAL_EXCLUDED_DEPARTMENTS = {
    "homebrew",
}


def is_intentional_category_exclusion(department, category) -> bool:
    dept = norm(department)
    cat = norm(category)
    return dept in INTENTIONAL_EXCLUDED_DEPARTMENTS or (dept, cat) in INTENTIONAL_CATEGORY_EXCLUSIONS


def norm(value) -> str:
    if pd.isna(value):
        return ""
    return re.sub(r"\s+", " ", str(value).strip()).casefold()


def parse_dt(value):
    if pd.isna(value) or value == "":
        return None
    ts = pd.to_datetime(value, errors="coerce", utc=True)
    if pd.isna(ts):
        return None
    return ts.to_pydatetime()


def numeric(value, default=0.0) -> float:
    val = pd.to_numeric(value, errors="coerce")
    return default if pd.isna(val) else float(val)


def boolish(value) -> bool:
    if isinstance(value, bool):
        return value
    if pd.isna(value):
        return False
    return str(value).strip().casefold() in {"1", "true", "yes", "y"}


IDENTITY_STOPWORDS = {
    "the", "and", "for", "with", "from", "pack", "set", "box", "game",
    "model", "edition", "new", "of", "a", "an", "to", "in"
}


def _identity_tokens(value) -> set[str]:
    text = norm(value)
    if not text:
        return set()
    return {
        token for token in re.findall(r"[a-z0-9]+", text)
        if len(token) >= 2 and token not in IDENTITY_STOPWORDS
    }


def web_description_is_trusted(row: pd.Series) -> bool:
    """
    Treat RMS WebDescription as the authoritative expanded product title when
    it is present.

    Hobby Corner intentionally uses WebDescription to work around the RMS Item
    Description character limit, so legitimate titles may have little or no
    token overlap with the abbreviated RMS Description (for example MTG ->
    Magic the Gathering).

    Product identity safety is enforced separately by hard identifier gates
    such as barcode_identity_conflict and source_product_code_collision. Rows
    with those conflicts are REVIEW and never reach a controlled write batch.
    """
    web = "" if pd.isna(row.get("RMS_WebDescription")) else str(row.get("RMS_WebDescription")).strip()
    return bool(web)


def _valid_gtin(value) -> bool:
    raw = "" if value is None or pd.isna(value) else str(value).strip()
    digits = re.sub(r"\D", "", raw)
    if len(digits) not in {8, 12, 13, 14}:
        return False
    nums = [int(x) for x in digits]
    total = 0
    for idx, digit in enumerate(reversed(nums[:-1])):
        total += digit * (3 if idx % 2 == 0 else 1)
    return ((10 - (total % 10)) % 10) == nums[-1]


def source_identity_review_flags(row: pd.Series) -> list[str]:
    """
    Catch strong source-identity conflicts before product creation.

    The hard gate is barcode identity: when a SKU itself is a valid GTIN and
    the row carries a different valid GTIN/UPC, the row is ambiguous and must
    be reviewed. Legacy Web Description quality is handled separately by
    web_description_is_trusted() so abbreviated but legitimate names are not
    over-blocked.
    """
    flags: list[str] = []

    sku = "" if pd.isna(row.get("RMS_SKU")) else str(row.get("RMS_SKU")).strip()
    upc = "" if pd.isna(row.get("RMS_UPC")) else str(row.get("RMS_UPC")).strip()
    aliases = "" if pd.isna(row.get("RMS_Aliases")) else str(row.get("RMS_Aliases")).strip()

    # Some RMS item lookup codes are UPC-A values stored without the leading 0.
    # When that reconstructs to a valid GTIN and conflicts with another valid
    # barcode attached to the row, stop for review instead of guessing.
    sku_digits = re.sub(r"\D", "", sku)
    inferred_sku_gtin = ""
    if sku.isdigit():
        if len(sku_digits) == 11 and _valid_gtin("0" + sku_digits):
            inferred_sku_gtin = "0" + sku_digits
        elif len(sku_digits) in {8, 12, 13, 14} and _valid_gtin(sku_digits):
            inferred_sku_gtin = sku_digits

    candidate_codes = []
    for raw in [upc, *aliases.split("|")]:
        code = re.sub(r"\D", "", str(raw).strip())
        if not code:
            continue
        if len(code) == 11 and _valid_gtin("0" + code):
            code = "0" + code
        if _valid_gtin(code):
            candidate_codes.append(code)

    if inferred_sku_gtin and any(code != inferred_sku_gtin for code in candidate_codes):
        flags.append("barcode_identity_conflict")

    return flags



def validate_rms_export_manifest(
    csv_path: str,
    *,
    max_age_hours: float = 6.0,
    require_manifest: bool = True,
) -> dict:
    """
    Validate the RMS bridge sidecar manifest for the authoritative CSV.

    This prevents a successful migration setup from silently using an older
    product export after new RMS items, suppliers, departments, categories,
    brands/manufacturers, or aliases have been added.
    """
    manifest_path = csv_path + ".manifest.json"
    if not os.path.exists(manifest_path):
        if require_manifest:
            raise RuntimeError(
                f"Missing RMS export manifest: {manifest_path}. "
                "Regenerate the product export with the current RMS bridge and copy "
                "the CSV and its .manifest.json sidecar together."
            )
        return {}

    with open(manifest_path, "r", encoding="utf-8-sig") as handle:
        manifest = json.load(handle)

    generated_raw = str(manifest.get("generated_at_utc") or "").strip()
    expected_hash = str(manifest.get("csv_sha256") or "").strip().casefold()
    expected_rows = manifest.get("export_row_count")

    if not generated_raw or not expected_hash or expected_rows is None:
        raise RuntimeError(
            "RMS export manifest is missing generated_at_utc, csv_sha256, "
            "or export_row_count."
        )

    generated = datetime.fromisoformat(generated_raw.replace("Z", "+00:00"))
    if generated.tzinfo is None:
        generated = generated.replace(tzinfo=timezone.utc)
    age_hours = (datetime.now(timezone.utc) - generated.astimezone(timezone.utc)).total_seconds() / 3600.0
    if age_hours < -0.25:
        raise RuntimeError("RMS export manifest timestamp is unexpectedly in the future.")
    if max_age_hours is not None and age_hours > float(max_age_hours):
        raise RuntimeError(
            f"RMS export is {age_hours:.2f} hours old; maximum allowed age is "
            f"{float(max_age_hours):.2f} hours. Regenerate the RMS product export."
        )

    digest = hashlib.sha256()
    with open(csv_path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    actual_hash = digest.hexdigest().casefold()
    if actual_hash != expected_hash:
        raise RuntimeError(
            "RMS export CSV hash does not match its manifest. Copy/regenerate the "
            "CSV and manifest as a matched pair before migration."
        )

    result = dict(manifest)
    result["manifest_path"] = manifest_path
    result["age_hours"] = age_hours
    return result


def validate_rms_catalog_row_count(manifest: dict, loaded_rows: int) -> None:
    """Reject partial/join-expanded exports even when CSV and hash agree."""
    if not manifest:
        return
    snapshot = manifest.get("rms_snapshot")
    if not isinstance(snapshot, dict) or "item_count" not in snapshot:
        raise RuntimeError("RMS export manifest is missing the direct RMS Item count.")
    try:
        expected_export = int(manifest["export_row_count"])
        item_count = int(snapshot["item_count"])
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("Invalid RMS manifest catalog counts.") from exc
    if loaded_rows <= 0 or expected_export != loaded_rows or item_count != loaded_rows:
        raise RuntimeError(
            f"RMS catalog count mismatch: loaded={loaded_rows}, "
            f"exported={expected_export}, RMS Item={item_count}. Regenerate the full export."
        )


def discover_primary_supplier_mappings(
    candidates: pd.DataFrame,
    supplier_map: dict,
    live_catalog: dict,
    *,
    excluded_source_names: Iterable[str] = (),
) -> tuple[dict, pd.DataFrame]:
    """Add only unique exact live matches for previously unmapped primary suppliers.

    Explicit mappings (including Other), intentional dispositions and the
    Horizon Rockets policy take precedence. Secondary SupplierList names
    are never used. Ambiguous names are returned for a REVIEW gate.
    """
    import difflib

    resolved = dict(supplier_map)
    excluded = {norm(x) for x in excluded_source_names}
    names = {}
    counts = Counter()
    for value in candidates["RMS_Supplier"].fillna("").astype(str):
        key = norm(value)
        if key:
            names.setdefault(key, value.strip())
            counts[key] += 1
    audit = []
    for key, display_name in sorted(names.items()):
        if key in resolved or key == norm("Horizon Hobby Rockets"):
            continue
        entries = live_catalog.get(key, [])
        ids = {uid for uid, _ in entries if uid}
        related = ""
        if key in excluded:
            status = "DISPOSITION_SKIPPED"
            action = "Retain the existing explicit disposition and fallback policy."
        elif len(ids) == 1:
            canonical_name = next(name for uid, name in entries if uid in ids)
            resolved[key] = canonical_name
            related = canonical_name
            status = "LIVE_EXACT_DISCOVERED"
            action = "Use the unique live supplier; reconcile and cache its verified UUID."
        elif len(ids) > 1:
            status = "DUPLICATE_LIVE_NAME"
            related = " | ".join(sorted(ids))
            action = "Hold affected migration candidates in REVIEW; select the intended supplier explicitly."
        else:
            status = "UNMAPPED_FALLBACK"
            related = " | ".join(
                live_catalog[k][0][1]
                for k in difflib.get_close_matches(key, sorted(live_catalog), n=5, cutoff=0.72)
                if live_catalog[k]
            )
            action = "Retain v67 Other fallback; review this supplier before cutover. Near names are suggestions only."
        audit.append({
            "Dimension": "Supplier",
            "Source Value": display_name,
            "Related Value": related,
            "Product Rows": counts[key],
            "Status": status,
            "Action": action,
        })
    return resolved, pd.DataFrame(audit, columns=[
        "Dimension", "Source Value", "Related Value", "Product Rows", "Status", "Action",
    ])


def build_source_freshness_audit(
    candidates: pd.DataFrame,
    category_map: dict,
    supplier_map: dict,
    known_brand_values: Optional[Iterable[str]] = None,
    supplier_discovery_audit: Optional[pd.DataFrame] = None,
) -> pd.DataFrame:
    """
    Surface source dimensions that appeared in the fresh RMS export but are not
    represented by the current migration mappings/reference data.

    This is intentionally separate from write eligibility. For example v67 may
    route an unmapped named supplier to Lightspeed 'Other', but this audit still
    calls out that supplier so a newly-added real vendor cannot pass unnoticed.
    """
    rows = []
    mapped_departments = {dept for dept, _ in category_map.keys() if dept}
    mapped_category_pairs = set(category_map.keys())
    mapped_suppliers = set(supplier_map.keys())
    known_brands = {norm(x) for x in (known_brand_values or []) if norm(x)}

    def values_with_counts(column):
        if column not in candidates.columns:
            return []
        series = candidates[column].fillna("").astype(str).str.strip()
        counts = series[series.ne("")].value_counts()
        return [(value, int(count)) for value, count in counts.items()]

    for department, count in values_with_counts("RMS_Department"):
        key = norm(department)
        if key not in mapped_departments and key not in INTENTIONAL_EXCLUDED_DEPARTMENTS:
            rows.append({
                "Dimension": "Department",
                "Source Value": department,
                "Related Value": "",
                "Product Rows": count,
                "Status": "NEW_OR_UNMAPPED",
                "Action": "Review/add an explicit department/category mapping before cutover.",
            })

    if {"RMS_Department", "RMS_Category"}.issubset(candidates.columns):
        grouped = (
            candidates.assign(
                _dept=candidates["RMS_Department"].fillna("").astype(str).str.strip(),
                _cat=candidates["RMS_Category"].fillna("").astype(str).str.strip(),
            )
            .groupby(["_dept", "_cat"], dropna=False)
            .size()
            .sort_values(ascending=False)
        )
        for (department, category), count in grouped.items():
            key = (norm(department), norm(category))
            if key in mapped_category_pairs or is_intentional_category_exclusion(department, category):
                continue
            rows.append({
                "Dimension": "Department + Category",
                "Source Value": department,
                "Related Value": category,
                "Product Rows": int(count),
                "Status": "NEW_OR_UNMAPPED",
                "Action": "Map this RMS classification explicitly or leave its products in REVIEW.",
            })

    if supplier_discovery_audit is not None:
        rows.extend(supplier_discovery_audit.to_dict("records"))
    else:
        for supplier, count in values_with_counts("RMS_Supplier"):
            key = norm(supplier)
            if key not in mapped_suppliers and key != norm("Horizon Hobby Rockets"):
                rows.append({
                    "Dimension": "Supplier",
                    "Source Value": supplier,
                    "Related Value": "",
                    "Product Rows": count,
                    "Status": "NEW_OR_UNMAPPED",
                    "Action": "Review this supplier even if current fallback would route it to Lightspeed Other.",
                })

    if known_brand_values is not None:
        for brand, count in values_with_counts("Brand"):
            if norm(brand) not in known_brands:
                rows.append({
                    "Dimension": "Manufacturer / Brand",
                    "Source Value": brand,
                    "Related Value": "",
                    "Product Rows": count,
                    "Status": "NEW_OR_UNMAPPED",
                    "Action": "Review/canonicalize the new RMS brand before the product write batch.",
                })

    return pd.DataFrame(
        rows,
        columns=["Dimension", "Source Value", "Related Value", "Product Rows", "Status", "Action"],
    )


def find_category_mapping_sheet(worksheets: dict[str, pd.DataFrame]) -> tuple[str, pd.DataFrame]:
    # Hobby Corner's authoritative RMS Department/Category -> Lightspeed path
    # table is the tab literally named "Mapping". Prefer it explicitly rather
    # than relying on workbook order or a look-alike helper sheet.
    preferred = worksheets.get("Mapping")
    if preferred is not None:
        headers = {str(c).strip() for c in preferred.columns}
        if CATEGORY_REQUIRED.issubset(headers) and any(
            str(c).strip().startswith(CATEGORY_LS_PREFIX) for c in preferred.columns
        ):
            return "Mapping", preferred

    for name, df in worksheets.items():
        headers = {str(c).strip() for c in df.columns}
        if CATEGORY_REQUIRED.issubset(headers) and any(
            str(c).strip().startswith(CATEGORY_LS_PREFIX) for c in df.columns
        ):
            return name, df
    raise ValueError(
        "Could not find category mapping tab. Expected headers including "
        "'RMS Department', 'RMS Category', and at least one 'LS Level ...' column."
    )


def find_supplier_mapping_sheet(worksheets: dict[str, pd.DataFrame]) -> tuple[str, pd.DataFrame, str, str]:
    # Preferred: an explicit RMS/old-supplier -> Lightspeed supplier alias map.
    for name, df in worksheets.items():
        headers = [str(c).strip() for c in df.columns]
        source = next((h for h in SUPPLIER_SOURCE_HEADERS if h in headers), None)
        target = next((h for h in SUPPLIER_TARGET_HEADERS if h in headers), None)
        if source and target and source != target:
            return name, df, source, target

    # Current LS: importer structure: "Supplier ID Map" is the canonical
    # Lightspeed supplier list with Supplier Name + Supplier UUID. In this
    # mode RMS supplier names must match a canonical LS supplier name after
    # normalization; unmatched names are sent to REVIEW rather than guessed.
    preferred = worksheets.get("Supplier ID Map")
    if preferred is not None:
        headers = [str(c).strip() for c in preferred.columns]
        if "Supplier Name" in headers:
            return "Supplier ID Map", preferred, "Supplier Name", "Supplier Name"

    for name, df in worksheets.items():
        headers = [str(c).strip() for c in df.columns]
        if "Supplier Name" in headers and "Supplier UUID" in headers:
            return name, df, "Supplier Name", "Supplier Name"

    raise ValueError(
        "Could not find a supplier mapping or canonical supplier list. Expected either "
        "an RMS/old-supplier -> LS supplier map, or a sheet with 'Supplier Name' "
        "and 'Supplier UUID' (such as 'Supplier ID Map')."
    )


def build_department_lv1_map(category_map: dict[tuple[str, str], dict]) -> dict[str, str]:
    """
    Infer the Lightspeed Level-1 parent for each RMS department from the
    authoritative mapping table.

    Preference order:
      1. unique LV1 used by the department;
      2. an LV1 whose normalized name matches the RMS department;
      3. the most frequently used LV1, but only when there is a single winner.

    Ambiguous ties are left unresolved rather than guessed.
    """
    roots_by_department: dict[str, list[str]] = defaultdict(list)
    for (dept_key, _cat_key), mapped in category_map.items():
        if not dept_key:
            continue
        levels = mapped.get("levels") or []
        if levels:
            roots_by_department[dept_key].append(str(levels[0]).strip())

    out: dict[str, str] = {}
    for dept_key, roots in roots_by_department.items():
        roots = [x for x in roots if x]
        if not roots:
            continue
        normalized_unique = {}
        for root in roots:
            normalized_unique.setdefault(norm(root), root)
        if len(normalized_unique) == 1:
            out[dept_key] = next(iter(normalized_unique.values()))
            continue
        if dept_key in normalized_unique:
            out[dept_key] = normalized_unique[dept_key]
            continue

        counts = Counter(norm(root) for root in roots)
        top_count = max(counts.values())
        winners = [key for key, count in counts.items() if count == top_count]
        if len(winners) == 1:
            out[dept_key] = normalized_unique[winners[0]]

    return out


def build_category_map(df: pd.DataFrame) -> dict[tuple[str, str], dict]:
    # Google Sheets can contain duplicate visible headers (for example several
    # columns all named "LS Level3"). Access by positional index so pandas does
    # not return a Series for duplicate column names.
    columns = [str(c).strip() for c in df.columns]
    try:
        dept_idx = columns.index("RMS Department")
        cat_idx = columns.index("RMS Category")
    except ValueError as exc:
        raise ValueError(
            "Category mapping sheet must contain 'RMS Department' and 'RMS Category'."
        ) from exc

    ls_indexes = [
        i for i, c in enumerate(columns)
        if c.startswith(CATEGORY_LS_PREFIX)
    ]

    mapping = {}
    for row in df.itertuples(index=False, name=None):
        dept = row[dept_idx] if dept_idx < len(row) else ""
        cat = row[cat_idx] if cat_idx < len(row) else ""
        key = (norm(dept), norm(cat))
        if not any(key):
            continue

        levels = []
        for i in ls_indexes:
            value = row[i] if i < len(row) else ""
            if pd.isna(value):
                continue
            text = str(value).strip()
            if text:
                levels.append(text)

        entry = {
            "levels": levels,
            "path": " > ".join(levels),
        }
        if key in mapping and norm(mapping[key].get("path")) != norm(entry.get("path")):
            raise ValueError(
                "Conflicting category mapping rows for "
                f"department={dept!r}, category={cat!r}: "
                f"{mapping[key].get('path')!r} vs {entry.get('path')!r}"
            )
        mapping[key] = entry

    return mapping


def build_supplier_map(df: pd.DataFrame, source_col: str, target_col: str) -> dict[str, str]:
    """
    Build primary-supplier migration aliases.

    RMS_Supplier is sourced from Item.SupplierID (the RMS primary supplier).
    This mapping must never be applied to secondary SupplierList relationships.

    Supplier fallback rule:
    - Explicit mappings are honored.
    - Any blank or unmapped RMS primary supplier falls back to the canonical
      Lightspeed supplier named "Other".
    - "Other" is an intentional catch-all migration supplier, not a review-only
      placeholder. Its UUID is reconciled against live Lightspeed during setup.
    """
    out = {}
    for _, row in df.iterrows():
        source_raw = "" if pd.isna(row.get(source_col)) else str(row.get(source_col)).strip()
        target = "" if pd.isna(row.get(target_col)) else str(row.get(target_col)).strip()
        disposition = norm(row.get("Disposition")) if "Disposition" in df.columns else ""

        if disposition == "do not migrate":
            continue
        if not target:
            continue

        source = "" if norm(source_raw) == "(blank rms supplier)" else norm(source_raw)

        if source in out and norm(out[source]) != norm(target):
            raise ValueError(
                f"Conflicting supplier mapping rows for {source_raw!r}: "
                f"{out[source]!r} vs {target!r}"
            )
        out[source] = target
    return out


def resolve_category_by_catalog_name(
    rms_category,
    category_catalog_paths: Optional[Iterable[str]],
) -> str:
    """
    Recover a Lightspeed category from the RMS category name when PAM/RMS has
    the wrong department. Only return a destination when the category name
    resolves uniquely across the Lightspeed category catalog.

    Exact segment matches win. A unique prefix match is allowed for compact RMS
    names such as "3D" -> "3D Puzzles".
    """
    cat = norm(rms_category)
    if not cat or not category_catalog_paths:
        return ""

    exact = []
    prefix = []
    for raw_path in category_catalog_paths:
        path = str(raw_path).strip()
        if not path:
            continue
        segments = [seg.strip() for seg in path.split(">") if seg.strip()]
        for seg in segments:
            nseg = norm(seg)
            if nseg == cat:
                exact.append(path)
                break
            if (
                len(cat) >= 2
                and (nseg.startswith(cat + " ") or cat.startswith(nseg + " "))
            ):
                prefix.append(path)
                break

    exact_unique = list(dict.fromkeys(exact))
    if len(exact_unique) == 1:
        return exact_unique[0]

    prefix_unique = list(dict.fromkeys(prefix))
    if not exact_unique and len(prefix_unique) == 1:
        return prefix_unique[0]

    return ""


def analyze_candidates(
    candidates: pd.DataFrame,
    category_map: dict,
    supplier_map: dict,
    category_catalog_paths: Optional[Iterable[str]] = None,
    supplier_discovery_status: Optional[dict] = None,
    approved_category_fallback: str = "",
) -> pd.DataFrame:
    rows = []

    for _, row in candidates.iterrows():
        decision = decide_product(
            quantity=numeric(row.get("RMS_Quantity")),
            inactive=boolish(row.get("Inactive")),
            do_not_order=boolish(row.get("DoNotOrder")),
            last_sold=parse_dt(row.get("LastSold")),
            last_received=parse_dt(row.get("LastReceived")),
            reorder_point=numeric(row.get("RMS_ReorderPoint")),
            restock_level=numeric(row.get("RMS_RestockLevel")),
            supplier_name=row.get("RMS_Supplier"),
            sku=row.get("RMS_SKU"),
        )

        result = dict(row)
        result.update(asdict(decision))

        rms_department = row.get("RMS_Department")
        rms_category = row.get("RMS_Category")
        dept_key = norm(rms_department)
        cat_key = (dept_key, norm(rms_category))
        cat = category_map.get(cat_key)
        intentional_category_exclusion = is_intentional_category_exclusion(
            rms_department, rms_category
        )

        category_path = cat["path"] if cat else ""
        category_name_recovered = False
        fallback_applied = False

        # If PAM/RMS moved a category without its department, recover by the
        # category name only when it identifies one unique Lightspeed path.
        if not intentional_category_exclusion and not category_path:
            recovered_path = resolve_category_by_catalog_name(
                rms_category, category_catalog_paths
            )
            if recovered_path:
                category_path = recovered_path
                category_name_recovered = True

        if not intentional_category_exclusion and not category_path:
            category_path = approved_category_fallback or "General > No Category"
            fallback_applied = True

        result["LS_Category_Path"] = category_path
        result["Category_Mapped"] = bool(
            (cat and cat.get("path")) or category_name_recovered
            or (fallback_applied and approved_category_fallback)
        )
        result["Category_Name_Recovered"] = category_name_recovered
        result["Category_Fallback_Applied"] = fallback_applied
        result["Category_Fallback_Needs_Create"] = False
        result["Category_Intentionally_Excluded"] = intentional_category_exclusion
        result["Migration_Review_Flags"] = (
            ("approved_category_other" if approved_category_fallback else "unmapped_category_fallback") if fallback_applied else ""
        )

        if intentional_category_exclusion:
            result["migration_status"] = "EXCLUDE"
            existing = result.get("review_reason", "")
            result["review_reason"] = "; ".join(
                [x for x in [existing, "Intentional non-migrating RMS category"] if x]
            )

        # RMS_Supplier is the primary supplier from Item.SupplierID. Do not use
        # secondary SupplierList relationships for supplier mapping. Hobby
        # Corner intentionally uses the Lightspeed supplier "Other" whenever
        # the RMS primary supplier is blank or has no explicit mapping.
        primary_supplier_key = norm(row.get("RMS_Supplier"))
        brand_key = norm(row.get("Brand"))
        on_hand_qty = numeric(row.get("RMS_Quantity"))
        supplier_special_route = ""
        discovery_status = (supplier_discovery_status or {}).get(primary_supplier_key, "")

        # Horizon Hobby Rockets is a retired/legacy supplier bucket. In-stock
        # Estes-branded rocket items should use the live ESTES supplier; all
        # other Horizon Hobby Rockets rows intentionally fall back to Other.
        if primary_supplier_key == norm("Horizon Hobby Rockets"):
            if on_hand_qty > 0 and (
                brand_key == norm("Estes")
                or brand_key.startswith(norm("Estes") + " ")
            ):
                supplier = "ESTES"
                supplier_special_route = "horizon_rockets_in_stock_estes"
            else:
                supplier = "Other"
                supplier_special_route = "horizon_rockets_other"
            supplier_fallback = True
        elif discovery_status == "DUPLICATE_LIVE_NAME" and primary_supplier_key not in supplier_map:
            supplier = str(row.get("RMS_Supplier")).strip()
            supplier_fallback = False
        else:
            supplier = supplier_map.get(primary_supplier_key, "")
            supplier_fallback = not bool(supplier)
            if supplier_fallback:
                supplier = "Other"

        result["Supplier_Fallback_Applied"] = supplier_fallback
        result["Supplier_Special_Route"] = supplier_special_route
        result["LS_Supplier"] = supplier
        ambiguous_supplier = discovery_status == "DUPLICATE_LIVE_NAME" and not supplier_special_route
        result["Supplier_Mapped"] = bool(supplier) and not ambiguous_supplier
        result["Supplier_Discovery_Status"] = discovery_status or (
            "SPECIAL_ROUTE" if supplier_special_route else
            "REFERENCE_MAPPING" if not supplier_fallback else
            "BLANK_FALLBACK" if not primary_supplier_key else "UNMAPPED_FALLBACK"
        )

        mapping_reasons = []
        if ambiguous_supplier:
            mapping_reasons.append("Multiple live Lightspeed suppliers share this normalized name")
        if discovery_status in ("DUPLICATE_LIVE_NAME", "UNMAPPED_FALLBACK", "DISPOSITION_SKIPPED"):
            flag = {
                "DUPLICATE_LIVE_NAME": "supplier_live_name_ambiguous",
                "UNMAPPED_FALLBACK": "unmapped_supplier_fallback",
                "DISPOSITION_SKIPPED": "supplier_disposition_fallback",
            }[discovery_status]
            result["Migration_Review_Flags"] = ",".join(
                p for p in [result["Migration_Review_Flags"], flag] if p
            )
        if fallback_applied and not intentional_category_exclusion and not approved_category_fallback:
            mapping_reasons.append(
                "Unmapped category - proposed fallback is General > No Category"
            )
        elif not result["Category_Mapped"] and not intentional_category_exclusion:
            mapping_reasons.append("Unmapped category")

        web_description = "" if pd.isna(row.get("RMS_WebDescription")) else str(row.get("RMS_WebDescription")).strip()
        web_description_trusted = web_description_is_trusted(row)
        result["Web_Description_Trusted"] = web_description_trusted
        if web_description and not web_description_trusted:
            existing_flags = [
                x for x in str(result.get("Migration_Review_Flags", "")).split(",")
                if x
            ]
            result["Migration_Review_Flags"] = ",".join(
                dict.fromkeys([*existing_flags, "web_description_untrusted"])
            )

        sku_text = "" if pd.isna(row.get("RMS_SKU")) else str(row.get("RMS_SKU")).strip()
        if sku_text and not re.fullmatch(r"[a-zA-Z0-9_/()#|.\-]+", sku_text):
            existing_flags = [
                x for x in str(result.get("Migration_Review_Flags", "")).split(",")
                if x
            ]
            result["Migration_Review_Flags"] = ",".join(
                dict.fromkeys([*existing_flags, "invalid_lightspeed_sku"])
            )
            mapping_reasons.append(
                "SKU contains characters Lightspeed does not accept"
            )

        identity_flags = source_identity_review_flags(row)
        if identity_flags:
            existing_flags = [
                x for x in str(result.get("Migration_Review_Flags", "")).split(",")
                if x
            ]
            result["Migration_Review_Flags"] = ",".join(
                dict.fromkeys([*existing_flags, *identity_flags])
            )
            mapping_reasons.extend(
                {
                    "barcode_identity_conflict": "Conflicting valid barcode identity on RMS row",
                }[flag]
                for flag in identity_flags
            )

        if mapping_reasons and result["migration_status"] != "EXCLUDE":
            result["migration_status"] = "REVIEW"
            existing = result.get("review_reason", "")
            result["review_reason"] = "; ".join(
                [x for x in [existing, *mapping_reasons] if x]
            )

        # Critical cutover rule: RMS quantity must never become Lightspeed opening stock.
        result["Opening_Inventory_To_Import"] = 0
        result["Migration_Flags"] = "Aging Stock" if bool(result.get("aging_stock")) else ""

        rows.append(result)

    analyzed = pd.DataFrame(rows)
    if analyzed.empty:
        return analyzed

    # Lightspeed product codes must be unique across the catalog. Detect
    # collisions within the source candidate set before selecting a write batch.
    # Only non-EXCLUDE rows participate because excluded legacy duplicates do
    # not create a catalog conflict at cutover.
    candidate_mask = analyzed["migration_status"].isin(["READY", "REVIEW"])
    code_owners: dict[str, set[int]] = {}
    row_codes: dict[int, set[str]] = {}

    for idx, row in analyzed[candidate_mask].iterrows():
        codes: set[str] = set()
        sku = "" if pd.isna(row.get("RMS_SKU")) else str(row.get("RMS_SKU")).strip()
        upc = "" if pd.isna(row.get("RMS_UPC")) else str(row.get("RMS_UPC")).strip()
        aliases = "" if pd.isna(row.get("RMS_Aliases")) else str(row.get("RMS_Aliases")).strip()
        for code in [sku, upc, *aliases.split("|")]:
            clean = str(code).strip()
            if clean:
                codes.add(clean.casefold())
        row_codes[idx] = codes
        for code in codes:
            code_owners.setdefault(code, set()).add(idx)

    collision_codes = {
        code: owners for code, owners in code_owners.items()
        if len(owners) > 1
    }
    for idx, codes in row_codes.items():
        conflicts = sorted(code for code in codes if code in collision_codes)
        if not conflicts:
            continue
        analyzed.at[idx, "migration_status"] = "REVIEW"
        existing_flags = [
            x for x in str(analyzed.at[idx, "Migration_Review_Flags"] or "").split(",")
            if x
        ]
        analyzed.at[idx, "Migration_Review_Flags"] = ",".join(
            dict.fromkeys([*existing_flags, "source_product_code_collision"])
        )
        existing_reason = str(analyzed.at[idx, "review_reason"] or "").strip()
        collision_reason = "Source product code collision: " + ", ".join(conflicts)
        analyzed.at[idx, "review_reason"] = "; ".join(
            [x for x in [existing_reason, collision_reason] if x]
        )

    return analyzed


def split_outputs(df: pd.DataFrame) -> dict[str, pd.DataFrame]:
    return {
        "READY": df[df["migration_status"] == "READY"].copy(),
        "REVIEW": df[df["migration_status"] == "REVIEW"].copy(),
        "EXCLUDE": df[df["migration_status"] == "EXCLUDE"].copy(),
    }


def summary(df: pd.DataFrame) -> pd.DataFrame:
    status = df["migration_status"].value_counts(dropna=False).rename_axis("Status").reset_index(name="Products")
    return status
