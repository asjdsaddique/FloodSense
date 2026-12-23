"""Accounts, place search, saved cities and admin control (shelters + cities).

* Sign-up / sign-in with e-mail + password. Sessions are random tokens (only their SHA-256 is stored) sent as
  `Authorization: Bearer <token>`. No external auth service is needed.
* Guests may look at everything read-only. Saving anything (home city, watchlist, homes, reports, plans) needs an account.
* Place search: built-in Pakistan place list + Open-Meteo geocoding when internet is available.
* Cities: the 14 presets in cities.py plus rows in `custom_cities` (global ones added by an admin, private ones saved by a user).
  A new city has no survey data, so its 20 factor scores are copied from the NEAREST preset city and labelled as estimated.
  The admin can then edit every factor.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import secrets
import time
from collections import defaultdict
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

import crypto_fields
from app.services import supa_auth
from app.services import gazetteer
from app.db import database as db
from app.domain.cities import CITIES, FACTORS
from app.services.history_store import read_history
from app.core.auth import STAFF, get_actor, need, row_user

router = APIRouter()
CITY_VERSION = [0]          # bumped on every city change so cached rankings refresh
FACTOR_KEYS = [f[0] for f in FACTORS]
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# =============================================================================== sign up / sign in
_attempts: Dict[str, List[float]] = defaultdict(list)


def _ip(request: Request) -> str:
    """Caller address. Behind Render/Vercel proxies every request comes from the proxy, so use the first X-Forwarded-For hop."""
    xf = request.headers.get("x-forwarded-for", "")
    return xf.split(",")[0].strip() if xf else (request.client.host if request.client else "?")


def _throttle(key: str, limit: int = 8, window: float = 300.0) -> None:
    now = time.time()
    _attempts[key] = [t for t in _attempts[key] if now - t < window]
    if len(_attempts[key]) >= limit:
        raise HTTPException(429, "Too many attempts. Please wait a few minutes and try again.")
    _attempts[key].append(now)


class RegisterIn(BaseModel):
    name: str = Field(..., min_length=2, max_length=60)
    email: str = Field(..., max_length=120)
    password: str = Field(..., min_length=8, max_length=100)
    city_id: Optional[str] = None
    lang: str = Field("en", pattern="^(en|ur)$")


class LoginIn(BaseModel):
    email: str
    password: str


def _session_out(u: Dict, request: Optional[Request] = None) -> Dict:
    ua = request.headers.get("user-agent", "") if request else ""
    return {"token": db.new_session(u["id"], ua), "user": row_user(u)}


@router.post("/api/auth/register")
def register(body: RegisterIn, request: Request):
    if supa_auth.enabled():
        raise HTTPException(410, "Please create your account from the sign-up page (we verify your e-mail first).")
    _throttle("reg:" + _ip(request), limit=10)
    email = body.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(422, "Please enter a valid e-mail address.")
    if db.one("select 1 x from users where lower(email)=?", (email,)):
        raise HTTPException(409, "An account with this e-mail already exists. Please sign in.")
    uid = "u-" + secrets.token_hex(5)
    h, salt = db.hash_password(body.password)
    db.run("insert into users(id,name,email,role,city_id,lang,created_at,pw_hash,pw_salt) values(?,?,?,?,?,?,?,?,?)",
           (uid, crypto_fields.encrypt(body.name.strip()), email, "citizen", body.city_id, body.lang, db.now(), h, salt))
    db.log({"name": body.name.strip(), "role": "citizen"}, "account_created", "user", uid)
    return _session_out(db.one("select * from users where id=?", (uid,)), request)


@router.post("/api/auth/login")
def login(body: LoginIn, request: Request):
    email = body.email.strip().lower()
    _throttle(f"login:{email}:{_ip(request)}")
    u = db.one("select * from users where lower(email)=?", (email,))
    if u and db.check_password(u, body.password):
        # move this account to Supabase Auth. If that fails, keep the old hash so nobody is locked out.
        if supa_auth.enabled() and not db.is_demo(u) and supa_auth.set_password(email, body.password):
            _forget_hash(u["id"])
    elif supa_auth.enabled() and EMAIL_RE.match(email) and supa_auth.password_ok(email, body.password):
        if u:
            _forget_hash(u["id"])
        else:
            u = _create_user(email, email.split("@")[0], "account_created")
    else:
        raise HTTPException(401, "Wrong e-mail or password.")
    if not u["active"]:
        raise HTTPException(403, "This account has been disabled. Contact an administrator.")
    _attempts.pop(f"login:{email}:{_ip(request)}", None)
    return _session_out(u, request)


def _forget_hash(uid: str) -> None:
    db.run("update users set pw_hash=null, pw_salt=null where id=?", (uid,))


def _create_user(email: str, name: str, event: str) -> Dict:
    uid = "u-" + secrets.token_hex(5)
    name = name[:60]
    db.run("insert into users(id,name,email,role,lang,created_at) values(?,?,?,?,?,?)", (uid, crypto_fields.encrypt(name), email, "citizen", "en", db.now()))
    db.log({"name": name, "role": "citizen"}, event, "user", uid)
    return db.one("select * from users where id=?", (uid,))


def _verify_password(u: Dict, password: str) -> bool:
    return db.check_password(u, password) or (supa_auth.enabled() and supa_auth.password_ok(u["email"], password))


def _store_password(u: Dict, password: str) -> None:
    if supa_auth.enabled() and not db.is_demo(u):
        if not supa_auth.set_password(u["email"], password):
            raise HTTPException(502, "The password could not be saved. Please try again.")
        _forget_hash(u["id"])
    else:
        h, salt = db.hash_password(password)
        db.run("update users set pw_hash=?, pw_salt=? where id=?", (h, salt, u["id"]))


@router.get("/api/auth/config")
def auth_config():
    return {"email_first": supa_auth.enabled()}


class GoogleIn(BaseModel):
    access_token: str = Field(..., min_length=20, max_length=4000)


def _supabase_identity(token: str) -> Dict:
    """Ask Supabase Auth who owns this access token (proves the Google sign-in really happened)."""
    import urllib.request
    base = os.environ.get("SUPABASE_URL", "").rstrip("/")
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or os.environ.get("SUPABASE_ANON_KEY") or os.environ.get("NEXT_PUBLIC_SUPABASE_ANON_KEY", "")
    if not base or not key:
        raise HTTPException(503, "Google sign-in is not set up on the server. Add SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY to the Railway variables.")
    try:
        r = urllib.request.Request(f"{base}/auth/v1/user", headers={"apikey": key, "Authorization": f"Bearer {token}"})
        return json.loads(urllib.request.urlopen(r, timeout=8).read())
    except Exception as e:
        logging.getLogger("floodsense").warning("google sign-in: Supabase refused the token (%s). Check SUPABASE_URL is the same project as the website and SUPABASE_SERVICE_ROLE_KEY is its service_role key", type(e).__name__ + (f" HTTP {e.code}" if hasattr(e, "code") else ""))
        raise HTTPException(401, "Google sign-in could not be verified. Please try again.")


@router.post("/api/auth/google")
def google_login(body: GoogleIn, request: Request):
    """Sign in (or create the account) with the Supabase session you got after 'Continue with Google'."""
    _throttle("google:" + _ip(request), limit=20)
    au = _supabase_identity(body.access_token)
    email = (au.get("email") or "").strip().lower()
    meta = dict(au.get("user_metadata") or {})
    for ident in au.get("identities") or []:                              # the picture can also sit in the Google identity record
        idd = ident.get("identity_data") or {}
        meta.setdefault("avatar_url", idd.get("avatar_url") or idd.get("picture"))
    if not (meta.get("avatar_url") or meta.get("picture")):
        logging.getLogger("floodsense").info("google sign-in for %s: Google sent no profile picture", email.split("@")[-1])
    if not email or not EMAIL_RE.match(email) or not (au.get("email_confirmed_at") or au.get("confirmed_at")):
        raise HTTPException(401, "This e-mail address is not verified.")
    u = db.one("select * from users where lower(email)=?", (email,))
    if not u:
        name = meta.get("full_name") or meta.get("name") or email.split("@")[0]
        u = _create_user(email, name, "account_created_google" if (au.get("app_metadata") or {}).get("provider") == "google" else "account_created")
        pic = meta.get("avatar_url") or meta.get("picture")
        if pic:
            try:
                db.run("update users set avatar=? where id=?", (pic[:300], u["id"]))
                u = db.one("select * from users where id=?", (u["id"],))
            except Exception:
                pass
    elif not u["active"]:
        raise HTTPException(403, "This account has been disabled. Contact an administrator.")
    else:
        pic = meta.get("avatar_url") or meta.get("picture")
        cur = u.get("avatar") or ""
        if pic and (not cur or cur.startswith("#") or cur.startswith("https://")) and cur != pic[:300]:
            try:
                db.run("update users set avatar=? where id=?", (pic[:300], u["id"]))
                u = db.one("select * from users where id=?", (u["id"],))
            except Exception:
                pass
    return _session_out(u, request)


@router.post("/api/auth/password-set")
def password_set(body: GoogleIn, request: Request):
    """Called after the website has set a new password in Supabase (sign-up or forgot password)."""
    if not supa_auth.enabled():
        raise HTTPException(404, "Not available")
    out = google_login(body, request)                    # verifies the token and finds or creates the account
    uid = out["user"]["id"]
    _forget_hash(uid)                                    # the old password must stop working
    db.run("delete from sessions where user_id=?", (uid,))
    return _session_out(db.one("select * from users where id=?", (uid,)), request)


@router.post("/api/auth/logout")
def logout(request: Request):
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        db.end_session(auth[7:])
    return {"ok": True}


class PasswordIn(BaseModel):
    current: str
    new: str = Field(..., min_length=8, max_length=100)


@router.post("/api/auth/password")
def change_password(body: PasswordIn, actor=Depends(get_actor)):
    a = need(actor)
    u = db.one("select * from users where id=?", (a["id"],))
    if not _verify_password(u, body.current):
        raise HTTPException(403, "Your current password is wrong.")
    _store_password(u, body.new)
    return {"ok": True}


class ProfileIn(BaseModel):
    name: Optional[str] = Field(None, min_length=2, max_length=60)
    phone: Optional[str] = Field(None, max_length=20)
    avatar: Optional[str] = Field(None, max_length=90000)   # "#rrggbb" colour, https picture link, or a small uploaded photo (data URL)
    area_note: Optional[str] = Field(None, max_length=200)


@router.patch("/api/auth/profile")
def patch_profile(body: ProfileIn, actor=Depends(get_actor)):
    a = need(actor)
    if body.phone is not None and body.phone and not re.fullmatch(r"\+?[0-9][0-9 \-]{6,18}", body.phone.strip()):
        raise HTTPException(422, "Phone number looks wrong. Example: 0300-1234567")
    vals = {k: (v.strip() if isinstance(v, str) else v) for k, v in body.model_dump(exclude_none=True).items()}
    av = vals.get("avatar")
    if av is not None and av != "" and not (re.fullmatch(r"#[0-9a-fA-F]{6}", av) or (av.startswith("https://") and len(av) <= 400)
                                           or (re.match(r"data:image/(jpeg|png|webp);base64,[A-Za-z0-9+/=]+$", av) and len(av) <= 70000)):
        raise HTTPException(422, "Profile photo must be a JPG, PNG or WEBP under about 50 KB.")
    for k in ("name", "phone", "area_note"):
        if k in vals:
            vals[k] = crypto_fields.encrypt(vals[k])
    if vals:
        db.run(f"update users set {', '.join(k + '=?' for k in vals)} where id=?", (*vals.values(), a["id"]))
    return row_user(db.one("select * from users where id=?", (a["id"],)))


class EmailIn(BaseModel):
    email: str = Field(..., max_length=120)
    password: str


@router.post("/api/auth/email")
def change_email(body: EmailIn, actor=Depends(get_actor)):
    a = need(actor)
    u = db.one("select * from users where id=?", (a["id"],))
    if not _verify_password(u, body.password):
        raise HTTPException(403, "Your password is wrong.")
    email = body.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(422, "Please enter a valid e-mail address.")
    if db.one("select 1 x from users where lower(email)=? and id<>?", (email, a["id"])):
        raise HTTPException(409, "That e-mail is already used by another account.")
    if supa_auth.enabled() and not db.is_demo(u) and not u.get("pw_hash") and not supa_auth.change_email(u["email"], email):
        raise HTTPException(502, "The e-mail could not be changed. Please try again.")
    db.run("update users set email=? where id=?", (email, a["id"]))
    return row_user(db.one("select * from users where id=?", (a["id"],)))


def _device(ua: str) -> str:
    u = ua.lower()
    os_ = "Android" if "android" in u else "iPhone/iPad" if ("iphone" in u or "ipad" in u) else "Windows" if "windows" in u else "Mac" if "mac os" in u else "Linux" if "linux" in u else "Unknown device"
    br = "Edge" if "edg/" in u else "Chrome" if "chrome" in u else "Firefox" if "firefox" in u else "Safari" if "safari" in u else "Browser"
    return f"{br} on {os_}"


@router.get("/api/auth/sessions")
def my_sessions(request: Request, actor=Depends(get_actor)):
    a = need(actor)
    cur = request.headers.get("authorization", "")[7:]
    cur_h = db._th(cur) if cur else ""
    rows = db.q("select token_hash,created_at,last_seen,ua from sessions where user_id=? and expires_at>? order by created_at desc", (a["id"], db.now()))
    return [{"id": r["token_hash"][:16], "device": _device(r["ua"] or ""), "created_at": r["created_at"], "current": r["token_hash"] == cur_h} for r in rows]


@router.post("/api/auth/sessions/sign-out-others")
def sign_out_others(request: Request, actor=Depends(get_actor)):
    a = need(actor)
    cur = request.headers.get("authorization", "")[7:]
    db.run("delete from sessions where user_id=? and token_hash<>?", (a["id"], db._th(cur)))
    return {"ok": True}


class DeleteIn(BaseModel):
    password: str


@router.post("/api/auth/delete-account")
def delete_account(body: DeleteIn, actor=Depends(get_actor)):
    a = need(actor)
    u = db.one("select * from users where id=?", (a["id"],))
    if not _verify_password(u, body.password):
        raise HTTPException(403, "Your password is wrong.")
    if u["role"] == "admin" and db.one("select count(*) n from users where role='admin' and active=1")["n"] <= 1:
        raise HTTPException(409, "You are the only admin. Make another admin first.")
    if supa_auth.enabled() and not db.is_demo(u) and not supa_auth.delete_user(u["email"]):
        raise HTTPException(502, "The account could not be deleted. Please try again.")
    db.run("delete from sessions where user_id=?", (a["id"],))
    db.run("update custom_cities set active=0 where owner_id=?", (a["id"],))
    db.run("update users set active=0, email=?, name='Deleted user', phone=null, area_note=null, pw_hash=null, pw_salt=null where id=?", (f"deleted-{a['id']}@removed.invalid", a["id"]))
    db.log(a, "account_deleted", "user", a["id"])
    return {"ok": True}


@router.get("/api/auth/export")
def export_my_data(actor=Depends(get_actor)):
    a = need(actor)
    return {"profile": row_user(db.one("select * from users where id=?", (a["id"],))),
            "saved_places": [public_city(_row_city(r)) for r in db.q("select * from custom_cities where owner_id=? and active=1", (a["id"],))],
            "predictions": [h for h in read_history() if h.get("user_id") == a["id"]]}


@router.get("/api/auth/demo-accounts")
def demo_accounts():
    """Shown on the sign-in page so each role can be tried. Empty in production (SEED_DEMO=0)."""
    import os
    if os.environ.get("DEMO_LOGINS", "1") == "0":
        return {"accounts": [], "password": None}
    rows = db.q("select name,email,role from users where id like 'u-%' and pw_hash is not null and email like '%@example.com' order by case role when 'admin' then 1 when 'officer' then 2 when 'analyst' then 3 when 'volunteer' then 4 else 5 end, name")
    order = ["admin", "officer", "analyst", "volunteer", "citizen"]
    rows.sort(key=lambda r: (order.index(r["role"]) if r["role"] in order else 9, r["name"]))
    return {"accounts": rows, "password": db.DEMO_PASSWORD if rows else None}


# =============================================================================== place search
def _haversine_km(a_lat: float, a_lon: float, b_lat: float, b_lon: float) -> float:
    p = math.pi / 180
    x = math.sin((b_lat - a_lat) * p / 2) ** 2 + math.cos(a_lat * p) * math.cos(b_lat * p) * math.sin((b_lon - a_lon) * p / 2) ** 2
    return 12742 * math.asin(math.sqrt(x))


_geo_cache: Dict[str, tuple] = {}


def _online_geocode(q: str) -> List[Dict]:
    import urllib.request
    key = q.lower()
    hit = _geo_cache.get(key)
    if hit and time.time() - hit[0] < 3600:
        return hit[1]
    url = "https://geocoding-api.open-meteo.com/v1/search?" + urllib.parse.urlencode({"name": q, "count": 8, "language": "en", "format": "json", "countryCode": "PK"})
    out: List[Dict] = []
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "FloodSense/1.0"})
        data = json.loads(urllib.request.urlopen(req, timeout=4).read().decode())
        for r in data.get("results", []) or []:
            if r.get("country_code") and r["country_code"] != "PK":
                continue
            out.append({"name": r["name"], "province": r.get("admin1") or "", "lat": round(r["latitude"], 4), "lon": round(r["longitude"], 4),
                        "detail": r.get("admin2") or "", "source": "open-meteo"})
    except Exception:
        pass
    _geo_cache[key] = (time.time(), out)
    return out


@router.get("/api/geocode")
def geocode(q: str):
    """Search a place in Pakistan by name. Built-in list first (instant, works offline), then Open-Meteo."""
    q = q.strip()
    if len(q) < 2:
        return []
    res = gazetteer.search(q)
    seen = {(r["name"].lower(), round(r["lat"], 1), round(r["lon"], 1)) for r in res}
    for r in _online_geocode(q):
        k = (r["name"].lower(), round(r["lat"], 1), round(r["lon"], 1))
        if k not in seen and not any(abs(r["lat"] - x["lat"]) < 0.06 and abs(r["lon"] - x["lon"]) < 0.06 for x in res):
            res.append(r)
            seen.add(k)
    return res[:10]


# =============================================================================== cities (presets + custom)
def nearest_preset(lat: float, lon: float) -> Dict:
    return min(CITIES, key=lambda c: _haversine_km(lat, lon, c["lat"], c["lon"]))


def _row_city(r: Dict) -> Dict:
    return {"id": r["id"], "name": r["name"], "province": r["province"] or "", "lat": r["lat"], "lon": r["lon"],
            "f": json.loads(r["factors"]), "level": r["level"], "custom": True, "owner_id": r["owner_id"], "estimated_from": r["estimated_from"]}


def all_cities(owner_id: Optional[str] = None, include_private: bool = True) -> List[Dict]:
    """Presets + global custom cities + (when owner_id is given) that user's own saved places."""
    rows = db.q("select * from custom_cities where active=1 and (owner_id is null or owner_id=?) order by name", (owner_id if include_private else None,))
    return list(CITIES) + [_row_city(r) for r in rows]


