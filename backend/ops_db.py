"""Operations datastore for the agent / approval / shelter / report features.

SQLite keeps the demo zero-setup. The same tables exist for production in supabase/1_setup.sql (part C)
(PostgreSQL + PostGIS + row-level security). Set SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY and every important row is
also mirrored to Supabase (best effort), which powers Realtime banners.

The approval gate is enforced INSIDE the database: a trigger aborts any insert into `deliveries` whose draft is not
`approved`. Application bugs therefore cannot send an unapproved alert.
"""
from __future__ import annotations

import json
import os
import secrets
import sqlite3
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

DB_PATH = Path(os.environ.get("OPS_DB_PATH", Path(__file__).parent / "data" / "ops.db"))
_lock = threading.RLock()
_conn: Optional[sqlite3.Connection] = None
WRITES = 0   # bumped on every write; the backup thread uploads when it changes

ROLES = ("citizen", "volunteer", "officer", "analyst", "admin")

SCHEMA = """
create table if not exists users(
  id text primary key, name text not null, email text, role text not null default 'citizen',
  city_id text, lang text not null default 'en', volunteer_verified integer not null default 0,
  active integer not null default 1, alerts_on integer not null default 1, created_at text not null);
create table if not exists settings(key text primary key, value text not null);
create table if not exists alert_drafts(
  id text primary key, city_id text not null, city_name text not null, severity text not null, probability real not null,
  title_en text not null, title_ur text not null, body_en text not null, body_ur text not null,
  status text not null default 'pending' check (status in ('pending','approved','rejected','sent')),
  wording text, drafted_by text not null default 'agent:warning', edited integer not null default 0,
  reviewed_by text, reviewed_at text, reject_reason text, approved_at text, sent_at text, expires_at text,
  agent_trace text, checks text, created_at text not null);
create table if not exists deliveries(
  id integer primary key autoincrement, draft_id text not null references alert_drafts(id), user_id text, channel text not null,
  status text not null, detail text, created_at text not null, read_at text);
create trigger if not exists gate_deliveries before insert on deliveries
when coalesce((select status from alert_drafts where id = new.draft_id),'missing') not in ('approved','sent')
begin select raise(abort, 'APPROVAL_GATE: draft is not approved'); end;
create table if not exists gate_attempts(
  id integer primary key autoincrement, draft_id text, actor text, blocked integer not null, reason text, created_at text not null);
create table if not exists activity_log(
  id integer primary key autoincrement, actor text, role text, action text not null, entity text, entity_id text,
  details text, created_at text not null);
create table if not exists shelters(
  id text primary key, name text not null, lat real not null, lon real not null, capacity integer not null, occupancy integer not null default 0,
  food_ok integer not null default 1, water_ok integer not null default 1, medical integer not null default 0, women_children integer not null default 0,
  accessible integer not null default 0, livestock integer not null default 0, condition text not null default 'open'
    check (condition in ('open','limited','full','closed')),
  verified integer not null default 0, verified_by text, verified_at text, contact text, token text not null, note text, updated_at text not null);
create table if not exists shelter_checkins(
  id integer primary key autoincrement, shelter_id text not null references shelters(id), user_id text not null, people integer not null,
  checked_in_at text not null, checked_out_at text);
create table if not exists shelter_reports(
  id integer primary key autoincrement, shelter_id text not null references shelters(id), user_id text not null, kind text not null, note text, created_at text not null);
create table if not exists homes(
  id text primary key, owner_id text not null, label text not null, area text, lat real not null, lon real not null,
  evacuated integer not null default 0, created_at text not null);
create table if not exists patrol_checkins(
  id integer primary key autoincrement, home_id text not null references homes(id), volunteer_id text not null, lat real not null, lon real not null,
  distance_m real not null, geo_ok integer not null, status text not null, note text, created_at text not null);
create table if not exists reports(
  id text primary key, user_id text not null, lat real not null, lon real not null, taken_at text not null, description text,
  image_hash text, image_name text, cnn_p_flood real, cnn_verdict text, score real, verdict text not null, evidence text,
  overridden_by text, created_at text not null);
create table if not exists evac_plans(
  id text primary key, user_id text not null, household text not null, plan text not null, created_at text not null);
create table if not exists live_calls(id integer primary key autoincrement, ok integer not null, seconds real, what text, created_at text not null);
create table if not exists test_runs(id integer primary key autoincrement, kind text not null, result text not null, created_at text not null);
create table if not exists push_tokens(token text primary key, user_id text not null, platform text, created_at text not null);
create table if not exists tile_overrides(tile_id text primary key, verdict text not null, p_flood real, by_user text, created_at text not null);
create table if not exists sessions(token_hash text primary key, user_id text not null, created_at text not null, expires_at text not null);
create table if not exists iot_devices(
  id text primary key, name text not null, kind text not null, unit text not null default '', city_id text, shelter_id text, lat real not null, lon real not null,
  key_hash text not null, warn real, danger real, active integer not null default 1, last_seen text, last_value real, status text not null default 'no data',
  created_by text, created_at text not null);
create table if not exists iot_readings(id integer primary key autoincrement, device_id text not null, value real not null, ts text not null);
create index if not exists iot_readings_dev_ts on iot_readings(device_id, ts);
create table if not exists custom_cities(
  id text primary key, name text not null, province text, lat real not null, lon real not null, factors text not null, level text not null default 'Medium',
  owner_id text, estimated_from text, active integer not null default 1, created_by text, created_at text not null);
"""


