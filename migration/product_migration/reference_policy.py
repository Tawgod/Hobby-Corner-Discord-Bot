"""Owner-approved reference defaults; verified live destinations only."""
import pandas as pd
from analysis import norm


def category_paths(frame):
    out={}
    for _,row in frame.iterrows():
        path=" > ".join(str(row[c]).strip() for c in ("Level 1","Level 2","Level 3") if pd.notna(row.get(c)) and str(row.get(c)).strip())
        uid=str(row.get("UUID") or "").strip()
        if path and uid:
            out.setdefault(norm(path),set()).add(uid)
    return out


def verified_other(frame, path):
    paths=category_paths(frame)
    k=norm(path)
    if len(paths.get(k,set()))!=1 or any(p.startswith(k+" > ") for p in paths):
        return ""
    return path


def approved_missing_category_mappings(category_map, live_frame, other):
    """Only missing exact mapped destinations; never replace ambiguous or parent paths."""
    live=category_paths(live_frame)
    if not other:
        return category_map, {}
    updated=dict(category_map)
    redirected={}
    for k,entry in category_map.items():
        path=str(entry.get("path") or "").strip()
        if path and norm(path) not in live:
            redirected[k]=path
            updated[k]={"path":other,"levels":[p.strip() for p in other.split(">")]}
    return updated,redirected


def unassign_missing_brands(result, brand_map, audit):
    out=result.copy()
    out["Brand_Approved_Unassigned"]=False
    out["Brand_Original_Destination"]=out["LS_Brand"]
    missing={norm(x) for x in audit.loc[audit["Status"].eq("NAME_NOT_FOUND"),"Brand Name"]} if not audit.empty else set()
    duplicate={norm(x) for x in audit.loc[audit["Status"].eq("DUPLICATE_LIVE_NAME"),"Brand Name"]} if not audit.empty else set()
    # Never allow stale UUIDs for missing or duplicate names.
    for k in missing|duplicate:
        brand_map.pop(k,None)
    keys=out["LS_Brand"].fillna("").map(norm)
    mask=keys.isin(missing) & out["migration_status"].ne("EXCLUDE")
    out.loc[mask,"Brand_Approved_Unassigned"]=True
    out.loc[mask,"LS_Brand"]=""
    out.loc[mask,"Migration_Review_Flags"]=out.loc[mask,"Migration_Review_Flags"].fillna("").map(lambda x: ",".join(p for p in [str(x),"approved_brand_unassigned"] if p))
    out["Brand_Mapped"]=out["LS_Brand"].fillna("").map(lambda x:not norm(x) or norm(x) in brand_map)
    return out
