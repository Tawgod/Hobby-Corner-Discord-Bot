import asyncio
import json
import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo

import httpx
import psycopg
from psycopg.types.json import Jsonb
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
log = logging.getLogger("rewards")

API_VERSION = os.getenv("LIGHTSPEED_API_VERSION", "2026-07")
# Same Lightspeed store connection the other Hobby Corner services use (reference
# variables on Railway); the older names still work.
DOMAIN_PREFIX = (os.getenv("LIGHTSPEED_DOMAIN_PREFIX") or os.getenv("LIGHTSPEED_DOMAIN") or "").strip()
TOKEN = (os.getenv("LIGHTSPEED_ACCESS_TOKEN") or os.getenv("LIGHTSPEED_TOKEN") or "").strip()
# Customer groups and promotions (2026-10 API). Tests may point at a stand-in.
GROUPS_API_VERSION = os.getenv("LIGHTSPEED_GROUPS_API_VERSION", "2026-10")
API_ORIGIN = os.getenv("LIGHTSPEED_API_ORIGIN_FOR_TESTS", "").strip()
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
ADMIN_KEY = os.getenv("REWARDS_ADMIN_KEY", "").strip()
DRY_RUN = os.getenv("REWARDS_DRY_RUN", "true").lower() == "true"
LOOKBACK_DAYS = int(os.getenv("REWARDS_LOOKBACK_DAYS", "91"))
RUN_HOUR_UTC = int(os.getenv("REWARDS_RUN_HOUR_UTC", "5"))

TIERS = [
    (Decimal(os.getenv("REWARDS_TIER_4_SPEND", "800")), int(os.getenv("REWARDS_TIER_4_DISCOUNT", "12"))),
    (Decimal(os.getenv("REWARDS_TIER_3_SPEND", "500")), int(os.getenv("REWARDS_TIER_3_DISCOUNT", "9"))),
    (Decimal(os.getenv("REWARDS_TIER_2_SPEND", "250")), int(os.getenv("REWARDS_TIER_2_DISCOUNT", "7"))),
    (Decimal(os.getenv("REWARDS_TIER_1_SPEND", "125")), int(os.getenv("REWARDS_TIER_1_DISCOUNT", "5"))),
    (Decimal("0"), 0),
]
THRESHOLDS = sorted(x[0] for x in TIERS if x[0] > 0)
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
LSID = re.compile(r"[A-Za-z0-9_-]{1,80}")

FIELDS = {
    "rms_customer_id": ("RMS Customer ID", "string", False),
    "rewards_discount": ("Rewards Discount", "string", True),
    "rewards_sales_to_next_tier": ("Sales to Next Tier", "string", True),
    "rewards_status": ("Rewards Status", "string", True),
    "rewards_rolling_sales": ("Rewards Rolling Sales", "string", False),
    "rewards_calculated_tier": ("Rewards Calculated Tier", "integer", False),
    "rewards_override_tier": ("Rewards Override Tier", "integer", False),
    "rewards_excluded": ("Rewards Excluded", "boolean", False),
    "rewards_last_calculated": ("Rewards Last Calculated", "date", False),
}

def money(v):
    return Decimal(v).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

def tier_for(total):
    for minimum, discount in TIERS:
        if total >= minimum:
            return discount
    return 0

def next_tier(total):
    for threshold in THRESHOLDS:
        if total < threshold:
            return threshold, money(threshold - total)
    return None, Decimal("0.00")

def db():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not configured")
    return psycopg.connect(DATABASE_URL)

def init_db():
    with db() as conn, conn.cursor() as cur:
        cur.execute("""create table if not exists customer_identity_map(
            rms_customer_id text primary key, lightspeed_customer_id text not null unique,
            legacy_discount integer null, created_at timestamptz not null default now(),
            updated_at timestamptz not null default now())""")
        cur.execute("""create table if not exists rms_customer_staging(
            rms_customer_id text primary key, payload jsonb not null, legacy_discount integer null,
            synced_at timestamptz not null default now())""")
        cur.execute("""create table if not exists rms_transaction_staging(
            source_ref text primary key, rms_customer_id text not null, sale_date timestamptz not null,
            pretax_amount numeric(14,2) not null, payload jsonb not null,
            synced_at timestamptz not null default now())""")
        cur.execute("create index if not exists rms_tx_customer_date_idx on rms_transaction_staging(rms_customer_id,sale_date)")
        cur.execute("""create table if not exists discord_customer_staging(
            source_ref text primary key,
            discord_user_id text null,
            customer_name text null,
            phone text null,
            email text null,
            discord_sheet_name text null,
            discord_server_name text null,
            payload jsonb not null,
            active boolean not null default true,
            synced_at timestamptz not null default now())""")
        cur.execute("create index if not exists discord_customer_user_idx on discord_customer_staging(discord_user_id)")
        cur.execute("create index if not exists discord_customer_email_idx on discord_customer_staging(lower(email))")
        cur.execute("""create table if not exists rewards_customer_settings(
            customer_id text primary key, excluded boolean not null default false,
            override_tier integer null, legacy_discount integer null, special_discount integer null, notes text null,
            updated_at timestamptz not null default now())""")
        cur.execute("alter table rewards_customer_settings add column if not exists special_discount integer null")
        cur.execute("""create table if not exists rewards_legacy_transactions(
            id bigserial primary key, customer_id text not null, sale_date timestamptz not null,
            pretax_amount numeric(14,2) not null, source_ref text null unique,
            created_at timestamptz not null default now())""")
        cur.execute("create index if not exists rewards_legacy_customer_date_idx on rewards_legacy_transactions(customer_id,sale_date)")
        cur.execute("""create table if not exists rewards_snapshot(
            customer_id text primary key, customer_name text null,
            rolling_sales numeric(14,2) not null default 0,
            legacy_sales numeric(14,2) not null default 0,
            lightspeed_sales numeric(14,2) not null default 0,
            calculated_tier integer not null default 0,
            effective_tier integer not null default 0,
            sales_to_next_tier numeric(14,2) not null default 0,
            next_tier_threshold numeric(14,2) null,
            status text not null default 'Automatic',
            calculated_at timestamptz not null default now())""")
        cur.execute("""create table if not exists rewards_runs(
            id bigserial primary key, started_at timestamptz not null,
            completed_at timestamptz null, status text not null,
            customers_count integer not null default 0, error text null)""")
        cur.execute("""create table if not exists rms_bridge_jobs(
            id bigserial primary key,
            job_type text not null,
            status text not null default 'queued',
            requested_at timestamptz not null default now(),
            started_at timestamptz null,
            completed_at timestamptz null,
            worker_name text null,
            result_text text null,
            error_text text null)""")
        cur.execute("alter table rms_bridge_jobs add column if not exists args jsonb null")
        cur.execute("""create table if not exists rewards_config(id integer primary key check (id=1), config jsonb not null,
            updated_at timestamptz not null default now(), updated_by text null)""")
        cur.execute("""create table if not exists rewards_links(kind text not null, percent integer not null, lightspeed_id text null,
            signature text null, updated_at timestamptz not null default now(), primary key(kind,percent))""")
        cur.execute("alter table rewards_runs add column if not exists trigger text null")
        cur.execute("alter table rewards_runs add column if not exists mode text null")
        cur.execute("alter table rewards_runs add column if not exists started_by text null")
        cur.execute("alter table rewards_runs add column if not exists summary jsonb null")
        cur.execute("alter table rewards_snapshot add column if not exists email text null")
        cur.execute("alter table rewards_snapshot add column if not exists phone text null")
        cur.execute("alter table rewards_snapshot add column if not exists group_note text null")
        cur.execute("alter table rewards_customer_settings add column if not exists updated_by text null")
        cur.execute("create index if not exists rms_bridge_jobs_status_idx on rms_bridge_jobs(status,requested_at)")
        conn.commit()

