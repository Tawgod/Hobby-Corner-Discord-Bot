"""Explicit migration safety limits and repair selection."""
READ_ONLY_MAX_HOURS = 96
LIVE_MAX_HOURS = 6
WRITE_FLAGS = ("ENABLE_PRODUCT_CREATE_TEST","ENABLE_IMAGE_REPAIR_TEST","ENABLE_REORDER_TEST","ENABLE_CLEANUP_TEST","ENABLE_CATEGORY_RECONCILE","ENABLE_MISSING_BRAND_CREATE","ENABLE_TRACKING_REPAIR")

def freshness_limit(config):
    return LIVE_MAX_HOURS if any(config.get(flag, False) for flag in WRITE_FLAGS) else READ_ONLY_MAX_HOURS

def require_live_source(config, validator):
    manifest = validator(config["RMS_DRIVE_FILE"], max_age_hours=LIVE_MAX_HOURS, require_manifest=True)
    if not config.get("source_hash") or manifest["csv_sha256"] != config["source_hash"]:
        raise RuntimeError("Source changed or setup incomplete; rerun setup before writes.")
    return manifest

def select_tracking_skus(preview, explicit, mode):
    eligible = preview.loc[preview["Status"].eq("REPAIR_ELIGIBLE") & preview["Migration ID Match"].eq(True),"SKU"].tolist()
    if len(eligible)!=len(set(eligible)):
        raise ValueError("Duplicate repair SKUs; reconcile first.")
    if mode=="FIRST_FIVE":
        return eligible[:5]
    if mode=="ALL":
        return eligible
    if mode=="EXPLICIT":
        if not explicit or len(explicit)!=len(set(explicit)) or not set(explicit).issubset(eligible):
            raise ValueError("Provide unique eligible explicit SKUs.")
        return list(explicit)
    raise ValueError("Invalid tracking selection mode.")
