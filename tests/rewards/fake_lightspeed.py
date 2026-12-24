# Stand-in Lightspeed for Rewards tests: customers, sales, custom fields, groups, promotions, filters.
import json, threading, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
S = {"customers": [], "sales": [], "groups": [], "members": {}, "promotions": {}, "fields": [], "values": [], "calls": [],
     "tags": [{"id": "tag-gift", "name": "Gift Cards"}, {"id": "tag-gw", "name": "Games Workshop New"}], "brands": [], "product_types": [], "suppliers": []}
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def body(self):
        n = int(self.headers.get("content-length") or 0); return json.loads(self.rfile.read(n) or b"null") if n else None
    def send(self, code, obj=None):
        b = b"" if obj is None else json.dumps(obj).encode()
        self.send_response(code); self.send_header("content-type", "application/json"); self.send_header("content-length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def handle_any(self, m):
        u = urlparse(self.path); p = u.path; q = parse_qs(u.query); b = self.body() if m in ("POST", "PUT", "DELETE") else None
        S["calls"].append((m, p, b))
        if p.endswith("/search"):
            t = q["type"][0]; off = int(q.get("offset", ["0"])[0])
            data = S["customers"] if t == "customers" else S["sales"]
            if "customer_id" in q: data = [x for x in data if x.get("customer_id") == q["customer_id"][0]]
            return self.send(200, {"data": data[off:off+1000]})
        if p.endswith("/workflows/custom_fields") and m == "GET": return self.send(200, {"data": [{"name": n} for n in S["fields"]]})
        if p.endswith("/workflows/custom_fields") and m == "POST": S["fields"].append(b["name"]); return self.send(200, {"data": b})
        if p.endswith("/workflows/custom_fields/values"): S["values"].append(b); return self.send(200, {"data": True})
        if p.endswith("/customer_groups") and m == "GET": return self.send(200, {"data": S["groups"], "version": {"max": None, "min": None}})
        if p.endswith("/customer_groups") and m == "POST":
            g = {"id": str(uuid.uuid4()), "group_id": "g", "name": b["name"], "deleted_at": None}; S["groups"].append(g); return self.send(201, {"data": g})
        if "/customer_groups/" in p and p.endswith("/customers"):
            gid = p.split("/customer_groups/")[1].split("/")[0]
            for cid in b["customer_ids"]:
                c = next(x for x in S["customers"] if x["id"] == cid)
                if m == "POST": c["customer_group_id"] = gid
                elif c.get("customer_group_id") == gid: c["customer_group_id"] = S["default"]
            return self.send(201 if m == "POST" else 204, True if m == "POST" else None)
        if p.endswith("/promotions") and m == "POST":
            pid = str(uuid.uuid4()); S["promotions"][pid] = b; return self.send(201, {"data": {**b, "id": pid}})
        if "/promotions/" in p and m == "PUT":
            pid = p.rsplit("/", 1)[1]; S["promotions"][pid] = b; return self.send(200, {"data": {**b, "id": pid}})
        for coll in ("tags", "brands", "product_types", "suppliers"):
            if p.endswith("/" + coll): return self.send(200, {"data": S[coll], "version": {"max": None, "min": None}})
        return self.send(404, {"error": p})
    def do_GET(self): self.handle_any("GET")
    def do_POST(self): self.handle_any("POST")
    def do_PUT(self): self.handle_any("PUT")
    def do_DELETE(self): self.handle_any("DELETE")
def start(port):
    srv = ThreadingHTTPServer(("127.0.0.1", port), H); threading.Thread(target=srv.serve_forever, daemon=True).start(); return srv