class Lightspeed:
    def __init__(self):
        if not DOMAIN_PREFIX or not TOKEN:
            raise RuntimeError("LIGHTSPEED_DOMAIN_PREFIX and LIGHTSPEED_ACCESS_TOKEN are required")
        origin = API_ORIGIN or f"https://{DOMAIN_PREFIX}.retail.lightspeed.app"
        self.base = f"{origin}/api/{API_VERSION}"
        self.gbase = f"{origin}/api/{GROUPS_API_VERSION}"
        self.headers = {"Authorization": f"Bearer {TOKEN}", "Accept": "application/json"}

    async def get(self, path, params=None):
        async with httpx.AsyncClient(timeout=60) as client:
            r = await client.get(self.base + path, headers=self.headers, params=params)
            r.raise_for_status()
            return r.json()

    async def post(self, path, payload):
        async with httpx.AsyncClient(timeout=60) as client:
            r = await client.post(self.base + path, headers={**self.headers, "Content-Type":"application/json"}, json=payload)
            r.raise_for_status()
            return r.json()

    async def search(self, resource_type, **params):
        offset = 0
        while True:
            q = {"type": resource_type, "page_size": 1000, "offset": offset, **params}
            body = await self.get("/search", q)
            data = body.get("data", body if isinstance(body, list) else [])
            if not data:
                break
            for item in data:
                yield item
            if len(data) < 1000:
                break
            offset += len(data)

    # Called only when the saved mode allows writes (test customers or live).
    async def ensure_fields(self):
        body = await self.get("/workflows/custom_fields")
        existing = {x.get("name") for x in body.get("data", [])}
        for name, (title, typ, visible) in FIELDS.items():
            if name in existing:
                continue
            await self.post("/workflows/custom_fields", {
                "entity":"customer","name":name,"title":title,"type":typ,
                "visible_in_ui":visible,"editable_in_ui":False,"print_on_receipt":False})

    async def set_fields(self, customer_id, values):
        encoded = []
        for name, value in values.items():
            typ = FIELDS[name][1]
            item = {"name":name}
            item[{"integer":"integer_value","boolean":"boolean_value","date":"date_value"}.get(typ,"string_value")] = value
            encoded.append(item)
        await self.post("/workflows/custom_fields/values", {
            "entity":"customer","entity_id":customer_id,"values":encoded})

    # ---- customer groups, promotions and product filters (2026-10 API)
    async def send(self, method, url, payload=None):
        async with httpx.AsyncClient(timeout=60) as client:
            r = await client.request(method, url, headers={**self.headers, **({"Content-Type":"application/json"} if payload is not None else {})},
                                     **({"json":payload} if payload is not None else {}))
            r.raise_for_status()
            return r.json() if r.content else None

    async def collection(self, name, limit=5000):
        out, after = [], 0
        while len(out) < limit:
            body = await self.send("GET", f"{self.gbase}/{name}?page_size=1000&after={after}")
            data = (body or {}).get("data") or []
            out += [x for x in data if not x.get("deleted_at")]
            top = ((body or {}).get("version") or {}).get("max")
            if not data or top is None or len(data) < 1000:
                break
            after = top
        return out

    async def create_group(self, name):
        body = await self.send("POST", f"{self.gbase}/customer_groups", {"name": name})
        return (body or {}).get("data") or {}

    async def add_to_group(self, group_id, ids):
        for i in range(0, len(ids), 100):
            await self.send("POST", f"{self.gbase}/customer_groups/{group_id}/customers", {"customer_ids": ids[i:i+100]})

    async def remove_from_group(self, group_id, ids):
        for i in range(0, len(ids), 100):
            await self.send("DELETE", f"{self.gbase}/customer_groups/{group_id}/customers", {"customer_ids": ids[i:i+100]})

    async def save_promotion(self, promotion_id, body):
        if promotion_id:
            r = await self.send("PUT", f"{self.gbase}/promotions/{promotion_id}", body)
        else:
            r = await self.send("POST", f"{self.gbase}/promotions", body)
        return ((r or {}).get("data") or {}).get("id") or promotion_id

def sale_pretax(sale):
    if sale.get("total_price") is not None:
        return Decimal(str(sale["total_price"]))
    totals = sale.get("totals") or {}
    if totals.get("total_price") is not None:
        return Decimal(str(totals["total_price"]))
    total = Decimal("0")
    for li in sale.get("line_items", sale.get("register_sale_products", [])) or []:
        qty = Decimal(str(li.get("quantity",0)))
        pricing = li.get("pricing") or {}
        price = Decimal(str(pricing.get("price", li.get("price",0))))
        discount = Decimal(str(pricing.get("discount", li.get("discount",0)) or 0))
        total += qty * (price - discount)
    return total

def display_name(c):
    d = c.get("customer", c)
    return " ".join(x for x in [d.get("first_name"),d.get("last_name")] if x) or d.get("company_name") or d.get("email") or d.get("id","Unknown")

# ---------------------------------------------------------------------------
# Settings the store edits on the website (Owner, 2026-12-22): tiers, look-back,
# automatic run, dry run / test customers / live, and items left out of Rewards.
# Environment variables only seed the first saved copy.
MODES = ("dry_run", "test", "live")
FILTER_KINDS = {"tag": ("tags", "tag_id"), "brand": ("brands", "brand_id"),
                "type": ("product_types", "type_id"), "supplier": ("suppliers", "supplier_id")}
STORE_TZ = "America/Chicago"
RUN_LOCK = asyncio.Lock()

def default_config():
    tiers = sorted(({"spend": float(sp), "percent": int(pc)} for sp, pc in TIERS if sp > 0), key=lambda t: t["spend"])
    hour = (datetime.now(timezone.utc).replace(hour=RUN_HOUR_UTC, minute=0)).astimezone(ZoneInfo(STORE_TZ)).hour
    return {"tiers": tiers, "lookbackDays": LOOKBACK_DAYS, "autoRun": {"enabled": True, "hour": hour},
            "mode": "dry_run" if DRY_RUN else "live", "testCustomerIds": [],
            "exclusions": {k: [] for k in FILTER_KINDS}, "channels": ["Register"]}

def check_config(c):
    """Returns a clean copy or raises ValueError with a message for the page."""
    if not isinstance(c, dict): raise ValueError("Settings missing.")
    tiers = c.get("tiers")
    if not isinstance(tiers, list) or not 1 <= len(tiers) <= 8: raise ValueError("Add between 1 and 8 tiers.")
    clean = []
    for t in tiers:
        try: spend = round(float(t["spend"]), 2); pct = int(t["percent"])
        except Exception: raise ValueError("Each tier needs a spend amount and a percent.")
        if not (0 < spend <= 100000) or not (1 <= pct <= 50) or float(t["percent"]) != pct: raise ValueError("Spend must be over $0 and percent a whole number from 1 to 50.")
        clean.append({"spend": spend, "percent": pct})
    clean.sort(key=lambda t: t["spend"])
    for a, b in zip(clean, clean[1:]):
        if b["spend"] <= a["spend"] or b["percent"] <= a["percent"]: raise ValueError("Each higher tier needs a higher spend and a higher percent.")
    days = c.get("lookbackDays")
    if not isinstance(days, int) or isinstance(days, bool) or not 7 <= days <= 730: raise ValueError("Look-back must be 7 to 730 days.")
    ar = c.get("autoRun") or {}
    if not isinstance(ar.get("enabled"), bool) or not isinstance(ar.get("hour"), int) or isinstance(ar.get("hour"), bool) or not 0 <= ar["hour"] <= 23: raise ValueError("Automatic run needs on/off and an hour 0–23.")
    if c.get("mode") not in MODES: raise ValueError("Unknown mode.")
    ids = c.get("testCustomerIds")
    if not isinstance(ids, list) or len(ids) > 25 or not all(isinstance(x, str) and UUID.fullmatch(x) for x in ids): raise ValueError("Test customers: up to 25 Lightspeed customers.")
    if c["mode"] == "test" and not ids: raise ValueError("Pick at least one test customer for test mode.")
    ex = c.get("exclusions") or {}
    out_ex = {}
    for k in FILTER_KINDS:
        items = ex.get(k, [])
        if not isinstance(items, list) or len(items) > 100: raise ValueError("Too many exclusions.")
        seen = []
        for x in items:
            if not (isinstance(x, dict) and isinstance(x.get("id"), str) and LSID.fullmatch(x["id"]) and isinstance(x.get("name"), str) and 0 < len(x["name"]) <= 120): raise ValueError("Bad exclusion.")
            if x["id"] not in [y["id"] for y in seen]: seen.append({"id": x["id"], "name": x["name"]})
        out_ex[k] = seen
    ch = c.get("channels")
    if ch not in (["Register"], ["Register", "Ecommerce"]): raise ValueError("Channels must be Register, or Register and online.")
    return {"tiers": clean, "lookbackDays": days, "autoRun": {"enabled": ar["enabled"], "hour": ar["hour"]}, "mode": c["mode"],
            "testCustomerIds": list(dict.fromkeys(ids)), "exclusions": out_ex, "channels": ch}

def load_config(cur=None):
    def go(cur):
        cur.execute("select config from rewards_config where id=1")
        row = cur.fetchone()
        if row: return check_config(row[0])
        c = default_config()
        cur.execute("insert into rewards_config(id,config,updated_by) values(1,%s,'seed') on conflict(id) do nothing", (Jsonb(c),))
        return c
    if cur is not None: return go(cur)
    with db() as conn, conn.cursor() as cur2:
        c = go(cur2); conn.commit(); return c

def tier_for_cfg(total, tiers):
    best = 0
    for t in tiers:
        if total >= Decimal(str(t["spend"])): best = t["percent"]
    return best

def next_tier_cfg(total, tiers):
    for t in tiers:
        th = Decimal(str(t["spend"]))
        if total < th: return th, money(th - total), t["percent"]
    return None, Decimal("0"), None

