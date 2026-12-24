# Run: DATABASE_URL of a scratch Postgres in the script, then python3 tests/rewards/test_rewards_sync.py
# WARNING: drops and recreates the public schema of that scratch database.
import os, sys, asyncio, json, uuid
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fake_lightspeed as fake_ls
fake_ls.start(18977)
os.environ.update(DATABASE_URL="postgresql://postgres@localhost:55432/rw?host=/tmp", REWARDS_ADMIN_KEY="k"*32, REWARDS_DRY_RUN="true",
    LIGHTSPEED_DOMAIN="teststore", LIGHTSPEED_TOKEN="t", LIGHTSPEED_API_ORIGIN_FOR_TESTS="http://127.0.0.1:18977")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
import psycopg
with psycopg.connect(os.environ["DATABASE_URL"]) as c: c.execute("drop schema public cascade; create schema public")
import rewards_service as R
from fastapi.testclient import TestClient
S = fake_ls.S
ALL, STAFF = str(uuid.uuid4()), str(uuid.uuid4())
S["default"] = ALL
S["groups"] += [{"id": ALL, "name": "All Customers"}, {"id": STAFF, "name": "Staff"}]
cust = {n: str(uuid.uuid4()) for n in ["big", "mid", "none", "staff", "test"]}
S["customers"] = [{"id": cust[n], "first_name": n.title(), "last_name": "Customer", "email": n+"@x.test", "mobile": "319-555-01"+str(i).zfill(2),
                   "customer_group_id": STAFF if n == "staff" else ALL} for i, n in enumerate(cust)]
S["sales"] = [{"customer_id": cust["big"], "total_price": 900}, {"customer_id": cust["mid"], "total_price": 260},
              {"customer_id": cust["staff"], "total_price": 600}, {"customer_id": cust["test"], "total_price": 130}]
