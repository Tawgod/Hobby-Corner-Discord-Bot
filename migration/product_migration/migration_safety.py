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

def select_tracking_skus(preview, explicit, mode, limit=None):
    mode = str(mode).strip().upper()
    if limit is not None and (type(limit) is not int or limit <= 0):
        raise ValueError("Batch limit must be a positive integer.")
    eligible = preview.loc[preview["Status"].eq("REPAIR_ELIGIBLE") & preview["Migration ID Match"].eq(True),"SKU"].tolist()
    if len(eligible)!=len(set(eligible)):
        raise ValueError("Duplicate repair SKUs; reconcile first.")
    if mode=="FIRST_FIVE":
        return eligible[:5]
    if mode=="ALL":
        return eligible if limit is None else eligible[:limit]
    if mode=="EXPLICIT":
        if not explicit or len(explicit)!=len(set(explicit)) or not set(explicit).issubset(eligible):
            raise ValueError("Provide unique eligible explicit SKUs.")
        if limit is not None and len(explicit)>limit:
            raise ValueError("Explicit selection exceeds batch limit.")
        return list(explicit)
    raise ValueError("Invalid tracking selection mode.")


def periodic_source_guard(config, validator, interval=60):
    """Revalidate source periodically, and before first item; no replay."""
    import time
    last = None
    def check():
        nonlocal last
        now = time.monotonic()
        if last is None or now-last >= interval:
            require_live_source(config, validator)
            last = now
    return check