def promotion_body(percent, group_id, cfg, start):
    ex = [{"field": FILTER_KINDS[k][1], "value": x["id"]} for k in FILTER_KINDS for x in cfg["exclusions"][k]]
    return {"name": f"Hobby Corner Rewards {percent}%", "description": "Managed by Hobby Corner Rewards. Change it on the Rewards page, not here.",
            "start_time": start, "end_time": None, "use_promo_code": False, "status": "active",
            "channels": cfg["channels"], "customer_group_ids": [group_id], "outlet_ids": [],
            "condition": {"type": "product_set", "quantity": 1, "include": [], "exclude": ex},
            "action": {"type": "basic_percent_discount", "value": round(percent / 100, 4), "include": [], "exclude": ex},
            "loyalty_multiplier": 1}

def group_name(percent): return f"Rewards {percent}%"

async def sync_groups_and_promotions(ls, cfg, percents, write, summary):
    """Customer group + promotion per percent in use. Returns {percent: group_id}."""
    groups = await ls.collection("customer_groups")
    by_name = {(g.get("name") or "").strip().lower(): g for g in groups}
    with db() as conn, conn.cursor() as cur:
        cur.execute("select kind,percent,lightspeed_id,signature from rewards_links")
        links = {(r[0], r[1]): (r[2], r[3]) for r in cur.fetchall()}
    gid = {}
    for p in sorted(percents):
        g = by_name.get(group_name(p).lower())
        if g: gid[p] = g.get("id")
        elif write:
            made = await ls.create_group(group_name(p)); gid[p] = made.get("id"); summary["groupsCreated"] += 1
        else:
            summary["groupsToCreate"] += 1
        if write and gid.get(p):
            start = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
            old = links.get(("promotion", p))
            body = promotion_body(p, gid[p], cfg, start)
            sig = json.dumps({k: v for k, v in body.items() if k != "start_time"}, sort_keys=True)
            if not old or old[1] != sig:
                if old: body["start_time"] = links.get(("promotion_start", p), (start, None))[0] or start
                pid = await ls.save_promotion(old[0] if old else None, body)
                summary["promotionsSaved"] += 1
                with db() as conn, conn.cursor() as cur:
                    cur.execute("""insert into rewards_links(kind,percent,lightspeed_id,signature,updated_at) values('promotion',%s,%s,%s,now())
                        on conflict(kind,percent) do update set lightspeed_id=excluded.lightspeed_id,signature=excluded.signature,updated_at=now()""", (p, pid, sig))
                    cur.execute("""insert into rewards_links(kind,percent,lightspeed_id,signature,updated_at) values('promotion_start',%s,%s,null,now())
                        on conflict(kind,percent) do nothing""", (p, body["start_time"]))
                    cur.execute("""insert into rewards_links(kind,percent,lightspeed_id,signature,updated_at) values('group',%s,%s,null,now())
                        on conflict(kind,percent) do update set lightspeed_id=excluded.lightspeed_id,updated_at=now()""", (p, gid[p]))
                    conn.commit()
    # Promotions for percents no longer used are switched off (archived), never deleted.
    if write:
        for (kind, p), (pid, sig) in links.items():
            if kind == "promotion" and p not in percents and pid:
                body = json.loads(sig) if sig else None
                if body:
                    body["status"] = "archived"; body["start_time"] = links.get(("promotion_start", p), (None,))[0] or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
                    await ls.save_promotion(pid, body); summary["promotionsArchived"] += 1
                with db() as conn, conn.cursor() as cur:
                    cur.execute("delete from rewards_links where kind='promotion' and percent=%s", (p,)); conn.commit()
    default = next((g.get("id") for g in groups if (g.get("name") or "").strip().lower() == "all customers"), None)
    rewards_ids = {g.get("id") for g in groups if re.fullmatch(r"rewards \d{1,2}%", (g.get("name") or "").strip().lower())} | {v for v in gid.values() if v}
    return gid, default, rewards_ids

async def calculate_and_sync(trigger="manual", by=None):
    if RUN_LOCK.locked(): raise RuntimeError("A Rewards run is already going.")
    async with RUN_LOCK:
        return await _calculate_and_sync(trigger, by)

async def _calculate_and_sync(trigger, by):
    started = datetime.now(timezone.utc)
    cfg = load_config()
    mode = cfg["mode"]; tiers = cfg["tiers"]; test_ids = set(cfg["testCustomerIds"])
    allowed = (lambda cid: True) if mode == "live" else (lambda cid: cid in test_ids) if mode == "test" else (lambda cid: False)
    write = mode != "dry_run"
    summary = {"mode": mode, "customers": 0, "byPercent": {}, "groupMoves": 0, "groupMovesPlanned": 0, "keptInOwnGroup": 0,
               "fieldsWritten": 0, "groupsCreated": 0, "groupsToCreate": 0, "promotionsSaved": 0, "promotionsArchived": 0}
    with db() as conn, conn.cursor() as cur:
        cur.execute("insert into rewards_runs(started_at,status,trigger,mode,started_by) values(%s,'running',%s,%s,%s) returning id", (started, trigger, mode, by))
        run_id = cur.fetchone()[0]; conn.commit()
    try:
        ls = Lightspeed()
        if write: await ls.ensure_fields()
        cutoff = started - timedelta(days=cfg["lookbackDays"])
        customers = {}
        async for c in ls.search("customers"):
            cid = c.get("id") or (c.get("customer") or {}).get("id")
            if cid: customers[cid] = c
        with db() as conn, conn.cursor() as cur: combined = combined_profiles(cur)
        # Only while the kept customer exists; otherwise the old profile stands on its own.
        combined = {old: kept for old, kept in combined.items() if kept in customers}
        old_profiles = {old: customers.pop(old) for old in combined if old in customers}
        current = {cid: Decimal("0") for cid in customers}
        async for sale in ls.search("sales", date_from=cutoff.date().isoformat(), date_to=started.date().isoformat(),
                                    state="closed", order_by="date", order_direction="asc"):
            cid = sale.get("customer_id") or (sale.get("customer") or {}).get("id")
            cid = combined.get(cid, cid)
            if cid in current: current[cid] += sale_pretax(sale)
        with db() as conn, conn.cursor() as cur:
            cur.execute("""select customer_id,coalesce(sum(pretax_amount),0) from rewards_legacy_transactions
                           where sale_date >= %s and sale_date <= %s group by customer_id""", (cutoff, started))
            legacy = {r[0]: Decimal(r[1]) for r in cur.fetchall()}
            cur.execute("select customer_id,excluded,override_tier,legacy_discount,special_discount from rewards_customer_settings")
            settings = {r[0]: {"excluded": r[1], "override_tier": r[2], "legacy_discount": r[3], "special_discount": r[4]} for r in cur.fetchall()}
        results = {}
        for cid, c in customers.items():
            ls_sales = money(current.get(cid, 0)); old_sales = money(legacy.get(cid, 0)); rolling = money(ls_sales + old_sales)
            calc = tier_for_cfg(rolling, tiers); s = settings.get(cid, {})
            if s.get("special_discount") is not None: effective, status = int(s["special_discount"]), "Special Discount"
            elif s.get("excluded"): effective, status = 0, "Excluded"
            elif s.get("override_tier") is not None: effective, status = int(s["override_tier"]), "Manual Override"
            elif old_sales == 0 and s.get("legacy_discount") is not None and rolling == 0:
                effective, status = int(s["legacy_discount"]), "Legacy Fallback"
            else: effective, status = calc, "Automatic"
            results[cid] = (ls_sales, old_sales, rolling, calc, effective, status)
            summary["byPercent"][str(effective)] = summary["byPercent"].get(str(effective), 0) + 1
        summary["customers"] = len(customers)
        percents = {t["percent"] for t in tiers} | {r[4] for cid, r in results.items() if r[4] > 0 and (allowed(cid) or not write)}
        gid, default_group, rewards_ids = await sync_groups_and_promotions(ls, cfg, percents, write, summary)
        adds, removes, notes = {}, {}, {}
        for cid, (ls_sales, old_sales, rolling, calc, effective, status) in results.items():
            c = customers[cid]; d = c.get("customer", c)
            cur_group = d.get("customer_group_id")
            want = gid.get(effective) if effective > 0 else None
            note = None
            if cur_group and cur_group not in rewards_ids and cur_group != default_group:
                note = "Kept in its own customer group"; summary["keptInOwnGroup"] += 1
            elif (want or default_group) != (cur_group or default_group) and (want or cur_group in rewards_ids):
                summary["groupMovesPlanned"] += 1
                if allowed(cid):
                    if cur_group in rewards_ids: removes.setdefault(cur_group, []).append(cid)
                    if want: adds.setdefault(want, []).append(cid)
                    summary["groupMoves"] += 1
            notes[cid] = note
        for old, c in old_profiles.items():
            cur_group = c.get("customer", c).get("customer_group_id")
            if cur_group in rewards_ids and allowed(combined[old]): removes.setdefault(cur_group, []).append(old)
        if write:
            for g, ids in removes.items(): await ls.remove_from_group(g, ids)
            for g, ids in adds.items(): await ls.add_to_group(g, ids)
        for cid, (ls_sales, old_sales, rolling, calc, effective, status) in results.items():
            threshold, remaining, nxt = next_tier_cfg(rolling, tiers)
            if allowed(cid):
                s = settings.get(cid, {})
                await ls.set_fields(cid, {
                    "rewards_discount": f"{effective}%",
                    "rewards_sales_to_next_tier": "Top tier reached" if threshold is None else f"${remaining:.2f} to {nxt}%",
                    "rewards_status": status, "rewards_rolling_sales": f"{rolling:.2f}",
                    "rewards_calculated_tier": calc, "rewards_override_tier": int(s.get("override_tier") or 0),
                    "rewards_excluded": bool(s.get("excluded")), "rewards_last_calculated": started.date().isoformat()})
                summary["fieldsWritten"] += 1
            c = customers[cid]; d = c.get("customer", c)
            with db() as conn, conn.cursor() as cur:
                cur.execute("""insert into rewards_snapshot(customer_id,customer_name,rolling_sales,legacy_sales,
                    lightspeed_sales,calculated_tier,effective_tier,sales_to_next_tier,next_tier_threshold,status,calculated_at,email,phone,group_note)
                    values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    on conflict(customer_id) do update set customer_name=excluded.customer_name,
                    rolling_sales=excluded.rolling_sales,legacy_sales=excluded.legacy_sales,
                    lightspeed_sales=excluded.lightspeed_sales,calculated_tier=excluded.calculated_tier,
                    effective_tier=excluded.effective_tier,sales_to_next_tier=excluded.sales_to_next_tier,
                    next_tier_threshold=excluded.next_tier_threshold,status=excluded.status,calculated_at=excluded.calculated_at,
                    email=excluded.email,phone=excluded.phone,group_note=excluded.group_note""",
                    (cid, display_name(c), rolling, old_sales, ls_sales, calc, effective, remaining, threshold, status, started,
                     (d.get("email") or None), (d.get("mobile") or d.get("phone") or None), notes.get(cid)))
                conn.commit()
        with db() as conn, conn.cursor() as cur:
            cur.execute("update rewards_runs set completed_at=now(),status='success',customers_count=%s,summary=%s where id=%s", (len(customers), Jsonb(summary), run_id)); conn.commit()
        return {"status": "success", "runId": run_id, "customers": len(customers), "dry_run": mode == "dry_run", "summary": summary}
    except Exception as e:
        log.exception("Rewards sync failed")
        with db() as conn, conn.cursor() as cur:
            cur.execute("update rewards_runs set completed_at=now(),status='failed',error=%s,summary=%s where id=%s", (str(e)[:2000], Jsonb(summary), run_id)); conn.commit()
        raise

