"""Safe batch checkpoint inspection and incremental Google Sheets reporting."""
import json
import csv
import os
from pathlib import Path

SUCCESS={"CREATED","REPAIRED_EXISTING","SKIPPED_EXISTING"}

def journal_state(path):
    entries=[json.loads(line) for line in Path(path).read_text(encoding="utf8").splitlines() if line.strip()]
    starts=[e for e in entries if e.get("event")=="START"]
    if len(starts)!=1: raise ValueError("Expected one START event.")
    context={k:starts[0].get(k) for k in ("store","source_sha256","run_id")}
    intents={}
    receipts={}
    for e in entries:
        kind=e.get("event")
        if kind not in ("PRODUCT_INTENT","PRODUCT_RECEIPT"): continue
        if any(e.get(k)!=v for k,v in context.items()): raise ValueError("Journal context mismatch.")
        sku=e.get("SKU")
        if not sku: raise ValueError("Blank SKU in journal.")
        if kind=="PRODUCT_INTENT":
            if sku in intents: raise ValueError("Duplicate product intent.")
            intents[sku]=e
        else:
            if sku not in intents or sku in receipts: raise ValueError("Orphan/duplicate receipt.")
            receipts[sku]=e.get("receipt") or {}
    incomplete=sorted(set(intents)-set(receipts))
    unverified=sorted(sku for sku,r in receipts.items() if r.get("Status") not in SUCCESS or r.get("Product Fields Verified") is not True)
    return {"intents":len(intents),"receipts":len(receipts),"incomplete":incomplete,"unverified":unverified}

def snapshot_results(root,journal,frame):
    folder=Path(root)/"Migration Checkpoints"
    folder.mkdir(parents=True,exist_ok=True)
    path=folder/(Path(journal).stem+"-results.csv")
    with path.open("x",encoding="utf-8-sig",newline="") as f:
        writer=csv.writer(f)
        writer.writerow(frame.columns.tolist())
        writer.writerows(frame.fillna("").astype(str).values.tolist())
        f.flush();os.fsync(f.fileno())
    return path

def write_workspace_chunks(ws,frame,chunk=100):
    if chunk<=0: raise ValueError("Invalid chunk.")
    rows=frame.fillna("").astype(str).values.tolist()
    if ws.col_count<len(frame.columns): ws.resize(cols=len(frame.columns))
    if ws.row_count<len(rows)+10: ws.resize(rows=len(rows)+10)
    ws.clear()
    ws.update([frame.columns.tolist()],"A1")
    for start in range(0,len(rows),chunk):
        ws.update(rows[start:start+chunk],f"A{start+2}")

def append_unique_history(ws,frame,chunk=100):
    """Re-read existing rows per chunk; skip run/SKU pairs already written."""
    if chunk<=0 or not {"Run ID","SKU"}.issubset(frame.columns): raise ValueError("History requires Run ID/SKU and valid chunks.")
    data=ws.get_all_values()
    headers=[str(h).strip() for h in data[0]] if data else []
    if not headers:
        headers=list(frame.columns)
        ws.update([headers],"A1")
    else:
        missing=[h for h in frame.columns if h not in headers]
        if missing:
            headers+=missing
            ws.update([headers],"A1")
    pair_list=list(zip(frame["Run ID"].astype(str),frame["SKU"].astype(str)))
    if len(pair_list)!=len(set(pair_list)): raise ValueError("Duplicate Run ID/SKU input.")
    total=0
    for start in range(0,len(frame),chunk):
        prior=ws.get_all_values()
        seen={(r[headers.index("Run ID")],r[headers.index("SKU")]) for r in prior[1:] if len(r)>max(headers.index("Run ID"),headers.index("SKU"))}
        out=[]
        for _,row in frame.iloc[start:start+chunk].iterrows():
            pair=(str(row["Run ID"]),str(row["SKU"]))
            if pair not in seen:
                out.append([str(row.get(h,"")) for h in headers])
                seen.add(pair)
        if out:
            ws.append_rows(out,value_input_option="RAW",insert_data_option="INSERT_ROWS")
            total+=len(out)
    return total