H = {"x-admin-key": "k"*32}
ok = lambda c, m: print(("PASS " if c else "FAIL ") + m)
with TestClient(R.app) as t:
    cfg = t.get("/admin/hc/config", headers=H).json()
    ok(cfg["config"]["mode"] == "dry_run" and [x["percent"] for x in cfg["config"]["tiers"]] == [5, 7, 9, 12] and cfg["config"]["autoRun"]["hour"] == 23, "seeded settings from the old fixed values")
    ok(t.get("/admin/hc/config").status_code == 401, "admin key required")
    # 1) dry run: no Lightspeed writes at all
    asyncio.run(R.calculate_and_sync("manual", "Tim"))
    writes = [c for c in S["calls"] if c[0] != "GET"]
    ok(writes == [], "dry run writes nothing to Lightspeed")
    run = t.get("/admin/hc/runs", headers=H).json()["runs"][0]
    ok(run["status"] == "success" and run["mode"] == "dry_run" and run["by"] == "Tim" and run["summary"]["groupsToCreate"] == 4, "dry run recorded with what it would do")
    found = t.get("/admin/hc/customers", params={"q": "big"}, headers=H).json()["customers"]
    ok(len(found) == 1 and found[0]["effectiveTier"] == 12 and found[0]["rollingSales"] == 900.0, "lookup by name")
    ok(len(t.get("/admin/hc/customers", params={"q": "5550101"}, headers=H).json()["customers"]) == 1, "lookup by phone digits")
    # 2) bad settings refused
    bad = json.loads(json.dumps(cfg["config"])); bad["tiers"][1]["percent"] = 4
    ok(t.put("/admin/hc/config", json={"config": bad}, headers=H).status_code == 400, "tiers must go up")
    bad = json.loads(json.dumps(cfg["config"])); bad["mode"] = "test"
    ok(t.put("/admin/hc/config", json={"config": bad}, headers=H).status_code == 400, "test mode needs test customers")
    # 3) test mode: only the test customer is changed; promotions exclude the chosen tag
    c2 = json.loads(json.dumps(cfg["config"])); c2["mode"] = "test"; c2["testCustomerIds"] = [cust["test"]]
    c2["exclusions"]["tag"] = [{"id": "tag-gift", "name": "Gift Cards"}]
    ok(t.put("/admin/hc/config", json={"config": c2, "updatedBy": "Tim"}, headers=H).status_code == 200, "save test mode")
    S["calls"].clear()
    r = asyncio.run(R.calculate_and_sync("manual", "Tim"))
    groups = {g["name"]: g["id"] for g in S["groups"]}
    ok(all(f"Rewards {p}%" in groups for p in (5, 7, 9, 12)), "groups made for each tier")
    promos = list(S["promotions"].values())
    p5 = next(p for p in promos if p["name"] == "Hobby Corner Rewards 5%")
    ok(len(promos) == 4 and p5["customer_group_ids"] == [groups["Rewards 5%"]] and p5["action"] == {"type": "basic_percent_discount", "value": 0.05, "include": [], "exclude": [{"field": "tag_id", "value": "tag-gift"}]}
       and p5["condition"]["exclude"] == [{"field": "tag_id", "value": "tag-gift"}] and p5["channels"] == ["Register"] and p5["use_promo_code"] is False, "promotion per tier, gift cards excluded")
    by = {c["id"]: c["customer_group_id"] for c in S["customers"]}
    ok(by[cust["test"]] == groups["Rewards 5%"] and by[cust["big"]] == ALL and by[cust["mid"]] == ALL, "test mode moved only the test customer")
    ok(len(S["values"]) == 1 and S["values"][0]["entity_id"] == cust["test"], "custom fields written only for the test customer")
    # 4) live: everyone moves; Staff group kept; rerun changes nothing new
    c3 = json.loads(json.dumps(c2)); c3["mode"] = "live"
    t.put("/admin/hc/config", json={"config": c3}, headers=H)
    asyncio.run(R.calculate_and_sync("manual", None))
    by = {c["id"]: c["customer_group_id"] for c in S["customers"]}
    ok(by[cust["big"]] == groups["Rewards 12%"] and by[cust["mid"]] == groups["Rewards 7%"] and by[cust["none"]] == ALL and by[cust["staff"]] == STAFF, "live: tiers applied, Staff kept in its own group")
    snap = t.get("/admin/hc/customers/" + cust["staff"], headers=H).json()["customer"]
    ok(snap["groupNote"] == "Kept in its own customer group", "staff note shown")
    S["calls"].clear(); asyncio.run(R.calculate_and_sync("manual", None))
    ok(not [c for c in S["calls"] if c[0] in ("POST", "PUT", "DELETE") and ("customer_groups" in c[1] or "promotions" in c[1])], "second run: no group or promotion changes")
    # 5) spend drops: customer leaves rewards group; exception override
    S["sales"] = [s for s in S["sales"] if s["customer_id"] != cust["mid"]]
    ok(t.put(f"/admin/hc/customers/{cust['none']}/exception", json={"excluded": False, "overrideTier": 9, "notes": "Club member", "updatedBy": "Tim"}, headers=H).status_code == 200, "save override")
    ok(t.put(f"/admin/hc/customers/{cust['none']}/exception", json={"overrideTier": 9, "specialDiscount": 10}, headers=H).status_code == 400, "override and special together refused")
    asyncio.run(R.calculate_and_sync("manual", None))
    by = {c["id"]: c["customer_group_id"] for c in S["customers"]}
    ok(by[cust["mid"]] == ALL and by[cust["none"]] == groups["Rewards 9%"], "dropped customer leaves group; override applied")
    one = t.get("/admin/hc/customers/" + cust["none"], headers=H).json()
    ok(one["customer"]["status"] == "Manual Override" and one["customer"]["exception"]["notes"] == "Club member" and one["customer"]["exception"]["updatedBy"] == "Tim", "customer view shows the exception")
    # 6) tier change: 12% tier removed -> its promotion archived, customer moves to 9%
    c4 = json.loads(json.dumps(c3)); c4["tiers"] = c4["tiers"][:3]
    t.put("/admin/hc/config", json={"config": c4}, headers=H)
    asyncio.run(R.calculate_and_sync("manual", None))
    by = {c["id"]: c["customer_group_id"] for c in S["customers"]}
    p12 = next(p for p in S["promotions"].values() if p["name"] == "Hobby Corner Rewards 12%")
    ok(p12["status"] == "archived" and by[cust["big"]] == groups["Rewards 9%"], "removed tier: promotion archived, customer moved down")
    # 6b) profiles combined in Customer Manager: the old one's sales count for the kept customer
    old, older = str(uuid.uuid4()), str(uuid.uuid4())
    S["customers"] += [{"id": old, "first_name": "Old", "last_name": "Profile", "customer_group_id": groups["Rewards 5%"]}, {"id": older, "first_name": "Older", "last_name": "Profile", "customer_group_id": ALL}]
    S["sales"] += [{"customer_id": old, "total_price": 200}, {"customer_id": older, "total_price": 60}]
    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        c.execute("create table hc_customer_combines(state text, result jsonb, finished_at timestamptz default clock_timestamp())")
        for a, k in ((older, old), (old, cust["mid"])): c.execute("insert into hc_customer_combines(state,result) values('DONE',jsonb_build_object('archivedId',%s::text,'keptId',%s::text))", (a, k))
    asyncio.run(R.calculate_and_sync("manual", None))
    by = {c["id"]: c["customer_group_id"] for c in S["customers"]}
    kept = t.get("/admin/hc/customers/" + cust["mid"], headers=H).json()["customer"]
    ok(kept["rollingSales"] == 260.0 and by[cust["mid"]] == groups["Rewards 7%"], "combined profiles: sales count for the kept customer")
    ok(by[old] == ALL and not t.get("/admin/hc/customers/" + old, headers=H).json()["found"], "old profile leaves its rewards group and the lookup")
    # 6c) qualifying purchases: soonest to expire first, RMS history and the old profile included
    from datetime import datetime, timedelta, timezone
    ago = lambda d: (datetime.now(timezone.utc) - timedelta(days=d)).replace(hour=18, minute=0).isoformat()
    day = lambda d: (datetime.now(timezone.utc) - timedelta(days=d)).date()
    S["sales"][:] = [{"customer_id": cust["mid"], "total_price": 40, "sale_date": ago(10), "invoice_number": "1042"},
                  {"customer_id": cust["mid"], "total_price": -15, "sale_date": ago(5), "invoice_number": "1050"},
                  {"customer_id": cust["mid"], "total_price": 0, "sale_date": ago(4)},
                  {"customer_id": old, "total_price": 200, "sale_date": ago(80), "invoice_number": "990"},
                  {"customer_id": cust["big"], "total_price": 900, "sale_date": ago(3)}]
    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        for n, d in (("77", 60), ("12", 200)): c.execute("insert into rewards_legacy_transactions(customer_id,sale_date,pretax_amount,source_ref) values(%s,%s,25,%s)", (cust["mid"], ago(d), "RMS:5:" + n))
    b = t.get(f"/admin/hc/customers/{cust['mid']}/purchases", headers=H).json()
    ok([(x["invoice"], x["amount"], x["source"], x["oldProfile"]) for x in b["purchases"]] == [("990", 200.0, "lightspeed", True), ("77", 25.0, "rms", False), ("1042", 40.0, "lightspeed", False), ("1050", -15.0, "lightspeed", False)], "purchases: soonest to expire first, nothing outside the look-back")
    ok(b["purchases"][0]["date"] == day(80).isoformat() and b["purchases"][0]["expires"] == (day(80) + timedelta(days=91)).isoformat(), "expiry is the purchase date plus the look-back")
    asyncio.run(R.calculate_and_sync("manual", None))
    ok(b["total"] == 250.0 == t.get("/admin/hc/customers/" + cust["mid"], headers=H).json()["customer"]["rollingSales"] and b["complete"], "purchases add up to what the run counts")
    ok(t.get(f"/admin/hc/customers/{cust['mid']}/purchases").status_code == 401, "purchases need the admin key")
    # 7) filters and run-now
    f = t.get("/admin/hc/filters", headers=H).json()
    ok(f["connected"] and [x["name"] for x in f["tag"]] == ["Games Workshop New", "Gift Cards"], "filters list tags")
    ok(t.post("/admin/hc/run", json={"by": "Tim"}, headers=H).json()["started"] is True, "run now starts")