# ---- passwords and sessions (no external auth service needed) ---------------------------------------
import hashlib
import hmac

DEMO_PASSWORD = os.environ.get("DEMO_PASSWORD", "Flood@123")
SESSION_DAYS = 30


def hash_password(password: str, salt: Optional[str] = None) -> tuple:
    salt = salt or secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000).hex()
    return h, salt


def check_password(user: Dict, password: str) -> bool:
    if not user.get("pw_hash") or not user.get("pw_salt"):
        return False
    h, _ = hash_password(password, user["pw_salt"])
    return hmac.compare_digest(h, user["pw_hash"])


def _th(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_session(user_id: str, ua: str = "") -> str:
    token = secrets.token_urlsafe(32)
    run("insert into sessions(token_hash,user_id,created_at,expires_at,ua,last_seen) values(?,?,?,?,?,?)",
        (_th(token), user_id, now(), (datetime.now(timezone.utc) + timedelta(days=SESSION_DAYS)).isoformat(timespec="seconds"), ua[:160], now()))
    run("delete from sessions where expires_at < ?", (now(),))
    return token


def session_user(token: str) -> Optional[Dict[str, Any]]:
    return one("select u.* from sessions s join users u on u.id=s.user_id where s.token_hash=? and s.expires_at>? and u.active=1", (_th(token), now()))


def end_session(token: str) -> None:
    run("delete from sessions where token_hash=?", (_th(token),))


def ensure_demo_passwords() -> None:
    """Seeded demo accounts (ids u-...) get one shared demo password so you can sign in as each role."""
    for u in q("select id from users where id like 'u-%' and pw_hash is null"):
        h, salt = hash_password(DEMO_PASSWORD)
        run("update users set pw_hash=?, pw_salt=? where id=?", (h, salt, u["id"]))


def ensure_admin_from_env() -> None:
    """Production: ADMIN_EMAIL + ADMIN_PASSWORD (+ ADMIN_NAME) create the first admin account on start-up."""
    email, pw = os.environ.get("ADMIN_EMAIL", "").strip().lower(), os.environ.get("ADMIN_PASSWORD", "")
    if not email or len(pw) < 8:
        return
    h, salt = hash_password(pw)
    u = one("select id from users where lower(email)=?", (email,))
    if u:
        run("update users set role='admin', active=1, pw_hash=?, pw_salt=? where id=?", (h, salt, u["id"]))
    else:
        run("insert into users(id,name,email,role,lang,created_at,pw_hash,pw_salt) values(?,?,?,?,?,?,?,?)",
            ("u-" + secrets.token_hex(4), os.environ.get("ADMIN_NAME", "Administrator"), email, "admin", "en", now(), h, salt))


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def conn() -> sqlite3.Connection:
    global _conn
    with _lock:
        if _conn is None:
            DB_PATH.parent.mkdir(parents=True, exist_ok=True)
            _conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
            _conn.row_factory = sqlite3.Row
            _conn.execute("pragma foreign_keys=on")
            _conn.execute("pragma busy_timeout=5000")
            _conn.execute("pragma journal_mode=wal")
            _conn.executescript(SCHEMA)
            cols = {r[1] for r in _conn.execute("pragma table_info(users)")}          # older databases: add the password columns
            for c in ("pw_hash", "pw_salt", "phone", "avatar", "area_note"):
                if c not in cols:
                    _conn.execute(f"alter table users add column {c} text")
            scols = {r[1] for r in _conn.execute("pragma table_info(sessions)")}
            for c in ("ua", "last_seen"):
                if c not in scols:
                    _conn.execute(f"alter table sessions add column {c} text")
            _conn.execute("create unique index if not exists users_email_uq on users(lower(email)) where email is not null")
            _conn.commit()
        return _conn


def q(sql: str, args: Iterable = ()) -> List[Dict[str, Any]]:
    with _lock:
        return [dict(r) for r in conn().execute(sql, tuple(args)).fetchall()]


def one(sql: str, args: Iterable = ()) -> Optional[Dict[str, Any]]:
    r = q(sql, args)
    return r[0] if r else None


def run(sql: str, args: Iterable = ()) -> int:
    global WRITES
    with _lock:
        c = conn().execute(sql, tuple(args))
        conn().commit()
        WRITES += 1
        return c.lastrowid or 0


def log(actor: Optional[Dict], action: str, entity: str = "", entity_id: str = "", details: Optional[Dict] = None) -> None:
    run("insert into activity_log(actor,role,action,entity,entity_id,details,created_at) values(?,?,?,?,?,?,?)",
        (actor["name"] if actor else "system", actor["role"] if actor else "system", action, entity, entity_id, json.dumps(details or {}, ensure_ascii=False), now()))
    mirror("activity_log", {"actor": actor["name"] if actor else "system", "role": actor["role"] if actor else "system", "action": action,
                           "entity": entity, "entity_id": entity_id, "details": details or {}})


# ---- optional mirror to Supabase (PostgREST). Best effort, never raises. -----------------------
def mirror(table: str, row: Dict, upsert: bool = False) -> None:
    url, key = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not url or not key:
        return

    def go() -> None:
        try:
            req = urllib.request.Request(f"{url}/rest/v1/ops_{table}", data=json.dumps(row, default=str).encode(), method="POST",
                                         headers={"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                                  "Prefer": "resolution=merge-duplicates" if upsert else "return=minimal"})
            urllib.request.urlopen(req, timeout=5).read()
        except Exception:
            pass
    threading.Thread(target=go, daemon=True).start()


# ---- settings ---------------------------------------------------------------------------------
DEFAULT_SETTINGS = {"agent_min_level": "High", "banner_ttl_hours": 24, "use_llm_wording": False, "report_fresh_hours": 24,
                    "report_stale_hours": 72, "patrol_max_distance_m": 150, "rain_escalation_mm": 60}


def get_setting(key: str) -> Any:
    r = one("select value from settings where key=?", (key,))
    return json.loads(r["value"]) if r else DEFAULT_SETTINGS.get(key)


def set_setting(key: str, value: Any) -> None:
    run("insert into settings(key,value) values(?,?) on conflict(key) do update set value=excluded.value", (key, json.dumps(value)))


# ---- seeding ------------------------------------------------------------------------------------
DEMO_USERS = [
    ("u-ayesha", "Ayesha Khan", "ayesha@example.com", "citizen", "sukkur", "en", 0),
    ("u-imran", "Imran Shah", "imran@example.com", "citizen", "sukkur", "ur", 0),
    ("u-bilal", "Bilal Ahmed", "bilal@example.com", "volunteer", "sukkur", "en", 1),
    ("u-sana", "Sana Malik", "sana@example.com", "volunteer", "sukkur", "en", 0),
    ("u-farhan", "Capt. Farhan Ali (District Officer)", "farhan@example.com", "officer", "sukkur", "en", 0),
    ("u-nida", "Nida Raza (Analyst)", "nida@example.com", "analyst", "multan", "en", 0),
    ("u-asjid", "Asjid Siddique (Admin)", "asjid@example.com", "admin", "sukkur", "en", 0),
]


def seed(force: bool = False) -> None:
    import twin  # local import: needs numpy
    if os.environ.get("SEED_DEMO", "1") == "0" and not force:
        for k, v in DEFAULT_SETTINGS.items():      # production: no demo users or shelters, only default settings
            if one("select 1 x from settings where key=?", (k,)) is None:
                set_setting(k, v)
        return
    if force:
        for t in ("deliveries", "gate_attempts", "activity_log", "alert_drafts", "shelter_checkins", "shelter_reports", "patrol_checkins",
                  "homes", "reports", "evac_plans", "live_calls", "test_runs", "tile_overrides", "push_tokens", "shelters", "sessions", "custom_cities", "iot_readings", "iot_devices", "users", "settings"):
            run(f"delete from {t}")
    if one("select 1 x from users limit 1"):
        return
    t = now()
    for u in DEMO_USERS:
        run("insert into users(id,name,email,role,city_id,lang,volunteer_verified,created_at) values(?,?,?,?,?,?,?,?)", (*u, t))
    spots = twin.safe_high_ground(8)
    names = [("Govt Girls High School, Rohri Road", 400, 1, 1, 1, 0), ("Municipal Community Hall", 250, 0, 0, 1, 0),
             ("Sukkur Barrage Relief Camp", 600, 1, 1, 1, 1), ("District Sports Complex", 500, 1, 0, 1, 0),
             ("Al-Falah Madrasa Hall", 180, 0, 1, 0, 0), ("Agricultural Extension Centre", 300, 0, 0, 1, 1),
             ("Cadet College Annex", 350, 1, 1, 1, 0), ("Union Council Shelter 7", 150, 0, 0, 0, 1)]
    for i, ((lat, lon), (nm, cap, med, wc, acc, lv)) in enumerate(zip(spots, names)):
        occ = int(cap * [0.12, 0.35, 0.55, 0.05, 0.9, 0.2, 0.0, 0.4][i])
        cond = "full" if occ >= cap * 0.9 else "limited" if occ >= cap * 0.7 else "open"
        run("insert into shelters(id,name,lat,lon,capacity,occupancy,food_ok,water_ok,medical,women_children,accessible,livestock,condition,verified,verified_by,verified_at,contact,token,updated_at)"
            " values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"sh-{i + 1}", nm, lat, lon, cap, occ, 1, 1 if i != 4 else 0, med, wc, acc, lv, cond, 1 if i not in (4, 7) else 0,
             "u-farhan" if i not in (4, 7) else None, t if i not in (4, 7) else None, f"0300-55501{i:02d}", secrets.token_urlsafe(9), t))
    # one flood-exposed site near the river (planner must skip it; officers can see why it is not verified)
    run("insert into shelters(id,name,lat,lon,capacity,occupancy,medical,women_children,accessible,condition,verified,contact,token,note,updated_at)"
        " values('sh-9','Riverside Community Centre',27.7140,68.8402,200,0,0,1,1,'open',0,'0300-5550199',?,'Low-lying: floods in most scenarios. Not verified.',?)", (secrets.token_urlsafe(9), t))
    run("insert into homes(id,owner_id,label,area,lat,lon,evacuated,created_at) values('h-1','u-ayesha','Ayesha family home','Shikarpur Road, Sukkur',27.7061,68.8602,0,?)", (t,))
    run("insert into homes(id,owner_id,label,area,lat,lon,evacuated,created_at) values('h-2','u-imran','Imran family home','Barrage Colony, Sukkur',27.6911,68.8805,1,?)", (t,))
    for k, v in DEFAULT_SETTINGS.items():
        set_setting(k, v)
    ensure_demo_passwords()
    log(None, "seed_demo_data", "system", "", {"users": len(DEMO_USERS), "shelters": 9})