async def scheduler():
    """Automatic run once a day at the hour set on the Rewards page (store time)."""
    while True:
        await asyncio.sleep(60)
        try:
            cfg = load_config()
            if not cfg["autoRun"]["enabled"] or RUN_LOCK.locked(): continue
            now = datetime.now(ZoneInfo(STORE_TZ))
            if now.hour != cfg["autoRun"]["hour"]: continue
            with db() as conn, conn.cursor() as cur:
                cur.execute("select max(started_at) from rewards_runs where trigger='auto'")
                last = cur.fetchone()[0]
            if last and last.astimezone(ZoneInfo(STORE_TZ)).date() == now.date(): continue
            await calculate_and_sync("auto", None)
        except Exception:
            log.exception("Automatic Rewards run failed")

@asynccontextmanager
async def lifespan(app):
    init_db()
    task=asyncio.create_task(scheduler())
    yield
    task.cancel()

app=FastAPI(title="Hobby Corner Rewards API",version="0.1.0",lifespan=lifespan)

class OverrideBody(BaseModel):
    excluded: bool=False
    override_tier: int|None=None
    notes: str|None=None

class CustomerMapBody(BaseModel):
    rms_customer_id: str
    lightspeed_customer_id: str
    legacy_discount: int|None=None

class LegacyTransaction(BaseModel):
    customer_id: str
    sale_date: datetime
    pretax_amount: Decimal
    source_ref: str|None=None

def admin(key):
    if not ADMIN_KEY or key != ADMIN_KEY: raise HTTPException(401,"Unauthorized")

@app.get("/health")
def health():
    return {"ok":True,"dry_run":DRY_RUN,"lightspeed_configured":bool(DOMAIN_PREFIX and TOKEN),"database_configured":bool(DATABASE_URL)}

@app.get("/rewards/{customer_id}")
def rewards(customer_id:str):
    with db() as conn, conn.cursor() as cur:
        cur.execute("""select customer_id,customer_name,rolling_sales,legacy_sales,lightspeed_sales,
            calculated_tier,effective_tier,sales_to_next_tier,next_tier_threshold,status,calculated_at
            from rewards_snapshot where customer_id=%s""",(customer_id,))
        row=cur.fetchone()
    if not row: raise HTTPException(404,"Customer rewards snapshot not found")
    keys=["customer_id","customer_name","rolling_sales","legacy_sales","lightspeed_sales","calculated_tier","effective_tier","sales_to_next_tier","next_tier_threshold","status","calculated_at"]
    return dict(zip(keys,row))

@app.post("/admin/rewards/run")
async def run_now(x_admin_key:str|None=Header(default=None)):
    admin(x_admin_key); return await calculate_and_sync()

# ---------------------------------------------------------------------------
# Website Rewards page (through lightspeed-api over the private network; the
# admin key never reaches a browser). Actor names come from the PIN session.
class HcConfigBody(BaseModel):
    config: dict
    updatedBy: str | None = None

class HcExceptionBody(BaseModel):
    excluded: bool = False
    overrideTier: int | None = None
    specialDiscount: int | None = None
    notes: str | None = None
    updatedBy: str | None = None

class HcRunBody(BaseModel):
    by: str | None = None

FILTER_CACHE = {"at": None, "data": None}

def combined_profiles(cur):
    """Old profile -> kept customer, for profiles combined in Customer Manager (its table, same database).
    The old profile keeps its finished sales in Lightspeed; they count for the kept customer."""
    cur.execute("select to_regclass('hc_customer_combines')")
    if cur.fetchone()[0] is None: return {}
    cur.execute("""select result->>'archivedId', result->>'keptId' from hc_customer_combines
                   where state='DONE' and result->>'archivedId' is not null order by finished_at""")
    direct = {r[0]: r[1] for r in cur.fetchall()}
    out = {}
    for old in direct:
        kept, seen = direct[old], {old}
        while kept in direct and kept not in seen: seen.add(kept); kept = direct[kept]
        if kept not in seen: out[old] = kept
    return out

def snapshot_row(r, s=None):
    keys = ["customerId","name","rollingSales","legacySales","lightspeedSales","calculatedTier","effectiveTier","salesToNextTier","nextTierThreshold","status","calculatedAt","email","phone","groupNote"]
    out = dict(zip(keys, r))
    for k in ("rollingSales","legacySales","lightspeedSales","salesToNextTier","nextTierThreshold"):
        out[k] = None if out[k] is None else float(out[k])
    out["calculatedAt"] = out["calculatedAt"].isoformat() if out["calculatedAt"] else None
    if s is not None:
        out["exception"] = {"excluded": bool(s[0]), "overrideTier": s[1], "specialDiscount": s[2], "notes": s[3], "updatedBy": s[4],
                            "updatedAt": s[5].isoformat() if s[5] else None}
    return out

SNAP = "customer_id,customer_name,rolling_sales,legacy_sales,lightspeed_sales,calculated_tier,effective_tier,sales_to_next_tier,next_tier_threshold,status,calculated_at,email,phone,group_note"

@app.get("/admin/hc/config")
def hc_config(x_admin_key:str|None=Header(default=None)):
    admin(x_admin_key)
    with db() as conn, conn.cursor() as cur:
        cfg = load_config(cur); conn.commit()
        cur.execute("select updated_at,updated_by from rewards_config where id=1"); u = cur.fetchone()
        cur.execute("select kind,percent,lightspeed_id from rewards_links where kind in ('group','promotion') order by percent,kind")
        links = [{"kind": r[0], "percent": r[1], "id": r[2]} for r in cur.fetchall()]
    return {"config": cfg, "updatedAt": u[0].isoformat() if u and u[0] else None, "updatedBy": u[1] if u else None,
            "links": links, "lightspeedConfigured": bool(DOMAIN_PREFIX and TOKEN), "running": RUN_LOCK.locked(), "storeTimezone": STORE_TZ}

@app.put("/admin/hc/config")
def hc_config_save(body:HcConfigBody,x_admin_key:str|None=Header(default=None)):
    admin(x_admin_key)
    try: cfg = check_config(body.config)
    except ValueError as e: raise HTTPException(400, str(e))
    with db() as conn, conn.cursor() as cur:
        cur.execute("""insert into rewards_config(id,config,updated_at,updated_by) values(1,%s,now(),%s)
            on conflict(id) do update set config=excluded.config,updated_at=now(),updated_by=excluded.updated_by""", (Jsonb(cfg), (body.updatedBy or "")[:120] or None))
        conn.commit()
    return {"ok": True, "config": cfg}

