"""Non-destructive, durable migration exception reporting.

One compact visible tab, plus a hidden product-data archive for later review.
This module NEVER retries, renames or updates a Lightspeed product.
"""
import json
import pandas as pd

VISIBLE_TAB = "Migration Errors"
DETAIL_TAB = "Migration Error Details"
VISIBLE = ["Item Name", "SKU", "Issue", "Lightspeed Product ID"]
BASE = ["Run ID", "SKU", "Item Name", "RMS Item ID",
        "Lightspeed Product ID", "Issue", "Original Error", "Review Status",
        "Source SHA256", "Approved Plan SHA256", "Approved UTC", "Store",
        "Approved Payload JSON", "Import Receipt JSON"]

def _text(value):
    if value is None:
        return ""
    return str(value)

def summarize_error(message):
    msg = _text(message).strip()
    if "Read-back mismatch: supplier" in msg:
        return "Supplier verification mismatch — review later"
    if "Already exists for your retailer" in msg:
        return "Same name exists — check item identity later"
    return msg[:500] or "Import failure — review later"

def _key(row):
    return (_text(row.get("Run ID")).strip(),
            _text(row.get("SKU")).strip().casefold())

def error_rows(history, plan, prior_rows=None):
    """Accumulate held errors by run/SKU; never collapse distinct same-name SKUs.

    Preserve archived plan data and human review fields between refreshes.
    Each source preview field is saved, as is the entire approved create payload.
    """
    archived = {}
    for row in prior_rows or []:
        if not isinstance(row, dict):
            continue
        key = _key(row)
        if all(key):
            archived[key] = dict(row)

    plan_rows = {
        _text(entry["preview"].get("SKU")).strip().casefold(): entry
        for entry in plan["rows"]
    }
    for receipt in history:
        if _text(receipt.get("Run ID")).strip() != _text(plan["run_id"]).strip():
            continue
        if _text(receipt.get("Status")).strip().upper() != "ERROR":
            continue
        key = _key(receipt)
        entry = plan_rows.get(key[1])
        if not key[1] or entry is None:
            raise RuntimeError("Missing approved source plan for held import SKU; report not overwritten.")
        preview = entry["preview"]
        name = _text(preview.get("Name") or entry["payload"].get("name"))
        merged = dict(archived.get(key, {}))
        merged.update({
            "Run ID": _text(plan["run_id"]),
            "SKU": _text(preview.get("SKU")),
            "Item Name": name,
            "RMS Item ID": _text(preview.get("RMS Item ID")),
            "Lightspeed Product ID": _text(receipt.get("Product ID")),
            "Issue": summarize_error(receipt.get("Error")),
            "Original Error": _text(receipt.get("Error")),
            "Source SHA256": _text(plan.get("source_sha256")),
            "Approved Plan SHA256": _text(plan.get("sha256")),
            "Approved UTC": _text(plan.get("approved_utc")),
            "Store": _text(plan.get("store")),
            "Approved Payload JSON": json.dumps(entry["payload"], ensure_ascii=False, separators=(",", ":")),
            "Import Receipt JSON": json.dumps(receipt, ensure_ascii=False, separators=(",", ":")),
        })
        merged["Review Status"] = merged.get("Review Status") or "DEFERRED — PO / PRODUCT MANAGER"
        for field, value in preview.items():
            merged["Preview: " + field] = (json.dumps(value, ensure_ascii=False, separators=(",", ":"))
                                             if isinstance(value, (list, dict)) else _text(value))
        archived[key] = merged

    # Import names and original payload, not just an error label. No raw source is changed.
    return list(archived.values())

def _write_tab(ws, headers, records):
    if ws.row_count < len(records)+15:
        ws.resize(rows=max(100,len(records)+15))
    if ws.col_count < len(headers):
        ws.resize(cols=len(headers))
    # Verify full field widths before clearing any existing data.
    data = [[_text(row.get(c)) for c in headers] for row in records]
    if any(len(cell)>49000 for row in data for cell in row):
        raise RuntimeError("Error archive has an oversized field; existing tabs left untouched.")
    ws.clear()
    ws.update([headers] + data, "A1", value_input_option="RAW")
    ws.freeze(rows=1)

def _read_rows_as_text(ws):
    """Never numericise SKU/barcode cells (leading zeros are product identity)."""
    matrix = ws.get_all_values()
    if not matrix:
        return []
    columns = [str(h).strip() for h in matrix[0]]
    if not columns or not all(columns) or len(columns) != len(set(columns)):
        raise RuntimeError("Ambiguous error/history worksheet headers; no reporting rewrite.")
    return [{h: (row[i] if i < len(row) else "") for i,h in enumerate(columns)}
            for row in matrix[1:] if any(str(v).strip() for v in row)]


def refresh_error_worksheet(book, plan):
    """Copy error payloads into hidden archive; publish an employee-friendly view.

    Sources: immutable approved plan + append-only Migration Run History.
    Writes only Google Sheets reporting tabs. Never changes migration journal,
    approved plan, product record, inventory, or other tracking sheets.
    """
    import gspread
    try:
        history = _read_rows_as_text(book.worksheet("Migration Run History"))
    except gspread.WorksheetNotFound:
        raise RuntimeError("Migration Run History tab missing; refusing to invent error records.")
    try:
        details = book.worksheet(DETAIL_TAB)
        prior = _read_rows_as_text(details)
    except gspread.WorksheetNotFound:
        details = book.add_worksheet(title=DETAIL_TAB, rows=1500, cols=45)
        prior = []
    records = error_rows(history,plan,prior_rows=prior)
    if not records:
        raise RuntimeError("No recorded errors found. Preserve current report rather than erase it.")
    headers = list(BASE)
    for row in prior:
        for column in row:
            if column not in headers:
                headers.append(column)
    for row in records:
        for column in row:
            if column not in headers:
                headers.append(column)
    # Write durable details first, preserving every approved preview field and payload.
    _write_tab(details, headers, records)
    details.hide()
    try:
        visible = book.worksheet(VISIBLE_TAB)
    except gspread.WorksheetNotFound:
        visible = book.add_worksheet(title=VISIBLE_TAB, rows=100, cols=4)
    # Do not silently erase existing visible errors absent from the hidden archive.
    _write_tab(visible, VISIBLE, records)
    return len(records)
