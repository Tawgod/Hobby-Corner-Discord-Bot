"""Read-only source snapshot and delta helpers for RMS product migration."""
from __future__ import annotations

import hashlib
import io
import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from analysis import validate_rms_catalog_row_count, validate_rms_export_manifest

IDENTITY = "RMS_ItemID"
DISPLAY_FIELDS = {
    "RMS_SKU": "SKU",
    "RMS_DepartmentID": "Department ID",
    "RMS_Department": "Department",
    "RMS_CategoryID": "Category ID",
    "RMS_Category": "Category",
    "RMS_SupplierID": "Supplier ID",
    "RMS_Supplier": "Supplier",
    "Brand": "Brand",
    "RMS_UPC": "UPC",
    "RMS_Aliases": "Aliases",
}
DELTA_COLUMNS = [
    "RMS Item ID", "Change", "Changed Fields",
    *[f"{prefix} {label}" for label in DISPLAY_FIELDS.values()
      for prefix in ("Previous", "Current")],
]


def read_validated_export(path, *, max_age_hours=6.0, require_manifest=True):
    """Analyze the exact bytes validated by the manifest, not a later file read."""
    path = Path(path)
    manifest = validate_rms_export_manifest(
        str(path), max_age_hours=max_age_hours, require_manifest=require_manifest,
    )
    csv_bytes = path.read_bytes()
    if manifest and hashlib.sha256(csv_bytes).hexdigest() != str(manifest["csv_sha256"]).strip().lower():
        raise RuntimeError("RMS CSV changed after manifest validation; copy a matched export again.")
    frame = pd.read_csv(io.BytesIO(csv_bytes), dtype=str, keep_default_na=False)
    validate_rms_catalog_row_count(manifest, len(frame))
    return frame, manifest, csv_bytes


def _indexed(frame):
    if not frame.columns.is_unique or IDENTITY not in frame:
        raise RuntimeError("RMS catalog must contain unique columns and RMS_ItemID.")
    out = frame.fillna("").astype(str).copy()
    out[IDENTITY] = out[IDENTITY].str.strip()
    if out[IDENTITY].eq("").any() or out[IDENTITY].duplicated().any():
        raise RuntimeError("RMS catalog has blank or duplicate item IDs.")
    return out.set_index(IDENTITY)


def _manifest_bytes(manifest):
    raw = {k: v for k, v in manifest.items() if k not in ("manifest_path", "age_hours")}
    return (json.dumps(raw, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def _write_immutable(path, content):
    try:
        with path.open("xb") as handle:
            handle.write(content)
    except FileExistsError:
        if path.read_bytes() != content:
            raise RuntimeError(f"Existing snapshot artifact differs; refusing overwrite: {path}")


def archive_validated_export(archive_dir, frame, manifest, csv_bytes):
    """Save a matched export/manifest pair without replacing prior observations.

    An archive is not an approved baseline or a migration authorization.
    """
    if not manifest:
        raise RuntimeError("Cannot archive an unverified RMS export.")
    _indexed(frame)
    validate_rms_catalog_row_count(manifest, len(frame))
    if hashlib.sha256(csv_bytes).hexdigest() != str(manifest["csv_sha256"]).strip().lower():
        raise RuntimeError("Cannot archive CSV bytes that do not match the manifest.")
    sidecar = _manifest_bytes(manifest)
    key = hashlib.sha256(sidecar).hexdigest()
    folder = Path(archive_dir) / key
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "HCDB Test Items.csv"
    _write_immutable(path, csv_bytes)
    _write_immutable(Path(str(path) + ".manifest.json"), sidecar)
    return path


def verify_same_source(baseline_manifest, current_manifest):
    before = str(baseline_manifest.get("source_database") or "").strip().casefold()
    after = str(current_manifest.get("source_database") or "").strip().casefold()
    if not before or not after or before != after:
        raise RuntimeError("Baseline and current export must identify the same RMS source database.")
    # Compare only chronological observations. An old baseline need not meet
    # the current-run age threshold; its hash and counts must still match.
    def timestamp(manifest):
        return datetime.fromisoformat(str(manifest["generated_at_utc"]).replace("Z", "+00:00"))
    if timestamp(baseline_manifest) > timestamp(current_manifest):
        raise RuntimeError("RMS baseline is newer than the current export.")


def compare_catalogs(baseline, current):
    """Compare every exported field by stable RMS item ID, preserving code strings."""
    old = _indexed(baseline)
    new = _indexed(current)
    if set(old.columns) != set(new.columns):
        raise RuntimeError("RMS export schemas differ; reconcile the baseline before comparison.")
    new = new.reindex(columns=old.columns)
    common = old.index.intersection(new.index)
    differences = old.loc[common].ne(new.loc[common])
    records = []

    def record(item, kind, fields):
        row = {
            "RMS Item ID": item,
            "Change": kind,
            "Changed Fields": " | ".join(fields),
        }
        for field, label in DISPLAY_FIELDS.items():
            row[f"Previous {label}"] = old.at[item, field] if item in old.index and field in old.columns else ""
            row[f"Current {label}"] = new.at[item, field] if item in new.index and field in new.columns else ""
        records.append(row)

    for item in sorted(new.index.difference(old.index)):
        record(item, "NEW", [])
    for item in sorted(old.index.difference(new.index)):
        record(item, "REMOVED", [])
    for item in sorted(differences.index[differences.any(axis=1)]):
        record(item, "CHANGED", sorted(differences.columns[differences.loc[item]].tolist()))
    return pd.DataFrame(records, columns=DELTA_COLUMNS)


def attach_migration_status(delta, analyzed):
    status = _indexed(analyzed)["migration_status"]
    result = delta.copy()
    result["Current Migration Status"] = result["RMS Item ID"].map(status)
    removed = result["Change"].eq("REMOVED")
    if result.loc[~removed, "Current Migration Status"].isna().any():
        raise RuntimeError("A current RMS delta record is missing from migration analysis.")
    result.loc[removed, "Current Migration Status"] = "NOT_IN_CURRENT_SOURCE"
    return result


def save_delta_report(report_dir, delta, baseline_manifest, current_manifest):
    folder = Path(report_dir)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    path = folder / f"rms-catalog-delta-{stamp}.csv"
    report = delta.copy()
    report["Baseline CSV SHA256"] = baseline_manifest["csv_sha256"]
    report["Current CSV SHA256"] = current_manifest["csv_sha256"]
    with path.open("x", encoding="utf-8", newline="") as handle:
        report.to_csv(handle, index=False)
    return path