def find_city(city_id: str) -> Optional[Dict]:
    c = next((c for c in CITIES if c["id"] == city_id), None)
    if c:
        return c
    r = db.one("select * from custom_cities where id=? and active=1", (city_id,))
    return _row_city(r) if r else None


def public_city(c: Dict) -> Dict:
    d = {k: v for k, v in c.items() if k != "f"} | {"factors": c["f"], "monsoon_level": c["level"]}
    d.setdefault("custom", False)
    return d


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:30] or "place"


class CityIn(BaseModel):
    name: str = Field(..., min_length=2, max_length=60)
    province: Optional[str] = Field("", max_length=60)
    lat: float = Field(..., ge=23.0, le=38.0)
    lon: float = Field(..., ge=60.0, le=78.0)
    factors: Optional[Dict[str, float]] = None
    monsoon_level: Optional[str] = Field(None, pattern="^(Low|Medium|High)$")


def _make_city(body: CityIn, owner_id: Optional[str], by: Dict) -> Dict:
    near = nearest_preset(body.lat, body.lon)
    factors = dict(near["f"])
    if body.factors:
        for k, v in body.factors.items():
            if k not in FACTOR_KEYS:
                raise HTTPException(422, f"Unknown factor {k}")
            if not 0 <= float(v) <= 10:
                raise HTTPException(422, f"{k} must be between 0 and 10")
            factors[k] = float(v)
    if body.name.strip().startswith(crypto_fields.PREFIX):
        raise HTTPException(422, "Please choose another name.")
    dup = db.one("select id from custom_cities where active=1 and lower(name)=? and coalesce(owner_id,'')=?", (body.name.strip().lower(), owner_id or ""))
    if dup or any(c["name"].lower() == body.name.strip().lower() for c in CITIES):
        raise HTTPException(409, f"{body.name} is already in the list.")
    cid = f"c-{_slug(body.name)}-{secrets.token_hex(2)}"
    db.run("insert into custom_cities(id,name,province,lat,lon,factors,level,owner_id,estimated_from,created_by,created_at) values(?,?,?,?,?,?,?,?,?,?,?)",
           (cid, body.name.strip(), (body.province or "").strip(), body.lat, body.lon, json.dumps(factors), body.monsoon_level or near["level"], owner_id,
            near["name"] if not body.factors else None, by["id"], db.now()))
    CITY_VERSION[0] += 1
    return find_city(cid)  # type: ignore[return-value]


