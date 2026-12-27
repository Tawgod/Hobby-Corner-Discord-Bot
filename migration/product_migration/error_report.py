"""Compact, non-destructive migration error report from immutable plan and history.

Google Sheets is a reporting mirror. Never change approved plans, checkpoints,
Lightspeed products, or prior history when refreshing this view.
"""
import pandas as pd

COLUMNS = ["SKU", "Item Name", "Issue", "Lightspeed Product ID", "Run ID"]

def summarize_error(message):
    msg = str(message or "").strip()
    if "Read-back mismatch: supplier" in msg:
        return "Supplier details differ from approved import"
    if "Already exists for your retailer" in msg:
        return "Name already exists — verify separate product"
    return msg[:500] or "Import failed; review receipt"

def error_rows(history, plan, prior_rows=None):
    """Accumulate recorded errors, preserving earlier runs and their names.

    No automatic removal even if source results are later overwritten.
    Reconciliation is a separate explicitly approved workflow.
    """
    rows = {}
    for entry in prior_rows or []:
        if not isinstance(entry, dict):
            continue
        sku = str(entry.get("SKU","")).strip()
        run = str(entry.get("Run ID","")).strip()
        if sku and run:
            rows[(run, sku.casefold())] = {k:str(entry.get(k,"")) for k in COLUMNS}
    names = {str(x["preview"]["SKU"]).strip().casefold():
             str(x["preview"].get("Name") or "")
             for x in plan["rows"]}
    for entry in history:
        if str(entry.get("Run ID","")) != str(plan["run_id"]):
            continue
        sku = str(entry.get("SKU","")).strip()
        if not sku or str(entry.get("Status","")).strip().upper() != "ERROR":
            continue
        key = (str(plan["run_id"]),sku.casefold())
        rows[key] = {
            "SKU":sku,
            "Item Name":names.get(sku.casefold(), ""),
            "Issue":summarize_error(entry.get("Error","")),
            "Lightspeed Product ID":str(entry.get("Product ID","") or ""),
            "Run ID":str(plan["run_id"]),
        }
    return pd.DataFrame(list(rows.values()), columns=COLUMNS)


def refresh_error_worksheet(book, plan):
    """Update the friendly report ONLY; no product API calls or history edits."""
    import gspread
    try:
        source = book.worksheet("Migration Run History")
        history = source.get_all_records()
    except gspread.WorksheetNotFound:
        history = []
    try:
        destination = book.worksheet("Migration Errors")
        prior = destination.get_all_records()
    except gspread.WorksheetNotFound:
        destination = book.add_worksheet(title="Migration Errors",rows=1500,cols=5)
        prior = []
    result = error_rows(history,plan,prior_rows=prior)
    needed = max(100, len(result)+15)
    if destination.row_count < needed:
        destination.resize(rows=needed)
    if destination.col_count < len(COLUMNS):
        destination.resize(cols=len(COLUMNS))
    destination.clear()
    destination.update([COLUMNS]+result.fillna("").astype(str).values.tolist(),"A1",value_input_option="RAW")
    destination.freeze(rows=1)
    return len(result)
