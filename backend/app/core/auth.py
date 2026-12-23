"""Who is calling? Reads the sign-in token (or the demo header), and checks roles."""
from __future__ import annotations

import json
import os
import urllib.request
from typing import Any, Dict, Optional

from fastapi import HTTPException, Request

from crypto_fields import encrypt
from app.db import database as db


# Demo personas (X-User-Id header) are for local demos only. In production set DEMO_AUTH=0 so the header is ignored
# and only verified Supabase tokens identify a user.
DEMO_AUTH = os.environ.get("DEMO_AUTH", "0") == "1"       # X-User-Id impersonation is OFF unless you opt in (tests / local demo only)


def get_actor(request: Request) -> Optional[Dict]:
    """Demo mode: X-User-Id header picks a seeded persona. Supabase mode: a bearer token is verified with Supabase Auth
    and the role is read from public.profiles."""
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        u = db.session_user(auth[7:])                       # FloodSense's own login (accounts.py)
        if u:
            return u
        if os.environ.get("SUPABASE_URL") and os.environ.get("SUPABASE_SERVICE_ROLE_KEY"):
            u = _supabase_user(auth[7:])
            if u:
                return u
    uid = request.headers.get("x-user-id")
    if uid and DEMO_AUTH:
        u = db.one("select * from users where id=? and active=1", (uid,))
        if u:
            return u
    return None


def _supabase_user(token: str) -> Optional[Dict]:
    base, key = os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    try:
        def get(url: str, bearer: str) -> Any:
            r = urllib.request.Request(url, headers={"apikey": key, "Authorization": f"Bearer {bearer}"})
            return json.loads(urllib.request.urlopen(r, timeout=5).read())
        au = get(f"{base}/auth/v1/user", token)
        prof = get(f"{base}/rest/v1/profiles?id=eq.{au['id']}&select=full_name,role,is_active,preferred_city_id,locale", key)
        if not prof or not prof[0].get("is_active", True):
            return None
        p = prof[0]
        role = {"user": "citizen"}.get(p["role"], p["role"])
        if not db.one("select 1 x from users where id=?", (au["id"],)):
            db.run("insert into users(id,name,email,role,city_id,lang,created_at) values(?,?,?,?,?,?,?)",
                   (au["id"], encrypt(p.get("full_name") or au.get("email")), au.get("email"), role, p.get("preferred_city_id"), p.get("locale") or "en", db.now()))
        else:
            db.run("update users set role=?, name=coalesce(?,name) where id=?", (role, encrypt(p.get("full_name") or None), au["id"]))
        return db.one("select * from users where id=?", (au["id"],))
    except Exception:
        return None


def need(actor: Optional[Dict], *roles: str) -> Dict:
    if not actor:
        raise HTTPException(401, "Please sign in to use this feature.")
    if roles and actor["role"] not in roles:
        raise HTTPException(403, f"Your role ({actor['role']}) cannot do this. Needed: {', '.join(roles)}.")
    return actor


STAFF = ("officer", "analyst", "admin")


def row_user(u: Dict) -> Dict:
    d = {k: u[k] for k in ("id", "name", "email", "role", "city_id", "lang", "volunteer_verified", "active", "alerts_on")}
    d.update({k: u.get(k) for k in ("phone", "avatar", "area_note")})
    return d


