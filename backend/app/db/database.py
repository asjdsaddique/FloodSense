"""Operations datastore: users, sessions, shelters, reports, alerts, settings.

PostgreSQL is the real database. Set DATABASE_URL (a Supabase "Session pooler" string, or any PostgreSQL) and the tables
are created automatically in a private schema called `ops`. When DATABASE_URL is empty the API falls back to a local
SQLite file (data/ops.db) so a new developer can start it with zero setup, and the tests run without a server.

The approval gate is enforced INSIDE the database: a trigger aborts any insert into `deliveries` whose draft is not
`approved`. Application bugs therefore cannot send an unapproved alert. (Same rule in both PostgreSQL and SQLite.)
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import urllib.request
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import crypto_fields
from app.services import supa_auth

DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
IS_PG = DATABASE_URL.startswith(("postgres://", "postgresql://"))
DIALECT = "postgresql" if IS_PG else "sqlite"
DB_PATH = Path(os.environ.get("OPS_DB_PATH", Path(__file__).resolve().parents[2] / "data" / "ops.db"))
_lock = threading.RLock()
_conn: Any = None
WRITES = 0   # bumped on every write; the SQLite backup thread uploads when it changes
SERIAL_TABLES = ("deliveries", "gate_attempts", "activity_log", "shelter_checkins", "shelter_reports", "patrol_checkins",
                 "live_calls", "test_runs")      # tables with an auto-numbered `id`

if IS_PG:
    import psycopg
    from psycopg.rows import dict_row
    IntegrityError = psycopg.IntegrityError
else:
    IntegrityError = sqlite3.IntegrityError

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
create table if not exists shelter_requests(
  id text primary key, shelter_id text not null references shelters(id), device_id text, user_id text, name text not null, phone text not null, email text,
  people integer not null, needs text, note text, status text not null default 'pending' check (status in ('pending','approved','rejected','arrived','released','cancelled')),
  places integer not null default 0, decided_by text, decided_at text, reason text, hold_until text, notified text, created_at text not null,
  staff_seen integer not null default 0, user_seen integer not null default 1, progress text, progress_at text);
create index if not exists idx_shreq_status on shelter_requests(status, created_at);
create index if not exists idx_shreq_device on shelter_requests(device_id);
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
create table if not exists report_photos(
  report_id text primary key, mime text not null, data blob not null, created_at text not null);
create table if not exists evac_plans(
  id text primary key, user_id text not null, household text not null, plan text not null, created_at text not null);
create table if not exists live_calls(id integer primary key autoincrement, ok integer not null, seconds real, what text, created_at text not null);
create table if not exists test_runs(id integer primary key autoincrement, kind text not null, result text not null, created_at text not null);
create table if not exists push_tokens(token text primary key, user_id text not null, platform text, created_at text not null);
create table if not exists tile_overrides(tile_id text primary key, verdict text not null, p_flood real, by_user text, created_at text not null);
create table if not exists sessions(token_hash text primary key, user_id text not null, created_at text not null, expires_at text not null);
create table if not exists devices(
  id text primary key, city_id text, push_id text, installed integer not null default 0, push_on integer not null default 0,
  user_id text, lang text not null default 'en', ua text, created_at text not null, last_seen text not null, converted_at text, ip text, visits integer not null default 1);
create index if not exists devices_city on devices(city_id);
create table if not exists broadcasts(
  id text primary key, city_id text, city_name text, severity text not null, title text not null, body text not null,
  sound text not null default 'siren', by_user text, push_sent integer not null default 0, email_sent integer not null default 0,
  inapp integer not null default 0, detail text, created_at text not null, expires_at text,
  seen integer not null default 0, cleared integer not null default 0, os_id text);
create table if not exists broadcast_seen(
  broadcast_id text not null, device_id text not null, seen_at text not null, primary key (broadcast_id, device_id));
create table if not exists custom_cities(
  id text primary key, name text not null, province text, lat real not null, lon real not null, factors text not null, level text not null default 'Medium',
  owner_id text, estimated_from text, active integer not null default 1, created_by text, created_at text not null);
"""

SQLITE_TRIGGER = """
create trigger if not exists gate_deliveries before insert on deliveries
when coalesce((select status from alert_drafts where id = new.draft_id),'missing') not in ('approved','sent')
begin select raise(abort, 'APPROVAL_GATE: draft is not approved'); end;
"""

