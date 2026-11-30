"""Accounts, saved cities and admin control. Run:  python tests/accounts_test.py   (from the backend folder)"""
import os, sys, tempfile
os.environ["OPS_DB_PATH"] = tempfile.mkdtemp() + "/t.db"
os.environ["OPS_BACKUP"] = "0"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fastapi.testclient import TestClient
from app import main
from app.domain.cities import CITIES

c = TestClient(main.app)
fails = 0
def ok(name, cond):
    global fails
    print(("PASS " if cond else "FAIL ") + name)
    fails += 0 if cond else 1
H = lambda t: {"Authorization": f"Bearer {t}"}

# guests
ok("guest /api/ops/me is null", c.get("/api/ops/me").json() is None)
ok("guest sees 14 preset cities", len(c.get("/api/cities").json()) == 14)
ok("guest cannot save a place", c.post("/api/my/cities", json={"name": "Taunsa", "lat": 30.7, "lon": 70.65}).status_code == 401)
ok("X-User-Id header is ignored by default", c.get("/api/ops/me", headers={"X-User-Id": "u-asjid"}).json() is None)

# register / login
r = c.post("/api/auth/register", json={"name": "Test User", "email": "Test@Mail.com", "password": "short"})
ok("short password rejected", r.status_code == 422)
r = c.post("/api/auth/register", json={"name": "Test User", "email": "test@mail.com", "password": "longenough1"})
ok("register ok", r.status_code == 200 and r.json()["user"]["role"] == "citizen")
tok = r.json()["token"]
ok("duplicate e-mail rejected (case-insensitive)", c.post("/api/auth/register", json={"name": "X Y", "email": "TEST@mail.com", "password": "longenough1"}).status_code == 409)
ok("token identifies user", c.get("/api/ops/me", headers=H(tok)).json()["email"] == "test@mail.com")
ok("wrong password -> 401", c.post("/api/auth/login", json={"email": "test@mail.com", "password": "nope"}).status_code == 401)
r = c.post("/api/auth/login", json={"email": "test@mail.com", "password": "longenough1"})
ok("login ok", r.status_code == 200)
tok2 = r.json()["token"]
c.post("/api/auth/logout", headers=H(tok2))
ok("logged-out token is dead", c.get("/api/ops/me", headers=H(tok2)).json() is None)
ok("other session still alive", c.get("/api/ops/me", headers=H(tok)).json() is not None)
ok("citizen cannot open admin users", c.get("/api/admin/users", headers=H(tok)).status_code == 403)
ok("citizen cannot add global city", c.post("/api/admin/cities", headers=H(tok), json={"name": "Zzz", "lat": 30, "lon": 70}).status_code == 403)
ok("citizen cannot add shelter", c.post("/api/admin/shelters", headers=H(tok), json={"name": "Hall", "lat": 27.7, "lon": 68.8, "capacity": 10}).status_code == 403)

# search + save city
res = c.get("/api/geocode", params={"q": "taun"}).json()
ok("place search finds Taunsa", any(x["name"] == "Taunsa" for x in res))
t = [x for x in res if x["name"] == "Taunsa"][0]
r = c.post("/api/my/cities", headers=H(tok), json={"name": t["name"], "province": t["province"], "lat": t["lat"], "lon": t["lon"]})
ok("save place ok + becomes home city", r.status_code == 200 and r.json()["user"]["city_id"] == r.json()["city"]["id"])
cid = r.json()["city"]["id"]
ok("estimated factors come from nearest preset", r.json()["city"]["estimated_from"] in {x["name"] for x in CITIES})
ok("owner sees 15 cities", len(c.get("/api/cities", headers=H(tok)).json()) == 15)
ok("guest still sees 14 (private)", len(c.get("/api/cities").json()) == 14)
ok("saving same place twice does not duplicate", c.post("/api/my/cities", headers=H(tok), json={"name": "Taunsa", "lat": t["lat"], "lon": t["lon"]}).json()["city"]["id"] == cid)
ok("forecast works for a custom city", c.get(f"/api/forecast7/{cid}", params={"demo": "true"}).status_code == 200)
ok("home city restored on next /me", c.get("/api/ops/me", headers=H(tok)).json()["city_id"] == cid)