@app.get("/admin/hc/customers")
def hc_customers(q:str="",x_admin_key:str|None=Header(default=None)):
    admin(x_admin_key)
    q = (q or "").strip()[:80]
    if not q: return {"customers": []}
    digits = re.sub(r"\D", "", q)
    with db() as conn, conn.cursor() as cur:
        if UUID.fullmatch(q):
            cur.execute(f"select {SNAP} from rewards_snapshot where customer_id=%s", (q,))
        else:
            like = "%" + q.replace("\\", "").replace("%", "").replace("_", "") + "%"
            cur.execute(f"""select {SNAP} from rewards_snapshot where customer_name ilike %s or email ilike %s
                or (length(%s)>=4 and regexp_replace(coalesce(phone,''),'\\D','','g') like %s)
                order by effective_tier desc, rolling_sales desc limit 25""", (like, like, digits, "%" + digits + "%"))
        rows = cur.fetchall()
    return {"customers": [snapshot_row(r) for r in rows]}

@app.get("/admin/hc/customers/{customer_id}")
def hc_customer(customer_id:str,x_admin_key:str|None=Header(default=None)):
    admin(x_admin_key)
    if not UUID.fullmatch(customer_id): raise HTTPException(400, "Bad customer")
    with db() as conn, conn.cursor() as cur:
        cur.execute(f"select {SNAP} from rewards_snapshot where customer_id=%s", (customer_id,)); r = cur.fetchone()
        cur.execute("select excluded,override_tier,special_discount,notes,updated_by,updated_at from rewards_customer_settings where customer_id=%s", (customer_id,)); s = cur.fetchone()
        cfg = load_config(cur); conn.commit()
    if not r: return {"found": False, "exception": snapshot_row((customer_id,)+(None,)*13, s or (False,None,None,None,None,None))["exception"], "tiers": cfg["tiers"]}
    return {"found": True, "customer": snapshot_row(r, s or (False,None,None,None,None,None)), "tiers": cfg["tiers"]}

PURCHASES_SHOWN = 80

@app.get("/admin/hc/customers/{customer_id}/purchases")
async def hc_purchases(customer_id:str,x_admin_key:str|None=Header(default=None)):
    """Purchases that count toward the tier right now, soonest to expire first. Same rules as the
    nightly run: closed Lightspeed sales and RMS history inside the look-back, old profiles included."""
    admin(x_admin_key)
    if not UUID.fullmatch(customer_id): raise HTTPException(400, "Bad customer")
    now = datetime.now(timezone.utc); tz = ZoneInfo(STORE_TZ)
    with db() as conn, conn.cursor() as cur:
        cfg = load_config(cur); conn.commit()
        cutoff = now - timedelta(days=cfg["lookbackDays"])
        cur.execute("""select sale_date,pretax_amount,source_ref from rewards_legacy_transactions
                       where customer_id=%s and sale_date >= %s and sale_date <= %s""", (customer_id, cutoff, now))
        rows = [(r[0], Decimal(r[1]), (r[2] or "").split(":")[-1] or None, "rms", False) for r in cur.fetchall()]
        old = [o for o, kept in combined_profiles(cur).items() if kept == customer_id]
    connected, complete = bool(DOMAIN_PREFIX and TOKEN), True
    if connected:
        ls = Lightspeed()
        async def sales(cid):
            return [x async for x in ls.search("sales", customer_id=cid, date_from=cutoff.date().isoformat(), state="closed", order_by="date", order_direction="asc")
                    if (x.get("customer_id") or (x.get("customer") or {}).get("id")) == cid]
        found = await asyncio.gather(sales(customer_id), *(sales(o) for o in old), return_exceptions=True)
        if isinstance(found[0], BaseException): raise HTTPException(502, "Lightspeed sales unavailable")
        for i, part in enumerate(found):
            if isinstance(part, BaseException): complete = False; continue
            for x in part:
                try: at = datetime.fromisoformat(str(x.get("sale_date") or x.get("created_at")).replace("Z", "+00:00"))
                except ValueError: complete = False; continue
                if at.tzinfo is None: at = at.replace(tzinfo=timezone.utc)
                rows.append((at, sale_pretax(x), str(x.get("invoice_number") or "")[:40] or None, "lightspeed", i > 0))
    rows = sorted((r for r in rows if money(r[1]) != 0), key=lambda r: r[0])
    def view(r):
        day = r[0].astimezone(tz).date()
        return {"date": day.isoformat(), "expires": (day + timedelta(days=cfg["lookbackDays"])).isoformat(),
                "amount": float(money(r[1])), "invoice": r[2], "source": r[3], "oldProfile": r[4]}
    return {"purchases": [view(r) for r in rows[:PURCHASES_SHOWN]], "count": len(rows), "total": float(money(sum((r[1] for r in rows), Decimal("0")))),
            "lookbackDays": cfg["lookbackDays"], "connected": connected, "complete": complete}

@app.put("/admin/hc/customers/{customer_id}/exception")
def hc_exception(customer_id:str,body:HcExceptionBody,x_admin_key:str|None=Header(default=None)):
    admin(x_admin_key)
    if not UUID.fullmatch(customer_id): raise HTTPException(400, "Bad customer")
    for v in (body.overrideTier, body.specialDiscount):
        if v is not None and not 0 <= v <= 50: raise HTTPException(400, "Percent must be 0 to 50.")
    if body.overrideTier is not None and body.specialDiscount is not None: raise HTTPException(400, "Use an override tier or a special discount, not both.")
    notes = (body.notes or "").strip()[:500] or None
    with db() as conn, conn.cursor() as cur:
        cur.execute("""insert into rewards_customer_settings(customer_id,excluded,override_tier,special_discount,notes,updated_at,updated_by)
            values(%s,%s,%s,%s,%s,now(),%s) on conflict(customer_id) do update set excluded=excluded.excluded,
            override_tier=excluded.override_tier,special_discount=excluded.special_discount,notes=excluded.notes,
            updated_at=now(),updated_by=excluded.updated_by""",
            (customer_id, body.excluded, body.overrideTier, body.specialDiscount, notes, (body.updatedBy or "")[:120] or None))
        conn.commit()
    return {"ok": True}

@app.post("/admin/hc/run")
async def hc_run(body:HcRunBody,x_admin_key:str|None=Header(default=None)):
    admin(x_admin_key)
    if RUN_LOCK.locked(): return {"started": False, "message": "A Rewards run is already going."}
    if not (DOMAIN_PREFIX and TOKEN): return {"started": False, "message": "Rewards isn't connected to Lightspeed yet."}
    async def go():
        try: await calculate_and_sync("manual", (body.by or "")[:120] or None)
        except Exception: pass
    asyncio.create_task(go())
    await asyncio.sleep(0.2)
    return {"started": True}

@app.get("/admin/hc/runs")
def hc_runs(x_admin_key:str|None=Header(default=None)):
    admin(x_admin_key)
    with db() as conn, conn.cursor() as cur:
        cur.execute("""select id,started_at,completed_at,status,customers_count,error,trigger,mode,started_by,summary
            from rewards_runs order by id desc limit 15""")
        rows = cur.fetchall()
    return {"running": RUN_LOCK.locked(), "runs": [{"id": r[0], "startedAt": r[1].isoformat() if r[1] else None,
        "completedAt": r[2].isoformat() if r[2] else None, "status": r[3], "customers": r[4], "error": (r[5] or None) and r[5][:300],
        "trigger": r[6] or "auto", "mode": r[7], "by": r[8], "summary": r[9]} for r in rows]}

@app.get("/admin/hc/filters")
async def hc_filters(x_admin_key:str|None=Header(default=None)):
    admin(x_admin_key)
    now = datetime.now(timezone.utc)
    if FILTER_CACHE["data"] and FILTER_CACHE["at"] and (now - FILTER_CACHE["at"]).total_seconds() < 600: return FILTER_CACHE["data"]
    if not (DOMAIN_PREFIX and TOKEN): return {"connected": False}
    ls = Lightspeed(); out = {"connected": True}
    for kind, (coll, _f) in FILTER_KINDS.items():
        items = await ls.collection(coll, 3000)
        out[kind] = sorted(({"id": x.get("id"), "name": (x.get("name") or "")[:120]} for x in items if x.get("id") and x.get("name")), key=lambda x: x["name"].lower())
    FILTER_CACHE.update(at=now, data=out)
    return out

@app.put("/admin/rewards/{customer_id}/override")
def override(customer_id:str,body:OverrideBody,x_admin_key:str|None=Header(default=None)):
    admin(x_admin_key)
    if body.override_tier not in {None,0,5,7,9,12}: raise HTTPException(400,"Invalid tier")
    with db() as conn, conn.cursor() as cur:
        cur.execute("""insert into rewards_customer_settings(customer_id,excluded,override_tier,notes,updated_at)
            values(%s,%s,%s,%s,now()) on conflict(customer_id) do update set excluded=excluded.excluded,
            override_tier=excluded.override_tier,notes=excluded.notes,updated_at=now()""",
            (customer_id,body.excluded,body.override_tier,body.notes)); conn.commit()
    return {"ok":True}

