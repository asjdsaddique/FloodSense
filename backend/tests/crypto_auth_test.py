"""AES field encryption, migration script and Supabase password flow (Supabase is faked). Run: python tests/crypto_auth_test.py"""
import base64, os, subprocess, sys, tempfile, urllib.request
BACK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY = base64.b64encode(os.urandom(32)).decode()
os.environ.update(FIELD_ENC_KEY=KEY, OPS_DB_PATH=tempfile.mkdtemp() + "/t.db", OPS_BACKUP="0", SUPABASE_PASSWORD_AUTH="0")
sys.path[:0] = [BACK, os.path.join(BACK, "scripts")]
from fastapi.testclient import TestClient
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from app import main
from app.db import database as db
from app.routers import accounts
from app.services import supa_auth
import crypto_fields as cf
import encrypt_existing

fails = 0
def ok(name, cond):
    global fails
    print(("PASS " if cond else "FAIL ") + name); fails += 0 if cond else 1
def raises(f):
    try: f()
    except Exception: return True
    return False
def startup(key):
    env = dict(os.environ, FIELD_ENC_KEY=key)
    return subprocess.run([sys.executable, "-c", "import crypto_fields"], cwd=BACK, env=env, capture_output=True).returncode

# AES
t = cf.encrypt("0300-1234567")
ok("round trip", t.startswith("v1:") and cf.decrypt(t) == "0300-1234567")
ok("new nonce every time", cf.encrypt("x") != cf.encrypt("x"))
blob = bytearray(base64.b64decode(t[3:])); blob[-1] ^= 1
ok("tamper detected", raises(lambda: cf.decrypt("v1:" + base64.b64encode(blob).decode())))
raw = base64.b64decode(t[3:])
ok("wrong key fails", raises(lambda: AESGCM(os.urandom(32)).decrypt(raw[:12], raw[12:], None)))
ok("missing key stops startup", startup("") != 0)
ok("short key stops startup", startup(base64.b64encode(b"short").decode()) != 0)

c = TestClient(main.app)
H = lambda tok: {"Authorization": f"Bearer {tok}"}
r = c.post("/api/auth/register", json={"name": "Enc User", "email": "enc@mail.com", "password": "longenough1"}).json()
uid, tok = r["user"]["id"], r["token"]
c.patch("/api/auth/profile", headers=H(tok), json={"phone": "0300-7654321"})
stored = db.q("select name as a, phone as b from users where id=?", (uid,))[0]
ok("name and phone stored encrypted", stored["a"].startswith("v1:") and stored["b"].startswith("v1:"))
ok("owner reads plaintext", c.get("/api/ops/me", headers=H(tok)).json()["name"] == "Enc User")

# migration script
db.run("update users set phone=? where id=?", ("0311-0000000", uid))
ok("dry run changes nothing", encrypt_existing.main(dry=True) >= 1 and db.q("select phone as b from users where id=?", (uid,))[0]["b"] == "0311-0000000")
encrypt_existing.main()
ok("second run does nothing", encrypt_existing.main() == 0)

# Google-style accounts must never receive the public demo password
db.run("insert into users(id,name,email,role,lang,created_at) values('u-realperson','v','g@mail.com','citizen','en',?)", (db.now(),))
db.ensure_demo_passwords()
ok("no demo password on real accounts", not db.q("select pw_hash from users where id='u-realperson'")[0]["pw_hash"])

# Supabase mode (fake)
store = {}
os.environ.update(SUPABASE_PASSWORD_AUTH="1", SUPABASE_URL="http://fake.invalid", SUPABASE_SERVICE_ROLE_KEY="k")
supa_auth.set_password = lambda e, p: store.__setitem__(e, p) is None
supa_auth.password_ok = lambda e, p: store.get(e) == p
hash_of = lambda i: db.q("select pw_hash from users where id=?", (i,))[0]["pw_hash"]
login = lambda e, p: c.post("/api/auth/login", json={"email": e, "password": p})
ok("old register closed", c.post("/api/auth/register", json={"name": "No One", "email": "n@mail.com", "password": "longenough1"}).status_code == 410)
ok("wrong password refused", login("enc@mail.com", "nope-nope").status_code == 401 and hash_of(uid))
ok("old password works and migrates", login("enc@mail.com", "longenough1").status_code == 200 and not hash_of(uid) and store["enc@mail.com"] == "longenough1")
ok("login again through Supabase", login("enc@mail.com", "longenough1").status_code == 200)
saved = supa_auth.set_password
supa_auth.set_password = lambda e, p: False
h, s = db.hash_password("keepme-123")
db.run("update users set pw_hash=?, pw_salt=? where id=?", (h, s, uid))
ok("failed migration keeps old hash", login("enc@mail.com", "keepme-123").status_code == 200 and hash_of(uid))
supa_auth.set_password = saved

# set-password endpoint: verified e-mail only
class Fake:
    def __init__(self, confirmed): self.confirmed = confirmed
    def __call__(self, req, timeout=0):
        import io, json
        return io.BytesIO(json.dumps({"email": "enc@mail.com", "email_confirmed_at": "2026-01-01" if self.confirmed else None}).encode())
os.environ["SUPABASE_ANON_KEY"] = "a"
real = urllib.request.urlopen
body = {"access_token": "x" * 40}
urllib.request.urlopen = Fake(False)
ok("unverified e-mail refused", c.post("/api/auth/password-set", json=body).status_code == 401)
urllib.request.urlopen = Fake(True)
r = c.post("/api/auth/password-set", json=body)
ok("password-set signs in and drops old hash", r.status_code == 200 and not hash_of(uid))
ok("old sessions removed", c.get("/api/ops/me", headers=H(tok)).json() is None)
urllib.request.urlopen = real

print("FAILED:", fails); sys.exit(1 if fails else 0)