PG_TRIGGER = """
create or replace function gate_deliveries_fn() returns trigger language plpgsql as $$
begin
  if coalesce((select status from alert_drafts where id = new.draft_id), 'missing') not in ('approved', 'sent') then
    raise exception 'APPROVAL_GATE: draft is not approved' using errcode = '23000';
  end if;
  return new;
end $$;
drop trigger if exists gate_deliveries on deliveries;
create trigger gate_deliveries before insert on deliveries for each row execute function gate_deliveries_fn();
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
    if password == DEMO_PASSWORD and not is_demo(user):      # the demo password is public: only demo accounts may use it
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


def is_demo(user: Dict) -> bool:
    return user.get("id") in {u[0] for u in DEMO_USERS}


def ensure_demo_passwords() -> None:
    """Seeded demo accounts (ids u-...) get one shared demo password so you can sign in as each role."""
    for u in q("select id from users where id like 'u-%' and pw_hash is null"):
        if not is_demo(u):                 # real accounts (Google, migrated) also have u- ids and no hash
            continue
        h, salt = hash_password(DEMO_PASSWORD)
        run("update users set pw_hash=?, pw_salt=? where id=?", (h, salt, u["id"]))


def ensure_admin_from_env() -> None:
    """Production: ADMIN_EMAIL + ADMIN_PASSWORD (+ ADMIN_NAME) create the first admin account on start-up."""
    email, pw = os.environ.get("ADMIN_EMAIL", "").strip().lower(), os.environ.get("ADMIN_PASSWORD", "")
    if not email or len(pw) < 8:
        return
    h, salt = hash_password(pw)
    u = one("select id, pw_hash from users where lower(email)=?", (email,))
    if u and supa_auth.enabled() and not u["pw_hash"]:       # password now lives in Supabase: do not bring the old one back
        run("update users set role='admin', active=1 where id=?", (u["id"],))
    elif u:
        run("update users set role='admin', active=1, pw_hash=?, pw_salt=? where id=?", (h, salt, u["id"]))
    else:
        run("insert into users(id,name,email,role,lang,created_at,pw_hash,pw_salt) values(?,?,?,?,?,?,?,?)",
            ("u-" + secrets.token_hex(4), crypto_fields.encrypt(os.environ.get("ADMIN_NAME", "Administrator")), email, "admin", "en", now(), h, salt))


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _pg_sql(sql: str, has_args: bool) -> str:
    """SQLite-style SQL -> PostgreSQL: ? becomes %s, and LIKE becomes case-insensitive like in SQLite."""
    sql = re.sub(r"\blike\b", "ilike", sql, flags=re.I)
    if has_args:
        sql = sql.replace("%", "%%").replace("?", "%s")
    return sql


def _pg_ddl(sql: str) -> str:
    sql = sql.replace("integer primary key autoincrement", "bigserial primary key").replace(" blob ", " bytea ")
    return re.sub(r"\breal\b", "double precision", sql)


def _connect_pg():
    c = psycopg.connect(DATABASE_URL, autocommit=True, row_factory=dict_row, prepare_threshold=None,
                        connect_timeout=15, options="-c search_path=ops,public")
    c.execute("create schema if not exists ops")
    c.execute("set search_path to ops, public")
    for stmt in [x.strip() for x in SCHEMA.split(";\n") if x.strip()]:
        c.execute(_pg_ddl(stmt))
    c.execute("alter table devices add column if not exists converted_at text")
    c.execute("alter table devices add column if not exists ip text")
    c.execute("alter table devices add column if not exists visits integer not null default 1")
    c.execute("alter table broadcasts add column if not exists seen integer not null default 0")
    c.execute("alter table broadcasts add column if not exists cleared integer not null default 0")
    c.execute("alter table broadcasts add column if not exists os_id text")
    for ddl in ("staff_seen integer not null default 0", "user_seen integer not null default 1", "progress text", "progress_at text"):
        c.execute(f"alter table shelter_requests add column if not exists {ddl}")
    c.execute("alter table users add column if not exists pw_hash text")
    for col in ("pw_salt", "phone", "avatar", "area_note"):
        c.execute(f"alter table users add column if not exists {col} text")
    for col in ("ua", "last_seen"):
        c.execute(f"alter table sessions add column if not exists {col} text")
    c.execute("create unique index if not exists users_email_uq on users(lower(email)) where email is not null")
    c.execute(PG_TRIGGER)
    return c


def _connect_sqlite() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("pragma foreign_keys=on")
    c.execute("pragma busy_timeout=5000")
    c.execute("pragma journal_mode=wal")
    c.executescript(SCHEMA + SQLITE_TRIGGER)
    cols = {r[1] for r in c.execute("pragma table_info(users)")}          # older databases: add the password columns
    for col in ("pw_hash", "pw_salt", "phone", "avatar", "area_note"):
        if col not in cols:
            c.execute(f"alter table users add column {col} text")
    dcols = {r[1] for r in c.execute("pragma table_info(devices)")}
    for col, ddl in (("converted_at", "text"), ("ip", "text"), ("visits", "integer not null default 1")):
        if col not in dcols:
            c.execute(f"alter table devices add column {col} {ddl}")
    rcols = {r[1] for r in c.execute("pragma table_info(shelter_requests)")}
    for col, ddl in (("staff_seen", "integer not null default 0"), ("user_seen", "integer not null default 1"), ("progress", "text"), ("progress_at", "text")):
        if col not in rcols:
            c.execute(f"alter table shelter_requests add column {col} {ddl}")
    bcols = {r[1] for r in c.execute("pragma table_info(broadcasts)")}
    for col, ddl in (("seen", "integer not null default 0"), ("cleared", "integer not null default 0"), ("os_id", "text")):
        if col not in bcols:
            c.execute(f"alter table broadcasts add column {col} {ddl}")
    scols = {r[1] for r in c.execute("pragma table_info(sessions)")}
    for col in ("ua", "last_seen"):
        if col not in scols:
            c.execute(f"alter table sessions add column {col} text")
    c.execute("create unique index if not exists users_email_uq on users(lower(email)) where email is not null")
    c.commit()
    return c


def conn():
    global _conn
    with _lock:
        if _conn is None:
            _conn = _connect_pg() if IS_PG else _connect_sqlite()
        return _conn


def _clean(row: Dict[str, Any]) -> Dict[str, Any]:
    """PostgreSQL returns SUM/AVG as Decimal; the rest of the code expects plain floats."""
    return {k: (float(v) if isinstance(v, Decimal) else v) for k, v in row.items()}


def _execute(sql: str, args: Iterable, want_rows: bool, want_id: bool = False):
    """One statement, with one automatic reconnect if the database connection dropped."""
    global _conn
    args = tuple(args)
    for attempt in (0, 1):
        try:
            c = conn()
            if IS_PG:
                text = _pg_sql(sql, bool(args))
                if want_id and re.match(r"\s*insert\s+into\s+(%s)\b" % "|".join(SERIAL_TABLES), text, re.I):
                    text += " returning id"
                cur = c.execute(text, args or None)
                if want_rows:
                    return [_clean(r) for r in cur.fetchall()]
                if cur.description:                      # an insert ... returning id
                    r = cur.fetchone()
                    return int(r["id"]) if r else 0
                return 0
            cur = c.execute(sql, args)
            if want_rows:
                return [dict(r) for r in cur.fetchall()]
            c.commit()
            return cur.lastrowid or 0
        except Exception as e:
            if IS_PG and attempt == 0 and isinstance(e, (psycopg.OperationalError, psycopg.InterfaceError)):
                try:
                    _conn.close()
                except Exception:
                    pass
                _conn = None                              # reconnect once (e.g. the host restarted the database)
                continue
            raise


# Columns (and aliases) that are filled from encrypted fields. Only these are decrypted when rows are read.
_SECRET_COLS = ("name", "phone", "note", "area_note", "needs", "household", "owner", "owner_name", "volunteer", "reporter", "user_name")


def _reveal(row: Dict[str, Any]) -> Dict[str, Any]:
    for k in _SECRET_COLS:
        v = row.get(k)
        if isinstance(v, str) and v.startswith(crypto_fields.PREFIX):
            try:
                row[k] = crypto_fields.decrypt(v)
            except Exception:                          # noqa: BLE001  wrong key or edited value: never show it as data
                logging.getLogger("floodsense").error("could not decrypt column %s", k)
                row[k] = ""
    return row


def q(sql: str, args: Iterable = ()) -> List[Dict[str, Any]]:
    with _lock:
        return [_reveal(r) for r in _execute(sql, args, True)]


def one(sql: str, args: Iterable = ()) -> Optional[Dict[str, Any]]:
    r = q(sql, args)
    return r[0] if r else None


def run(sql: str, args: Iterable = ()) -> int:
    global WRITES
    with _lock:
        out = _execute(sql, args, False, want_id=True)
        WRITES += 1
        return out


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
    if os.environ.get("SEED_DEMO", "1") == "0" and not force:
        for k, v in DEFAULT_SETTINGS.items():      # production: no demo users or shelters, only default settings
            if one("select 1 x from settings where key=?", (k,)) is None:
                set_setting(k, v)
        return
    if force:
        for t in ("deliveries", "gate_attempts", "activity_log", "alert_drafts", "shelter_checkins", "shelter_reports", "patrol_checkins",
                  "homes", "reports", "evac_plans", "live_calls", "test_runs", "tile_overrides", "push_tokens", "shelters", "sessions", "custom_cities", "users", "settings"):
            run(f"delete from {t}")
    if one("select 1 x from users limit 1"):
        return
    t = now()
    for u in DEMO_USERS:
        run("insert into users(id,name,email,role,city_id,lang,volunteer_verified,created_at) values(?,?,?,?,?,?,?,?)", (u[0], crypto_fields.encrypt(u[1]), *u[2:], t))
    spots = [(27.62268, 68.7775), (27.72216, 68.89925), (27.73798, 68.76228), (27.79451, 68.94999), (27.79451, 68.78257), (27.75833, 68.93984), (27.78772, 68.91701), (27.66337, 68.91701)]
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
