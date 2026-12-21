"""Migration rehearsal reports and explicitly approved, zero-stock tracking repair."""
import json
import time
import os
from pathlib import Path
from datetime import datetime, timezone
from decimal import Decimal
import uuid
import pandas as pd
import requests
from import_verification import host, text, key, compare_fields
from test_harness import build_standard_family_payload


class Checkpoint:
    """Append intent before every product attempt, then receipt; never auto-replay."""
    def __init__(self, root, *, store, source_hash, run_id):
        folder=Path(root)/"Migration Checkpoints"
        folder.mkdir(parents=True,exist_ok=True)
        self.path=folder/(datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")+"-"+uuid.uuid4().hex[:8]+".jsonl")
        self.context={"store":host(store),"source_sha256":source_hash,"run_id":run_id}
        with self.path.open("x",encoding="utf8") as f:
            f.write(json.dumps({"event":"START","utc":datetime.now(timezone.utc).isoformat(),**self.context})+"\n")
            f.flush()
            os.fsync(f.fileno())
    def __call__(self, event, row, receipt=None):
        data={**self.context,"event":event,"utc":datetime.now(timezone.utc).isoformat(),
              "SKU":text(row.get("SKU")),"RMS Item ID":text(row.get("RMS Item ID"))}
        if receipt is not None:
            # No credentials, request URLs, or raw exception/provider bodies.
            fields = ("SKU","Product ID","Status","Product Fields Verified","Inventory Tracking Verified","Opening Inventory")
            if event == "REORDER_RECEIPT":
                fields = ("SKU","Product ID","Status","Verified","Inventory Unchanged","Reorder Point Proposed","Restock Level Proposed")
            data["receipt"]={k:receipt.get(k) for k in fields}
        with self.path.open("a",encoding="utf8") as f:
            f.write(json.dumps(data,default=str)+"\n")
            f.flush()
            os.fsync(f.fileno())


def grouped_mapping_review(result):
    active=result.loc[result["migration_status"].isin(["READY","REVIEW"])].copy()
    supplier=active.loc[active["Supplier_Discovery_Status"].eq("UNMAPPED_FALLBACK") | ~active["Supplier_Mapped"].astype(bool)]
    brand=active.loc[~active["Brand_Mapped"].astype(bool)]
    def summarize(frame,cols):
        return (frame.groupby(cols+["migration_status"],dropna=False).size().unstack(fill_value=0)
                .reindex(columns=["READY","REVIEW"],fill_value=0).reset_index()
                .assign(Total=lambda x:x["READY"]+x["REVIEW"]).sort_values("Total",ascending=False))
    return summarize(supplier,["RMS_Supplier","LS_Supplier"]),summarize(brand,["Brand","LS_Brand"])


def detail(pid,sku,*,api_domain,token):
    base=host(api_domain)
    if not text(token) or not text(pid):
        raise ValueError("Product ID and token required.")
    res=requests.get(f"{base}/api/2.0/products/{pid}",headers={"Authorization":f"Bearer {token}","Accept":"application/json"},timeout=45,allow_redirects=False)
    if res.status_code!=200:
        raise RuntimeError(f"Product detail GET HTTP {res.status_code}")
    body=res.json()
    row=body.get("data") if isinstance(body,dict) else None
    if not isinstance(row,dict) or row.get("id")!=pid or row.get("sku")!=sku:
        raise RuntimeError("Product detail identity does not match.")
    if type(row.get("has_inventory")) is not bool:
        raise RuntimeError("Authoritative has_inventory missing or not boolean.")
    return row


def tracking_preview(report,*,api_domain,token):
    affected=report.loc[report["Verification"].eq("PRESENT_FIELD_REVIEW") & (
        report["Field Differences"].str.contains("inventory tracking",regex=False) |
        report["Unavailable Fields"].str.contains("inventory tracking",regex=False))]
    out=[]
    for index,(_,r) in enumerate(affected.iterrows(),1):
        if index == 1 or index % 10 == 0:
            print(f"Detail verification {index}/{len(affected)}",flush=True)
        pid,sku=text(r["Product ID"]),text(r["SKU"])
        historical=set(text(r["Historical IDs"]).split(" | "))
        entry={"SKU":sku,"Product ID":pid,"Migration ID Match":pid in historical,"Status":"","Error":""}
        try:
            live=detail(pid,sku,api_domain=api_domain,token=token)
            entry["Status"]="TRACKING_ENABLED" if live["has_inventory"] else ("REPAIR_ELIGIBLE" if pid in historical else "HOLD_NOT_MIGRATION_OWNED")
        except Exception as exc:
            entry["Status"]="DETAIL_UNVERIFIED"
            entry["Error"]=type(exc).__name__+": "+str(exc)
        out.append(entry)
    return pd.DataFrame(out,columns=["SKU","Product ID","Migration ID Match","Status","Error"])


def inventory_levels(pid,*,api_domain,token):
    # Existing provider inventory query uses POST for a read, not a mutation.
    res=requests.post(host(api_domain)+"/api/2026-04/inventory",headers={"Authorization":f"Bearer {token}","Accept":"application/json"},
        json={"product_id":pid,"variants":False,"size":100,"sort_direction":"desc"},timeout=45,allow_redirects=False)
    if res.status_code!=200:
        raise RuntimeError(f"Inventory query HTTP {res.status_code}")
    body=res.json()
    rows=body if isinstance(body,list) else body.get("data") if isinstance(body,dict) else None
    if not isinstance(rows,list) or len(rows)>=100:
        raise RuntimeError("Inventory coverage incomplete.")
    out={}
    for r in rows:
        if not isinstance(r,dict) or r.get("product_id")!=pid or not text(r.get("outlet_id")) or r["outlet_id"] in out:
            raise RuntimeError("Unexpected inventory identity.")
        q=Decimal(text(r.get("current_inventory_level")))
        if not q.is_finite():
            raise RuntimeError("Invalid stock quantity.")
        out[r["outlet_id"]]=q
    return out


def repair_tracking(preview,approved_skus,*,api_domain,token,checkpoint,progress=None,before_product=None):
    """Only explicit approved, migration-owned, confirmed false, zero-stock products.
    Stop on first uncertainty; do not automatically retry a PUT."""
    allowed=preview.loc[preview["Status"].eq("REPAIR_ELIGIBLE") & preview["Migration ID Match"]]
    approved=list(approved_skus)
    if not approved or len(set(approved))!=len(approved) or not set(approved).issubset(set(allowed["SKU"])):
        raise ValueError("Supply unique explicit approved eligible SKUs.")
    results=[]
    started=time.monotonic()
    for index,(_,r) in enumerate(allowed.loc[allowed["SKU"].isin(approved)].iterrows(),1):
        pid,sku=r["Product ID"],r["SKU"]
        if before_product is not None:
            before_product()
        item_started=time.monotonic()
        def report(stage):
            if progress is not None:
                progress(index,len(approved),sku,stage,time.monotonic()-started,time.monotonic()-item_started)
        report("Checking product detail")
        live=detail(pid,sku,api_domain=api_domain,token=token)
        if live["has_inventory"]:
            results.append({"SKU":sku,"Product ID":pid,"Status":"ALREADY_ENABLED"})
            report("Already enabled")
            continue
        report("Checking zero stock")
        before=inventory_levels(pid,api_domain=api_domain,token=token)
        if any(q!=0 for q in before.values()):
            raise RuntimeError(f"{sku}: nonzero stock; held for manual review.")
        report("Writing checkpoint intent")
        checkpoint("TRACKING_INTENT",r)
        report("Sending tracking PUT")
        res=requests.put(host(api_domain)+f"/api/2.1/products/{pid}",
            headers={"Authorization":f"Bearer {token}","Accept":"application/json"},
            json={"common":{"track_inventory":True}},timeout=45,allow_redirects=False)
        if not res.ok:
            raise RuntimeError(f"{sku}: tracking PUT uncertain (HTTP {res.status_code}); reconcile before retry.")
        report("Verifying stock")
        after=inventory_levels(pid,api_domain=api_domain,token=token)
        report("Verifying product detail")
        verified=detail(pid,sku,api_domain=api_domain,token=token)
        if not verified["has_inventory"] or any(q!=0 for q in after.values()) or any(after.get(k,Decimal(0))!=q for k,q in before.items()):
            raise RuntimeError(f"{sku}: tracking/stock read-back failed; stop and reconcile.")
        receipt={"SKU":sku,"Product ID":pid,"Status":"TRACKING_REPAIRED","Inventory Tracking Verified":True}
        report("Saving receipt")
        checkpoint("TRACKING_RECEIPT",r,receipt)
        report("Completed")
        results.append(receipt)
    return pd.DataFrame(results)


def refresh_flag_status(old, current_keys, current_source_keys, *, now):
    """Only resolve automatically open flags on SKUs present in current source.
    Reopened auto-resolved flags become Needs Review; manual dispositions survive."""
    out=old.copy()
    keys=out["SKU"].fillna("").astype(str).str.strip().str.casefold()+"||"+out["Flag Type"].fillna("").astype(str).str.strip().str.casefold()
    present=out["SKU"].fillna("").astype(str).str.strip().str.casefold().isin(current_source_keys)
    state=out["Review Status"].fillna("").astype(str)
    resolved=present & ~keys.isin(current_keys) & state.isin(["","Needs Review"])
    out.loc[resolved,"Review Status"]="Resolved — No Longer Detected"
    out.loc[resolved,"Resolved At"]=now
    reopened=keys.isin(current_keys) & state.eq("Resolved — No Longer Detected")
    out.loc[reopened,"Review Status"]="Needs Review"
    out.loc[reopened,"Resolved At"]=""
    return out