@app.post("/admin/rewards/legacy-transaction")
def legacy(tx:LegacyTransaction,x_admin_key:str|None=Header(default=None)):
    admin(x_admin_key)
    with db() as conn, conn.cursor() as cur:
        cur.execute("""insert into rewards_legacy_transactions(customer_id,sale_date,pretax_amount,source_ref)
            values(%s,%s,%s,%s) on conflict(source_ref) do nothing""",
            (tx.customer_id,tx.sale_date,tx.pretax_amount,tx.source_ref)); conn.commit()
    return {"ok":True}


class LegacyRmsTransaction(BaseModel):
    rms_customer_id: str
    transaction_number: str
    sale_date: datetime
    pretax_amount: Decimal

@app.put("/admin/migration/customer-map")
async def customer_map(body:CustomerMapBody,x_admin_key:str|None=Header(default=None)):
    admin(x_admin_key)
    if body.legacy_discount is not None and not (0 <= body.legacy_discount <= 100):
        raise HTTPException(400,"Unexpected legacy discount")
    with db() as conn, conn.cursor() as cur:
        cur.execute("""insert into customer_identity_map(rms_customer_id,lightspeed_customer_id,legacy_discount,updated_at)
            values(%s,%s,%s,now()) on conflict(rms_customer_id) do update set
            lightspeed_customer_id=excluded.lightspeed_customer_id,
            legacy_discount=excluded.legacy_discount,updated_at=now()""",
            (body.rms_customer_id,body.lightspeed_customer_id,body.legacy_discount))
        cur.execute("select payload,legacy_discount from rms_customer_staging where rms_customer_id=%s",(body.rms_customer_id,))
        staged=cur.fetchone()
        employee=False
        special_discount=None
        legacy_discount=body.legacy_discount
        if staged:
            payload=staged[0] or {}
            legacy_discount=staged[1] if staged[1] is not None else legacy_discount
            raw_employee=payload.get("Employee")
            employee = raw_employee in (True,1,"1","true","True","TRUE")
            if legacy_discount is not None:
                standard_tiers={0,5,7,9,12}
                if employee and int(legacy_discount) > 0:
                    special_discount=int(legacy_discount)
                elif (not employee) and int(legacy_discount) not in standard_tiers:
                    special_discount=int(legacy_discount)
        cur.execute("""insert into rewards_customer_settings(customer_id,excluded,legacy_discount,special_discount,notes,updated_at)
            values(%s,%s,%s,%s,%s,now()) on conflict(customer_id) do update set
            excluded=excluded.excluded,legacy_discount=excluded.legacy_discount,
            special_discount=excluded.special_discount,notes=coalesce(rewards_customer_settings.notes,excluded.notes),
            updated_at=now()""",
            (body.lightspeed_customer_id,employee,legacy_discount,special_discount,
             "Imported from RMS employee/special discount account" if employee or special_discount is not None else None))
        conn.commit()
    if DOMAIN_PREFIX and TOKEN:
        ls=Lightspeed()
        await ls.ensure_fields()
        await ls.set_fields(body.lightspeed_customer_id,{"rms_customer_id":body.rms_customer_id})
    return {"ok":True,"rms_customer_id":body.rms_customer_id,"lightspeed_customer_id":body.lightspeed_customer_id}

@app.get("/admin/migration/customer-map/{rms_customer_id}")
def get_customer_map(rms_customer_id:str,x_admin_key:str|None=Header(default=None)):
    admin(x_admin_key)
    with db() as conn, conn.cursor() as cur:
        cur.execute("select rms_customer_id,lightspeed_customer_id,legacy_discount from customer_identity_map where rms_customer_id=%s",(rms_customer_id,))
        row=cur.fetchone()
    if not row: raise HTTPException(404,"RMS customer mapping not found")
    return {"rms_customer_id":row[0],"lightspeed_customer_id":row[1],"legacy_discount":row[2]}

@app.post("/admin/migration/legacy-rms-transaction")
def legacy_rms(tx:LegacyRmsTransaction,x_admin_key:str|None=Header(default=None)):
    admin(x_admin_key)
    with db() as conn, conn.cursor() as cur:
        cur.execute("select lightspeed_customer_id from customer_identity_map where rms_customer_id=%s",(tx.rms_customer_id,))
        row=cur.fetchone()
        if not row: raise HTTPException(404,"No Lightspeed customer mapping for RMS customer")
        source_ref=f"RMS:{tx.rms_customer_id}:{tx.transaction_number}"
        cur.execute("""insert into rewards_legacy_transactions(customer_id,sale_date,pretax_amount,source_ref)
            values(%s,%s,%s,%s) on conflict(source_ref) do nothing""",
            (row[0],tx.sale_date,tx.pretax_amount,source_ref))
        conn.commit()
    return {"ok":True,"customer_id":row[0],"source_ref":source_ref}


class RmsSnapshotBody(BaseModel):
    customers: list[dict] = []
    transactions: list[dict] = []

class DiscordCustomerSyncBody(BaseModel):
    customers: list[dict] = []

class RmsJobCreate(BaseModel):
    job_type: str
    table_name: str|None=None
    preview_rows: int|None=25
    query_name: str|None=None
    data_source: str|None="store"
    item_lookup_code: str|None=None
    customer_id: str|None=None
    supplier_id: str|None=None
    start_date: str|None=None
    end_date: str|None=None
    limit: int|None=250

class RmsJobComplete(BaseModel):
    status: str
    worker_name: str|None=None
    result_text: str|None=None
    error_text: str|None=None

@app.post("/admin/migration/rms-snapshot")
def rms_snapshot(body:RmsSnapshotBody,x_admin_key:str|None=Header(default=None)):
    admin(x_admin_key)
    customer_count=0
    transaction_count=0
    resolved_count=0
    with db() as conn, conn.cursor() as cur:
        for item in body.customers:
            rms_id=str(item.get("RMSCustomerID") or item.get("rms_customer_id") or "").strip()
            if not rms_id:
                continue
            legacy=item.get("LegacyDiscount")
            try:
                legacy=None if legacy in (None,"") else int(Decimal(str(legacy)))
            except Exception:
                legacy=None
            cur.execute("""insert into rms_customer_staging(rms_customer_id,payload,legacy_discount,synced_at)
                values(%s,%s,%s,now()) on conflict(rms_customer_id) do update set
                payload=excluded.payload,legacy_discount=excluded.legacy_discount,synced_at=now()""",
                (rms_id,Jsonb(item),legacy))
            customer_count += 1
        for item in body.transactions:
            rms_id=str(item.get("RMSCustomerID") or item.get("rms_customer_id") or "").strip()
            txno_raw=item.get("TransactionNumber") if item.get("TransactionNumber") is not None else item.get("transaction_number")
            txno="" if txno_raw is None else str(txno_raw).strip()
            sale_date=item.get("SaleDate") if item.get("SaleDate") is not None else item.get("sale_date")
            pretax=item.get("PretaxAmount") if item.get("PretaxAmount") is not None else item.get("pretax_amount")
            store_id=item.get("StoreID") if item.get("StoreID") is not None else item.get("store_id")
            batch_no=item.get("BatchNumber") if item.get("BatchNumber") is not None else item.get("batch_number")
            if not rms_id or not txno or sale_date in (None,"") or pretax in (None,""):
                continue
            store_part="" if store_id is None else str(store_id).strip()
            batch_part="" if batch_no is None else str(batch_no).strip()
            source_ref=f"RMS:{rms_id}:{store_part}:{batch_part}:{txno}"
            cur.execute("""insert into rms_transaction_staging(source_ref,rms_customer_id,sale_date,pretax_amount,payload,synced_at)
                values(%s,%s,%s,%s,%s,now()) on conflict(source_ref) do update set
                rms_customer_id=excluded.rms_customer_id,sale_date=excluded.sale_date,
                pretax_amount=excluded.pretax_amount,payload=excluded.payload,synced_at=now()""",
                (source_ref,rms_id,sale_date,pretax,Jsonb(item)))
            transaction_count += 1
        cur.execute("""insert into rewards_legacy_transactions(customer_id,sale_date,pretax_amount,source_ref)
            select m.lightspeed_customer_id,t.sale_date,t.pretax_amount,t.source_ref
            from rms_transaction_staging t
            join customer_identity_map m on m.rms_customer_id=t.rms_customer_id
            on conflict(source_ref) do nothing""")
        resolved_count=cur.rowcount
        conn.commit()
    return {"ok":True,"customers_staged":customer_count,"transactions_staged":transaction_count,
            "transactions_resolved":resolved_count}

