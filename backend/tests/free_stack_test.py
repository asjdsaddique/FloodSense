"""Tests for the 100%-free stack pieces, using local fake servers (no accounts needed).
 1) SMTP e-mail (Brevo/Gmail style) delivers an approved alert in English + Urdu
 2) Operations DB backup -> wipe -> restore through a fake Supabase Storage API
Run from backend/:  python tests/free_stack_test.py"""
import http.server, os, sys, tempfile, threading, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
tmp = tempfile.mkdtemp()
os.environ["OPS_DB_PATH"] = os.path.join(tmp, "a.db")
bad = []
def ok(n, c, x=""):
    print(("PASS " if c else "FAIL ") + n, x)
    if not c: bad.append(n)

# ---------- fake SMTP ----------
from aiosmtpd.controller import Controller
inbox = []
class H:
    async def handle_DATA(self, server, session, envelope):
        inbox.append((envelope.mail_from, envelope.rcpt_tos, envelope.content.decode("utf8", "replace"))); return "250 OK"
smtp = Controller(H(), hostname="127.0.0.1", port=8025); smtp.start()
os.environ.update(SMTP_HOST="127.0.0.1", SMTP_PORT="8025", SMTP_STARTTLS="0", SMTP_FROM="alerts@floodsense.test")

# ---------- fake Supabase Storage ----------
store = {}
class S(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _auth(self): return self.headers.get("Authorization") == "Bearer SERVICEKEY"
    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0)); body = self.rfile.read(n)
        if not self._auth(): self.send_response(401); self.end_headers(); return
        if self.path == "/storage/v1/bucket": store.setdefault("__bucket__", True); self.send_response(200); self.end_headers(); self.wfile.write(b"{}"); return
        if self.path.startswith("/storage/v1/object/") and self.headers.get("x-upsert") == "true":
            store[self.path.split("/storage/v1/object/")[1]] = body; self.send_response(200); self.end_headers(); self.wfile.write(b"{}"); return
        self.send_response(400); self.end_headers()
    def do_GET(self):
        if not self._auth(): self.send_response(401); self.end_headers(); return
        key = self.path.replace("/storage/v1/object/authenticated/", "").replace("/storage/v1/object/", "")
        if key in store: self.send_response(200); self.end_headers(); self.wfile.write(store[key])
        else: self.send_response(404); self.end_headers()
srv = http.server.ThreadingHTTPServer(("127.0.0.1", 8026), S); threading.Thread(target=srv.serve_forever, daemon=True).start()

# ================= 1) e-mail =================
from fastapi.testclient import TestClient
from app import main
from app.routers import warnings as ops
from app.db import database as db
c = TestClient(main.app)
F = {"X-User-Id": "u-farhan"}
ok("mailer picks smtp", ops._mailer() == "smtp")
db.run("update users set email='citizen@real-mail.test' where id='u-imran'")
c.post("/api/agents/run", headers=F, json={"force_level": "Severe", "city_ids": ["sukkur"]})
d = [x for x in c.get("/api/alerts/drafts?status=pending", headers=F).json() if x["severity"] == "Severe"][0]
r = c.post(f"/api/alerts/drafts/{d['id']}/approve", headers=F)
ok("approve ok", r.status_code == 200, r.json())
to_citizen = [m for m in inbox if "citizen@real-mail.test" in m[1]]
ok("real address got exactly one e-mail", len(to_citizen) == 1, len(inbox))
import email, email.policy
msg = email.message_from_string(to_citizen[0][2], policy=email.policy.default)
plain = msg.get_body(preferencelist=("plain",)).get_content()
html = msg.get_body(preferencelist=("html",)).get_content()
ok("subject has English and Urdu titles", "SEVERE".lower() in msg["Subject"].lower() and "سیلاب" in msg["Subject"], msg["Subject"])
ok("plain part has English, Urdu and the disclaimer", "Sukkur" in plain and "سیلاب" in plain and "NDMA/PMD" in plain)
ok("html part is right-to-left for Urdu", "dir='rtl'" in html and "سیلاب" in html)
ok("demo @example.com addresses NOT mailed", all("example.com" not in rc for m in inbox for rc in m[1]))
ok("delivery row says sent", db.one("select count(*) n from deliveries where channel='email' and status='sent'")["n"] == 1)
r = c.post("/api/email/test", headers=F, json={"to": "me@real-mail.test"}); ok("email test endpoint", r.status_code == 200 and r.json()["provider"] == "smtp", r.json())
r = c.post("/api/email/test", headers={"X-User-Id": "u-imran"}, json={}); ok("citizen cannot use test endpoint", r.status_code == 403)
os.environ["SMTP_PORT"] = "1"   # broken server -> failure recorded, app keeps working
c.post("/api/agents/run", headers=F, json={"force_level": "High", "city_ids": ["multan"]})
db.run("update users set city_id='multan', email='x@real-mail.test' where id='u-imran'")
d2 = c.get("/api/alerts/drafts?status=pending", headers=F).json()[0]
r = c.post(f"/api/alerts/drafts/{d2['id']}/approve", headers=F)
ok("SMTP failure does not break approval", r.status_code == 200)
ok("failed e-mail recorded as failed", db.one("select count(*) n from deliveries where channel='email' and status='failed'")["n"] >= 1)

# ================= 2) backup / restore =================
from app.db import backup as ops_backup
ok("backup disabled without Supabase vars", ops_backup.enabled() is False)
os.environ.update(SUPABASE_URL="http://127.0.0.1:8026", SUPABASE_SERVICE_ROLE_KEY="SERVICEKEY")
ok("backup enabled with vars", ops_backup.enabled())
ok("push uploads a snapshot", ops_backup.push(force=True), ops_backup.status())
key = "ops-backup/ops.db"
ok("stored object is a SQLite file", store.get(key, b"")[:15] == b"SQLite format 3")
users_before = db.one("select count(*) n from users")["n"]; drafts_before = db.one("select count(*) n from alert_drafts")["n"]
n_before = db.WRITES
ok("no re-upload when nothing changed", ops_backup.push() is False)
db.run("update users set name='Changed Name' where id='u-sana'")
ok("re-upload after a write", ops_backup.push() is True)
# simulate Render wiping the disk: brand-new empty path
db._conn.close(); db._conn = None
new_path = os.path.join(tmp, "wiped", "b.db"); db.DB_PATH = __import__("pathlib").Path(new_path)
ok("restore pulls the file back", ops_backup.restore_if_missing().startswith("restored"), ops_backup.status())
ok("restored DB has the same users", db.one("select count(*) n from users")["n"] == users_before)
ok("restored DB has the drafts and the latest edit", db.one("select count(*) n from alert_drafts")["n"] == drafts_before and db.one("select name from users where id='u-sana'")["name"] == "Changed Name")
db.seed()
ok("seed after restore does not duplicate", db.one("select count(*) n from users")["n"] == users_before)
ok("existing local DB is not overwritten", ops_backup.restore_if_missing() == "local-db-present")
os.environ["SUPABASE_URL"] = "http://127.0.0.1:1"
ok("storage outage: push fails quietly", ops_backup.push(force=True) is False and ops_backup.status()["last_error"] is not None)
ok("storage outage: restore does not crash", ops_backup.restore_if_missing() in ("local-db-present", "restore-error", "no-backup-found"))
smtp.stop()
print("\n%d failed" % len(bad), bad); sys.exit(1 if bad else 0)
