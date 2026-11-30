"""FCM channel test with a fake sender (no Firebase project needed).  Run from backend/:  python tests/fcm_test.py"""
import os, sys, tempfile
os.environ["OPS_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "ops.db")
os.environ["FIREBASE_PROJECT_ID"] = "demo-project"
os.environ["FIREBASE_SERVICE_ACCOUNT_JSON"] = "{}"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fastapi.testclient import TestClient
from app import main
from app.routers import warnings as ops
from app.db import database as db
c = TestClient(main.app)
F, O, I, V = {"X-User-Id": "u-farhan"}, None, {"X-User-Id": "u-imran"}, {"X-User-Id": "u-bilal"}
bad = []
def ok(n, cond, x=""):
    print(("PASS " if cond else "FAIL ") + n, x)
    if not cond: bad.append(n)

calls = []
ops.fcm_send = lambda tokens, title, body, url="/inbox", severity="": (calls.append((tokens, title, body, severity)) or {"configured": True, "sent": len(tokens), "failed": 0, "removed": 0})
TOK = "t" * 40
ok("anon cannot register", c.post("/api/push/register", json={"token": TOK}).status_code == 401)
ok("short token rejected", c.post("/api/push/register", headers=I, json={"token": "x"}).status_code == 422)
r = c.post("/api/push/register", headers=I, json={"token": TOK}); ok("citizen registers device", r.status_code == 200, r.json())
ok("status shows 1 device", c.get("/api/push/status", headers=I).json()["devices"] == 1)
c.post("/api/agents/run", headers=F, json={"force_level": "Severe", "city_ids": ["sukkur"]})
d = [x for x in c.get("/api/alerts/drafts?status=pending", headers=F).json() if x["severity"] == "Severe"][0]
ok("pending draft sends NO push", len(calls) == 0)
c.post(f"/api/alerts/drafts/{d['id']}/send", headers=F)
ok("blocked send sends NO push", len(calls) == 0)
r = c.post(f"/api/alerts/drafts/{d['id']}/approve", headers=F); ok("approve works", r.status_code == 200, r.json())
ok("push sent once to the registered device", len(calls) == 1 and calls[0][0] == [TOK], calls[:1])
ok("Urdu user gets the Urdu title", any(ch in calls[0][1] for ch in "سیلاب") if calls else False, calls[0][1] if calls else "")
ok("push delivery row recorded", db.one("select count(*) n from deliveries where channel='push' and status='sent'")["n"] == 1)
ok("unregister removes device", c.post("/api/push/unregister", headers=I, json={"token": TOK}).status_code == 200 and c.get("/api/push/status", headers=I).json()["devices"] == 0)
# not configured -> simulated rows, no crash
os.environ.pop("FIREBASE_SERVICE_ACCOUNT_JSON")
c.post("/api/push/register", headers=I, json={"token": TOK})
c.post("/api/agents/run", headers=F, json={"force_level": "High", "city_ids": ["multan"]})
d2 = [x for x in c.get("/api/alerts/drafts?status=pending", headers=F).json()]
ok("have a second draft", len(d2) >= 1)
if d2:
    db.run("update users set city_id='multan' where id='u-imran'")
    c.post(f"/api/alerts/drafts/{d2[0]['id']}/approve", headers=F)
    ok("unconfigured backend records 'simulated' push", db.one("select count(*) n from deliveries where channel='push' and status='simulated'")["n"] >= 1)
ok("test endpoint says 503 when unconfigured", c.post("/api/push/test", headers=I).status_code == 503)
print("\n%d failed" % len(bad), bad); sys.exit(1 if bad else 0)