def _listed_city(body: CityIn, owner_id: str) -> Optional[Dict]:
    """A searched place that is already listed (built-in, shared or your own) is selected, not rejected.
    The same name far away is a different town: it gets its province added so both can exist."""
    name = body.name.strip().lower()
    same = [c for c in all_cities(owner_id) if c["name"].lower() == name]
    for c in same:
        if _haversine_km(body.lat, body.lon, c["lat"], c["lon"]) <= 60:
            return c
    if same:
        body.name = f"{body.name.strip()} ({(body.province or '').strip() or f'{body.lat:.1f}, {body.lon:.1f}'})"[:60]
        return next((c for c in all_cities(owner_id) if c["name"].lower() == body.name.lower()), None)
    return None


DEVICE_RE = re.compile(r"^[A-Za-z0-9_-]{12,64}$")


@router.get("/api/cities")
def cities(actor=Depends(get_actor), device: Optional[str] = None):
    """Presets + admin-added cities + your own saved places (signed in) or this device's saved places (guest)."""
    owner = actor["id"] if actor else ("g:" + device if device and DEVICE_RE.match(device) else None)
    return [public_city(c) for c in all_cities(owner)]


# ------------------------------------------------------------------ guest places (no account: the device id is the owner)
class GuestCityIn(CityIn):
    device_id: str = Field(..., min_length=12, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


@router.post("/api/guest/cities")
def guest_save_place(body: GuestCityIn, request: Request):
    """A guest searches a town and saves it on this device. When the guest signs in later the places move to the account."""
    _throttle("gcity:" + _ip(request), limit=20, window=3600)
    owner = "g:" + body.device_id
    listed = _listed_city(body, owner)
    if listed:
        return {"city": public_city(listed)}
    n = db.one("select count(*) n from custom_cities where owner_id=? and active=1", (owner,))["n"]
    existing = db.one("select id from custom_cities where owner_id=? and active=1 and abs(lat-?)<0.03 and abs(lon-?)<0.03", (owner, body.lat, body.lon))
    if not existing and n >= 3:
        raise HTTPException(409, "Guests can save up to 3 places. Remove one, or sign in to save up to 20.")
    c = find_city(existing["id"]) if existing else _make_city(body, owner, {"id": owner})
    return {"city": public_city(c)}


@router.get("/api/guest/cities")
def guest_places(device_id: str):
    if not DEVICE_RE.match(device_id):
        raise HTTPException(422, "Bad device id")
    return [public_city(_row_city(r)) for r in db.q("select * from custom_cities where owner_id=? and active=1 order by name", ("g:" + device_id,))]


@router.delete("/api/guest/cities/{cid}")
def guest_remove_place(cid: str, device_id: str):
    if not DEVICE_RE.match(device_id):
        raise HTTPException(422, "Bad device id")
    db.run("update custom_cities set active=0 where id=? and owner_id=?", (cid, "g:" + device_id))
    CITY_VERSION[0] += 1
    return {"ok": True}


@router.post("/api/my/cities")
def save_my_place(body: CityIn, actor=Depends(get_actor)):
    """A signed-in user saves a searched place. It becomes their home city, is restored every time they open the app and is private to them."""
    a = need(actor)
    c = _listed_city(body, a["id"])
    if not c:
        existing = db.one("select id from custom_cities where owner_id=? and active=1 and abs(lat-?)<0.03 and abs(lon-?)<0.03", (a["id"], body.lat, body.lon))
        if not existing and db.one("select count(*) n from custom_cities where owner_id=? and active=1", (a["id"],))["n"] >= 20:
            raise HTTPException(409, "You can save up to 20 places. Remove one first.")
        c = find_city(existing["id"]) if existing else _make_city(body, a["id"], a)
    db.run("update users set city_id=? where id=?", (c["id"], a["id"]))
    return {"city": public_city(c), "user": row_user(db.one("select * from users where id=?", (a["id"],)))}


@router.get("/api/my/cities")
def my_places(actor=Depends(get_actor)):
    a = need(actor)
    return [public_city(_row_city(r)) for r in db.q("select * from custom_cities where owner_id=? and active=1 order by name", (a["id"],))]


@router.delete("/api/my/cities/{cid}")
def delete_my_place(cid: str, actor=Depends(get_actor)):
    a = need(actor)
    db.run("update custom_cities set active=0 where id=? and owner_id=?", (cid, a["id"]))
    db.run("update users set city_id=null where id=? and city_id=?", (a["id"], cid))
    return {"ok": True}


# ---- admin: global cities ---------------------------------------------------------------------
@router.get("/api/admin/cities")
def admin_cities(actor=Depends(get_actor)):
    need(actor, *STAFF)
    rows = db.q("select c.*, u.name owner_name from custom_cities c left join users u on u.id=c.owner_id where c.active=1 order by c.owner_id is not null, c.name")
    return {"presets": [public_city(c) for c in CITIES],
            "custom": [public_city(_row_city(r)) | {"owner_name": r["owner_name"], "created_at": r["created_at"]} for r in rows],
            "factors": [{"key": f[0], "label": f[1], "group": f[2]} for f in FACTORS]}


@router.post("/api/admin/cities")
def admin_add_city(body: CityIn, actor=Depends(get_actor)):
    a = need(actor, "admin", "analyst")
    c = _make_city(body, None, a)
    db.log(a, "city_added", "city", c["id"], {"name": c["name"], "estimated_from": c.get("estimated_from")})
    return public_city(c)


class CityPatch(BaseModel):
    name: Optional[str] = Field(None, min_length=2, max_length=60)
    province: Optional[str] = Field(None, max_length=60)
    lat: Optional[float] = Field(None, ge=23.0, le=38.0)
    lon: Optional[float] = Field(None, ge=60.0, le=78.0)
    factors: Optional[Dict[str, float]] = None
    monsoon_level: Optional[str] = Field(None, pattern="^(Low|Medium|High)$")


@router.patch("/api/admin/cities/{cid}")
def admin_patch_city(cid: str, body: CityPatch, actor=Depends(get_actor)):
    a = need(actor, "admin", "analyst")
    r = db.one("select * from custom_cities where id=? and active=1", (cid,))
    if not r:
        raise HTTPException(404, "City not found (the 14 built-in presets cannot be edited).")
    vals: Dict[str, Any] = {}
    for k in ("name", "province", "lat", "lon"):
        v = getattr(body, k)
        if v is not None:
            vals[k] = v.strip() if isinstance(v, str) else v
    if body.monsoon_level:
        vals["level"] = body.monsoon_level
    if body.factors:
        f = json.loads(r["factors"])
        for k, v in body.factors.items():
            if k not in FACTOR_KEYS or not 0 <= float(v) <= 10:
                raise HTTPException(422, f"Bad factor {k}")
            f[k] = float(v)
        vals["factors"] = json.dumps(f)
        vals["estimated_from"] = None
    if vals:
        db.run(f"update custom_cities set {', '.join(k + '=?' for k in vals)} where id=?", (*vals.values(), cid))
        CITY_VERSION[0] += 1
        db.log(a, "city_updated", "city", cid, {k: v for k, v in vals.items() if k != "factors"})
    return public_city(find_city(cid))  # type: ignore[arg-type]


@router.delete("/api/admin/cities/{cid}")
def admin_delete_city(cid: str, actor=Depends(get_actor)):
    a = need(actor, "admin")
    r = db.one("select name from custom_cities where id=? and active=1", (cid,))
    if not r:
        raise HTTPException(404, "City not found")
    CITY_VERSION[0] += 1
    db.run("update custom_cities set active=0 where id=?", (cid,))
    db.run("update users set city_id=null where city_id=?", (cid,))
    db.log(a, "city_removed", "city", cid, {"name": r["name"]})
    return {"ok": True}


# =============================================================================== admin: shelters (full control)
class ShelterFull(BaseModel):
    name: str = Field(..., min_length=3, max_length=100)
    lat: float = Field(..., ge=23.0, le=38.0)
    lon: float = Field(..., ge=60.0, le=78.0)
    capacity: int = Field(..., ge=1, le=20000)
    occupancy: int = Field(0, ge=0)
    food_ok: bool = True
    water_ok: bool = True
    medical: bool = False
    women_children: bool = False
    accessible: bool = False
    livestock: bool = False
    condition: str = Field("open", pattern="^(open|limited|full|closed)$")
    verified: bool = False
    contact: Optional[str] = Field(None, max_length=40)
    note: Optional[str] = Field(None, max_length=300)


def _shelter_vals(b: ShelterFull) -> Dict[str, Any]:
    if b.occupancy > b.capacity:
        raise HTTPException(422, "Occupancy cannot be more than capacity.")
    return {"name": b.name.strip(), "lat": b.lat, "lon": b.lon, "capacity": b.capacity, "occupancy": b.occupancy, "food_ok": int(b.food_ok), "water_ok": int(b.water_ok),
            "medical": int(b.medical), "women_children": int(b.women_children), "accessible": int(b.accessible), "livestock": int(b.livestock),
            "condition": b.condition, "contact": b.contact or None, "note": b.note or None}


@router.post("/api/admin/shelters")
def admin_add_shelter(body: ShelterFull, actor=Depends(get_actor)):
    a = need(actor, "admin", "officer")
    v = _shelter_vals(body)
    sid = "sh-" + secrets.token_hex(3)
    ver = int(body.verified)
    db.run("insert into shelters(id,name,lat,lon,capacity,occupancy,food_ok,water_ok,medical,women_children,accessible,livestock,condition,verified,verified_by,verified_at,contact,note,token,updated_at)"
           " values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
           (sid, v["name"], v["lat"], v["lon"], v["capacity"], v["occupancy"], v["food_ok"], v["water_ok"], v["medical"], v["women_children"], v["accessible"], v["livestock"],
            v["condition"], ver, a["id"] if ver else None, db.now() if ver else None, v["contact"], v["note"], secrets.token_urlsafe(9), db.now()))
    db.log(a, "shelter_created", "shelter", sid, {"name": v["name"], "capacity": v["capacity"]})
    return {"id": sid}


@router.put("/api/admin/shelters/{sid}")
def admin_update_shelter(sid: str, body: ShelterFull, actor=Depends(get_actor)):
    a = need(actor, "admin", "officer")
    old = db.one("select * from shelters where id=?", (sid,))
    if not old:
        raise HTTPException(404, "Shelter not found")
    v = _shelter_vals(body)
    ver = int(body.verified)
    extra = {}
    if ver != old["verified"]:
        extra = {"verified": ver, "verified_by": a["id"] if ver else None, "verified_at": db.now() if ver else None}
    vals = {**v, **extra}
    db.run(f"update shelters set {', '.join(k + '=?' for k in vals)}, updated_at=? where id=?", (*vals.values(), db.now(), sid))
    db.log(a, "shelter_updated", "shelter", sid, {k: v2 for k, v2 in vals.items() if old.get(k) != v2})
    return {"ok": True}


@router.delete("/api/admin/shelters/{sid}")
def admin_delete_shelter(sid: str, actor=Depends(get_actor)):
    a = need(actor, "admin")
    s = db.one("select name from shelters where id=?", (sid,))
    if not s:
        raise HTTPException(404, "Shelter not found")
    for t in ("shelter_checkins", "shelter_reports"):
        db.run(f"delete from {t} where shelter_id=?", (sid,))
    db.run("delete from shelters where id=?", (sid,))
    db.log(a, "shelter_deleted", "shelter", sid, {"name": s["name"]})
    return {"ok": True}


@router.post("/api/admin/shelters/{sid}/reset-code")
def admin_new_checkin_code(sid: str, actor=Depends(get_actor)):
    a = need(actor, "admin", "officer")
    if not db.one("select 1 x from shelters where id=?", (sid,)):
        raise HTTPException(404, "Shelter not found")
    db.run("update shelters set token=? where id=?", (secrets.token_urlsafe(9), sid))
    db.log(a, "shelter_code_reset", "shelter", sid)
    return {"ok": True}


# =============================================================================== admin: create users, reset passwords
class AdminUserIn(BaseModel):
    name: str = Field(..., min_length=2, max_length=60)
    email: str = Field(..., max_length=120)
    password: str = Field(..., min_length=8, max_length=100)
    role: str = Field("citizen", pattern="^(citizen|volunteer|officer|analyst|admin)$")


@router.post("/api/admin/users")
def admin_create_user(body: AdminUserIn, actor=Depends(get_actor)):
    a = need(actor, "admin")
    email = body.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(422, "Please enter a valid e-mail address.")
    if db.one("select 1 x from users where lower(email)=?", (email,)):
        raise HTTPException(409, "An account with this e-mail already exists.")
    uid = "u-" + secrets.token_hex(5)
    h, salt = db.hash_password(body.password)
    db.run("insert into users(id,name,email,role,lang,created_at,pw_hash,pw_salt) values(?,?,?,?,?,?,?,?)", (uid, crypto_fields.encrypt(body.name.strip()), email, body.role, "en", db.now(), h, salt))
    db.log(a, "user_created", "user", uid, {"email": email, "role": body.role})
    return row_user(db.one("select * from users where id=?", (uid,)))


class ResetIn(BaseModel):
    password: str = Field(..., min_length=8, max_length=100)


@router.post("/api/admin/users/{uid}/password")
def admin_reset_password(uid: str, body: ResetIn, actor=Depends(get_actor)):
    a = need(actor, "admin")
    u = db.one("select * from users where id=?", (uid,))
    if not u:
        raise HTTPException(404, "User not found")
    _store_password(u, body.password)
    db.run("delete from sessions where user_id=?", (uid,))       # signs the user out everywhere
    db.log(a, "password_reset", "user", uid)
    return {"ok": True}