@app.get("/admin/migration/staging-status")
def staging_status(x_admin_key:str|None=Header(default=None)):
    admin(x_admin_key)
    with db() as conn, conn.cursor() as cur:
        cur.execute("select count(*) from rms_customer_staging")
        customers=cur.fetchone()[0]
        cur.execute("select count(*) from rms_transaction_staging")
        transactions=cur.fetchone()[0]
        cur.execute("""select count(*) from rms_transaction_staging t
            join customer_identity_map m on m.rms_customer_id=t.rms_customer_id""")
        mapped_transactions=cur.fetchone()[0]
        cur.execute("select count(*) from customer_identity_map")
        maps=cur.fetchone()[0]
    return {"customers_staged":customers,"transactions_staged":transactions,
            "mapped_transactions":mapped_transactions,"customer_maps":maps}


@app.get("/admin/rms", response_class=HTMLResponse)
def rms_admin_page():
    return HTMLResponse("""<!doctype html>
<html><head><meta charset="utf-8"><title>Hobby Corner RMS Bridge</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
body{font-family:system-ui,sans-serif;max-width:900px;margin:40px auto;padding:0 18px;background:#f6f7f9;color:#171717}
.card{background:white;border:1px solid #ddd;border-radius:12px;padding:18px;margin:14px 0}
button{padding:10px 14px;margin:4px;border:0;border-radius:8px;background:#1f5eff;color:white;font-weight:600;cursor:pointer}
button.secondary{background:#555} input{padding:10px;width:min(520px,90%);border:1px solid #bbb;border-radius:8px}
table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:8px;border-bottom:1px solid #eee;font-size:14px}
pre{white-space:pre-wrap;background:#111;color:#eee;padding:12px;border-radius:8px;max-height:320px;overflow:auto}
.small{color:#666;font-size:13px}.ok{color:#087a35}.bad{color:#b00020}
</style></head>
<body>
<h1>Hobby Corner RMS Bridge</h1>
<div class="card">
<p>Enter the Rewards admin key. It is kept only in this browser tab.</p>
<input id="key" type="password" placeholder="Rewards admin key">
<button class="secondary" onclick="saveKey()">Use key</button>
<span id="auth"></span>
</div>
<div class="card">
<h2>Run on RMS server</h2>
<button onclick="queueJob('snapshot')">Refresh RMS Data</button>
<button class="secondary" onclick="queueJob('test')">Connection Test</button>
<button class="secondary" onclick="queueJob('schema')">Customer Schema Check</button>
<button class="secondary" onclick="queueJob('product-schema')">Product / Inventory Schema Scan</button>
<button class="secondary" onclick="queueJob('database-tables')">List All Tables / Views</button>
<button class="secondary" onclick="queueJob('database-schema')">Full Database Schema</button>
<button class="secondary" onclick="queueJob('database-relations')">Relationship Scan</button>
<button class="secondary" onclick="queueJob('operational-discovery')">Operational / History Discovery</button>
<button class="secondary" onclick="queueJob('read-catalog')">Read Query Catalog</button>
<button class="secondary" onclick="queueJob('safety-test')">Read-only Safety Test</button>
<button class="secondary" onclick="queueSourceJob('source-tables','store')">List HCDB Tables</button>
<button class="secondary" onclick="queueSourceJob('source-tables','hq')">List HQ Tables</button>
<p class="small">The RMS server checks for queued work periodically. No inbound connection to SQL Server is opened.</p>
</div>
<div class="card">
<h2>Read-only database explorer</h2>
<p class="small">Enter an exact table/view name. HCDB is the general historical source; HQ is intended mainly for web/item data. Arbitrary SQL is not accepted.</p>
<select id="dataSource"><option value="store">HCDB / store</option><option value="hq">HQ</option></select>
<input id="tableName" placeholder="Exact table or view name">
<input id="previewRows" type="number" min="1" max="100" value="25" style="width:100px">
<input id="tableReadLimit" type="number" min="1" max="2000" value="250" style="width:100px">
<button class="secondary" onclick="queueTableJob('table-count')">Count HCDB Table</button>
<button class="secondary" onclick="queueTableJob('table-preview')">Preview HCDB Table</button>
<button class="secondary" onclick="queueSourceTableJob('source-schema')">Show Schema</button>
<button class="secondary" onclick="queueSourceTableJob('table-read')">Read Rows</button>
</div>
<div class="card">
<h2>Named historical read</h2>
<p class="small">Runs a predefined SELECT-only preset. No arbitrary SQL is accepted. Limit is capped at 2,000 rows.</p>
<input id="queryName" placeholder="receipts, sales-by-item, supplier-items, item-pricing, classifications, customers">
<input id="sku" placeholder="Optional SKU / ItemLookupCode">
<input id="customerId" placeholder="Optional RMS customer ID">
<input id="supplierId" placeholder="Optional RMS supplier ID">
<input id="startDate" placeholder="Optional start date (YYYY-MM-DD)">
<input id="endDate" placeholder="Optional end date (exclusive YYYY-MM-DD)">
<input id="queryLimit" type="number" min="1" max="2000" value="250" style="width:100px">
<button class="secondary" onclick="queueReadQuery()">Run read query</button>
</div>
<div class="card"><h2>Recent jobs</h2><button class="secondary" onclick="loadJobs()">Refresh status</button>
<div id="jobs"></div></div>
<script>
let key=sessionStorage.getItem('rmsAdminKey')||'';
document.getElementById('key').value=key;
function saveKey(){key=document.getElementById('key').value.trim();sessionStorage.setItem('rmsAdminKey',key);document.getElementById('auth').textContent=key?' Key loaded':'';loadJobs();}
async function api(url,opts={}){key=document.getElementById('key').value.trim();opts.headers={...(opts.headers||{}),'x-admin-key':key};let r=await fetch(url,opts);if(!r.ok)throw new Error(await r.text());return r.json();}
async function queueJob(t){try{let j=await api('/admin/rms-jobs',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({job_type:t})});alert('Queued job #'+j.id);loadJobs();}catch(e){alert(e.message)}}
async function queueTableJob(t){try{let table=document.getElementById('tableName').value.trim();let rows=parseInt(document.getElementById('previewRows').value||'25',10);if(!table)throw new Error('Enter an exact table/view name first.');let j=await api('/admin/rms-jobs',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({job_type:t,table_name:table,preview_rows:rows})});alert('Queued job #'+j.id);loadJobs();}catch(e){alert(e.message)}}
async function queueSourceJob(t,source){try{let j=await api('/admin/rms-jobs',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({job_type:t,data_source:source})});alert('Queued job #'+j.id);loadJobs();}catch(e){alert(e.message)}}
async function queueSourceTableJob(t){try{
  let table=document.getElementById('tableName').value.trim();
  let source=document.getElementById('dataSource').value;
  let limit=parseInt(document.getElementById('tableReadLimit').value||'250',10);
  if(!table)throw new Error('Enter an exact table/view name first.');
  let j=await api('/admin/rms-jobs',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({job_type:t,data_source:source,table_name:table,limit:limit})});
  alert('Queued job #'+j.id);loadJobs();
}catch(e){alert(e.message)}}
async function queueReadQuery(){try{
  let body={
    job_type:'read-query',
    query_name:document.getElementById('queryName').value.trim(),
    item_lookup_code:document.getElementById('sku').value.trim()||null,
    customer_id:document.getElementById('customerId').value.trim()||null,
    supplier_id:document.getElementById('supplierId').value.trim()||null,
    start_date:document.getElementById('startDate').value.trim()||null,
    end_date:document.getElementById('endDate').value.trim()||null,
    limit:parseInt(document.getElementById('queryLimit').value||'250',10)
  };
  if(!body.query_name)throw new Error('Enter a named read query first.');
  let j=await api('/admin/rms-jobs',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  alert('Queued job #'+j.id);loadJobs();
}catch(e){alert(e.message)}}
function esc(s){return String(s??'').replace(/[&<>"']/g,m=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]))}
async function loadJobs(){try{let d=await api('/admin/rms-jobs');let h='<table><tr><th>ID</th><th>Action</th><th>Status</th><th>Requested</th><th>Result</th></tr>';for(let j of d.jobs){let detail=j.error_text||j.result_text||'';h+='<tr><td>'+j.id+'</td><td>'+esc(j.job_type)+'</td><td>'+esc(j.status)+'</td><td>'+esc(j.requested_at)+'</td><td><details><summary>view</summary><pre>'+esc(detail)+'</pre></details></td></tr>'}h+='</table>';document.getElementById('jobs').innerHTML=h;}catch(e){document.getElementById('jobs').innerHTML='<p class="bad">'+esc(e.message)+'</p>'}}
if(key)loadJobs();
setInterval(()=>{if(document.getElementById('key').value.trim())loadJobs()},15000);
</script></body></html>""")