# admin
r = c.post("/api/auth/login", json={"email": "asjid@example.com", "password": "Flood@123"})
ok("demo admin logs in", r.status_code == 200 and r.json()["user"]["role"] == "admin")
A = H(r.json()["token"])
ok("demo accounts listed", len(c.get("/api/auth/demo-accounts").json()["accounts"]) >= 7)
r = c.post("/api/admin/cities", headers=A, json={"name": "Taunsa Sharif", "province": "Punjab", "lat": 30.70, "lon": 70.65})
ok("admin adds global city", r.status_code == 200)
gid = r.json()["id"]
ok("global city visible to guests", len(c.get("/api/cities").json()) == 15)
ok("admin edits factors", c.patch(f"/api/admin/cities/{gid}", headers=A, json={"factors": {"Siltation": 9}}).json()["factors"]["Siltation"] == 9)
ok("factor out of range rejected", c.patch(f"/api/admin/cities/{gid}", headers=A, json={"factors": {"Siltation": 11}}).status_code == 422)
ok("admin deletes city", c.delete(f"/api/admin/cities/{gid}", headers=A).status_code == 200 and len(c.get("/api/cities").json()) == 14)

shel = {"name": "Test Relief Camp", "lat": 27.7, "lon": 68.86, "capacity": 100, "occupancy": 20, "medical": True, "condition": "open", "verified": True, "contact": "0300-1234567"}
r = c.post("/api/admin/shelters", headers=A, json=shel)
ok("admin adds shelter", r.status_code == 200)
sid = r.json()["id"]
row = [s for s in c.get("/api/shelters").json() if s["id"] == sid][0]
ok("shelter saved with verified flag", row["verified"] == 1 and row["occupancy"] == 20 and row["medical"] == 1)
ok("occupancy > capacity rejected", c.put(f"/api/admin/shelters/{sid}", headers=A, json=shel | {"occupancy": 500}).status_code == 422)
ok("admin updates shelter", c.put(f"/api/admin/shelters/{sid}", headers=A, json=shel | {"capacity": 200, "condition": "limited", "name": "Renamed Camp"}).status_code == 200)
row = [s for s in c.get("/api/shelters").json() if s["id"] == sid][0]
ok("update applied", row["capacity"] == 200 and row["condition"] == "limited" and row["name"] == "Renamed Camp")
ok("admin resets QR code", c.post(f"/api/admin/shelters/{sid}/reset-code", headers=A).status_code == 200)
ok("admin deletes shelter", c.delete(f"/api/admin/shelters/{sid}", headers=A).status_code == 200 and not [s for s in c.get("/api/shelters").json() if s["id"] == sid])

# admin creates a user and resets a password
r = c.post("/api/admin/users", headers=A, json={"name": "New Officer", "email": "off@dept.pk", "password": "officer-pass1", "role": "officer"})
ok("admin creates officer", r.status_code == 200 and r.json()["role"] == "officer")
ok("officer can log in", c.post("/api/auth/login", json={"email": "off@dept.pk", "password": "officer-pass1"}).status_code == 200)
ok("citizen cannot create users", c.post("/api/admin/users", headers=H(tok), json={"name": "Evil", "email": "e@e.pk", "password": "password123", "role": "admin"}).status_code == 403)
ok("reset password", c.post(f"/api/admin/users/{r.json()['id']}/password", headers=A, json={"password": "reset-pass-22"}).status_code == 200)
ok("old password dead, new works", c.post("/api/auth/login", json={"email": "off@dept.pk", "password": "officer-pass1"}).status_code == 401 and c.post("/api/auth/login", json={"email": "off@dept.pk", "password": "reset-pass-22"}).status_code == 200)

# change password
ok("change password needs the old one", c.post("/api/auth/password", headers=H(tok), json={"current": "bad", "new": "another-pass1"}).status_code == 403)
ok("change password ok", c.post("/api/auth/password", headers=H(tok), json={"current": "longenough1", "new": "another-pass1"}).status_code == 200)
ok("new password works", c.post("/api/auth/login", json={"email": "test@mail.com", "password": "another-pass1"}).status_code == 200)

# history is private
ok("guest cannot save prediction", c.post("/api/predict", json={"factors": CITIES[0]["f"], "save": True}).status_code == 401)
ok("user saves prediction", c.post("/api/predict", headers=H(tok), json={"factors": CITIES[0]["f"], "save": True, "city_name": "T"}).status_code == 200)
ok("owner sees 1 item", len(c.get("/api/history", headers=H(tok)).json()) == 1)
ok("guest sees none", c.get("/api/history").json() == [])
ok("admin does not see others' items", len(c.get("/api/history", headers=A).json()) == 0)