@app.post("/admin/rms-jobs")
def create_rms_job(body:RmsJobCreate,x_admin_key:str|None=Header(default=None)):
    admin(x_admin_key)
    job_type=body.job_type.strip().lower()
    supported={"snapshot","test","schema","product-schema","database-schema","database-tables","database-access","database-relations","migration-discovery","operational-discovery","source-tables","source-schema","table-read","read-catalog","read-query","safety-test","product-web-diagnostic","table-preview","table-count","customers-preview","product-export"}
    if job_type not in supported:
        raise HTTPException(400,"Unsupported RMS job type")
    args={}
    if job_type in {"table-preview","table-count"}:
        table_name=(body.table_name or "").strip()
        if not table_name or len(table_name)>128:
            raise HTTPException(400,"A valid table_name is required")
        if not all(ch.isalnum() or ch in "_$#@ " for ch in table_name):
            raise HTTPException(400,"Unsupported characters in table_name")
        args["table_name"]=table_name
    if job_type in {"source-tables","source-schema","table-read"}:
        data_source=(body.data_source or "store").strip().lower()
        if data_source not in {"store","hq"}:
            raise HTTPException(400,"data_source must be store or hq")
        args["data_source"]=data_source
    if job_type in {"source-schema","table-read"}:
        table_name=(body.table_name or "").strip()
        if not table_name or len(table_name)>128:
            raise HTTPException(400,"A valid table_name is required")
        if not all(ch.isalnum() or ch in "_$#@ " for ch in table_name):
            raise HTTPException(400,"Unsupported characters in table_name")
        args["table_name"]=table_name
    if job_type=="table-read":
        limit=int(body.limit or 250)
        if limit<1 or limit>2000:
            raise HTTPException(400,"limit must be between 1 and 2000")
        args["limit"]=limit
    if job_type=="table-preview":
        rows=int(body.preview_rows or 25)
        if rows<1 or rows>100:
            raise HTTPException(400,"preview_rows must be between 1 and 100")
        args["preview_rows"]=rows
    if job_type=="read-query":
        query_name=(body.query_name or "").strip().lower()
        allowed_queries={"receipts","sales-by-item","supplier-items","item-pricing","classifications","customers","item-movements","item-value-history","physical-inventory","account-history","purchase-order-lines","order-history","order-lines"}
        if query_name not in allowed_queries:
            raise HTTPException(400,"Unsupported RMS read query")
        args["query_name"]=query_name
        limit=int(body.limit or 250)
        if limit<1 or limit>2000:
            raise HTTPException(400,"limit must be between 1 and 2000")
        args["limit"]=limit
        optional={
            "item_lookup_code":body.item_lookup_code,
            "customer_id":body.customer_id,
            "supplier_id":body.supplier_id,
            "start_date":body.start_date,
            "end_date":body.end_date,
        }
        for key,value in optional.items():
            if value is None:
                continue
            value=str(value).strip()
            if not value:
                continue
            if len(value)>128:
                raise HTTPException(400,f"{key} is too long")
            args[key]=value
    with db() as conn, conn.cursor() as cur:
        if args:
            cur.execute("""select id from rms_bridge_jobs
                where job_type=%s and status in ('queued','running')
                  and coalesce(args,'{}'::jsonb)=%s
                order by requested_at desc limit 1""",(job_type,Jsonb(args)))
        else:
            cur.execute("""select id from rms_bridge_jobs
                where job_type=%s and status in ('queued','running')
                order by requested_at desc limit 1""",(job_type,))
        existing=cur.fetchone()
        if existing:
            return {"ok":True,"id":existing[0],"status":"already_pending"}
        cur.execute("""insert into rms_bridge_jobs(job_type,status,args)
            values(%s,'queued',%s) returning id""",(job_type,Jsonb(args) if args else None))
        job_id=cur.fetchone()[0]
        conn.commit()
    return {"ok":True,"id":job_id,"status":"queued"}


@app.get("/admin/rms-jobs")
def list_rms_jobs(x_admin_key:str|None=Header(default=None)):
    admin(x_admin_key)
    with db() as conn, conn.cursor() as cur:
        cur.execute("""select id,job_type,status,requested_at,started_at,completed_at,
            worker_name,left(coalesce(result_text,''),20000),left(coalesce(error_text,''),8000)
            from rms_bridge_jobs order by requested_at desc limit 30""")
        rows=cur.fetchall()
    keys=["id","job_type","status","requested_at","started_at","completed_at",
          "worker_name","result_text","error_text"]
    return {"jobs":[dict(zip(keys,r)) for r in rows]}


@app.get("/admin/rms-jobs/{job_id}")
def get_rms_job(job_id:int,x_admin_key:str|None=Header(default=None)):
    admin(x_admin_key)
    with db() as conn, conn.cursor() as cur:
        cur.execute("""select id,job_type,status,requested_at,started_at,completed_at,
            worker_name,result_text,error_text,args from rms_bridge_jobs where id=%s""",(job_id,))
        row=cur.fetchone()
    if not row:
        raise HTTPException(404,"RMS job not found")
    keys=["id","job_type","status","requested_at","started_at","completed_at",
          "worker_name","result_text","error_text","args"]
    return dict(zip(keys,row))


@app.post("/bridge/rms-jobs/claim")
def claim_rms_job(x_admin_key:str|None=Header(default=None),x_worker_name:str|None=Header(default=None)):
    admin(x_admin_key)
    worker=(x_worker_name or "RMS-Server")[:120]
    with db() as conn, conn.cursor() as cur:
        cur.execute("""select id,job_type,args from rms_bridge_jobs
            where status='queued' order by requested_at
            for update skip locked limit 1""")
        row=cur.fetchone()
        if not row:
            conn.commit()
            return {"job":None}
        cur.execute("""update rms_bridge_jobs set status='running',started_at=now(),worker_name=%s
            where id=%s""",(worker,row[0]))
        conn.commit()
    return {"job":{"id":row[0],"job_type":row[1],"args":row[2] or {}}}


@app.post("/bridge/rms-jobs/{job_id}/complete")
def complete_rms_job(job_id:int,body:RmsJobComplete,x_admin_key:str|None=Header(default=None)):
    admin(x_admin_key)
    status=body.status.strip().lower()
    if status not in {"success","failed"}:
        raise HTTPException(400,"Status must be success or failed")
    with db() as conn, conn.cursor() as cur:
        cur.execute("""update rms_bridge_jobs
            set status=%s,completed_at=now(),worker_name=coalesce(%s,worker_name),
                result_text=%s,error_text=%s
            where id=%s and status='running'""",
            (status,body.worker_name,(body.result_text or "")[-1000000:],
             (body.error_text or "")[-100000:],job_id))
        if cur.rowcount != 1:
            raise HTTPException(409,"Job is not running or does not exist")
        conn.commit()
    return {"ok":True,"id":job_id,"status":status}


@app.post("/admin/customer-source/discord-sheet")
def sync_discord_customers(body:DiscordCustomerSyncBody,x_admin_key:str|None=Header(default=None)):
    admin(x_admin_key)
    synced=0
    with db() as conn, conn.cursor() as cur:
        cur.execute("update discord_customer_staging set active=false")
        for item in body.customers:
            row_number=item.get("row_number")
            if row_number in (None,""):
                continue
            source_ref=f"MASTER_CUSTOMER:{row_number}"
            discord_id=str(item.get("discord_user_id") or "").strip() or None
            name=str(item.get("name") or "").strip() or None
            phone=str(item.get("phone") or "").strip() or None
            email=str(item.get("email") or "").strip().lower() or None
            sheet_name=str(item.get("discord_sheet_name") or "").strip() or None
            server_name=str(item.get("discord_server_name") or "").strip() or None
            cur.execute("""insert into discord_customer_staging(
                source_ref,discord_user_id,customer_name,phone,email,
                discord_sheet_name,discord_server_name,payload,active,synced_at)
                values(%s,%s,%s,%s,%s,%s,%s,%s,true,now())
                on conflict(source_ref) do update set
                discord_user_id=excluded.discord_user_id,
                customer_name=excluded.customer_name,
                phone=excluded.phone,
                email=excluded.email,
                discord_sheet_name=excluded.discord_sheet_name,
                discord_server_name=excluded.discord_server_name,
                payload=excluded.payload,
                active=true,synced_at=now()""",
                (source_ref,discord_id,name,phone,email,sheet_name,server_name,Jsonb(item)))
            synced += 1
        conn.commit()
    return {"ok":True,"customers_synced":synced}


@app.get("/admin/customer-source/discord-sheet/status")
def discord_customer_status(x_admin_key:str|None=Header(default=None)):
    admin(x_admin_key)
    with db() as conn, conn.cursor() as cur:
        cur.execute("select count(*) from discord_customer_staging where active")
        active=cur.fetchone()[0]
        cur.execute("select count(*) from discord_customer_staging where active and discord_user_id is not null")
        with_id=cur.fetchone()[0]
        cur.execute("select max(synced_at) from discord_customer_staging")
        last_sync=cur.fetchone()[0]
    return {"active_customers":active,"with_discord_id":with_id,"last_sync":last_sync}