# IoT
dv = c.get("/api/iot/devices").json()
ok("demo sensors seeded", len(dv) >= 6 and all("key" not in d for d in dv))
ok("sensor history", len(c.get(f"/api/iot/devices/{dv[0]['id']}/readings").json()["readings"]) >= 20)
ok("ingest without key rejected", c.post("/api/iot/ingest", json={"value": 1}).status_code == 401)
ok("ingest with demo key", c.post("/api/iot/ingest", headers={"X-Device-Key": "demo-key-iot-demo1"}, json={"value": 8.4}).json()["status"] == "danger")
import time; time.sleep(1.1)
ok("out-of-range value rejected", c.post("/api/iot/ingest", headers={"X-Device-Key": "demo-key-iot-demo1"}, json={"value": 900}).status_code == 422)
r = c.post("/api/admin/iot/devices", headers=A, json={"name": "Test gauge", "kind": "river_level", "lat": 27.7, "lon": 68.8, "city_id": "sukkur"})
ok("admin creates device + gets key", r.status_code == 200 and r.json()["key"].startswith("fsk_"))
k2, d2 = r.json()["key"], r.json()["id"]
ok("new key works", c.post("/api/iot/ingest", headers={"X-Device-Key": k2}, json={"batch": [{"value": 5.0}, {"value": 6.6}]}).json()["status"] == "warning")
nk = c.post(f"/api/admin/iot/devices/{d2}/rotate-key", headers=A).json()["key"]
time.sleep(1.1)
ok("rotated key replaces old", c.post("/api/iot/ingest", headers={"X-Device-Key": k2}, json={"value": 1}).status_code == 401 and c.post("/api/iot/ingest", headers={"X-Device-Key": nk}, json={"value": 1}).status_code == 200)
ok("citizen cannot create device", c.post("/api/admin/iot/devices", headers=H(tok), json={"name": "Evil gauge", "kind": "rain_gauge", "lat": 27, "lon": 68}).status_code == 403)
ok("simulate runs", c.post("/api/admin/iot/simulate", headers=A).json()["devices"] >= 7)
sh = c.get("/api/shelters").json()[0]
ok("counter needs shelter", c.post("/api/admin/iot/devices", headers=A, json={"name": "Counter x", "kind": "shelter_counter", "lat": 27, "lon": 68}).status_code == 422)
ok("admin deletes device", c.delete(f"/api/admin/iot/devices/{d2}", headers=A).status_code == 200)

# account extras
ok("profile edit", c.patch("/api/auth/profile", headers=H(tok), json={"phone": "0300-1234567", "avatar": "#0ea5e9", "area_note": "Near canal"}).json()["phone"] == "0300-1234567")
ok("bad phone rejected", c.patch("/api/auth/profile", headers=H(tok), json={"phone": "abc"}).status_code == 422)
ok("email change needs password", c.post("/api/auth/email", headers=H(tok), json={"email": "new@mail.com", "password": "x"}).status_code == 403)
ok("email change ok", c.post("/api/auth/email", headers=H(tok), json={"email": "new@mail.com", "password": "another-pass1"}).json()["email"] == "new@mail.com")
ss = c.get("/api/auth/sessions", headers=H(tok)).json()
ok("sessions listed with current flag", any(s["current"] for s in ss))
ok("export has predictions", len(c.get("/api/auth/export", headers=H(tok)).json()["predictions"]) == 1)
ok("sign out others", c.post("/api/auth/sessions/sign-out-others", headers=H(tok)).status_code == 200)
ok("cache headers on meta", "max-age" in c.get("/api/meta").headers.get("cache-control", ""))
ok("delete account", c.post("/api/auth/delete-account", headers=H(tok), json={"password": "another-pass1"}).status_code == 200 and c.get("/api/ops/me", headers=H(tok)).json() is None)

# image model endpoint reports clearly when torch is missing
r = c.get("/api/image-model")
ok("image-model endpoint answers", r.status_code == 200)
print("\nimage-model:", r.json())
print("\nFAILED:", fails)
sys.exit(1 if fails else 0)
