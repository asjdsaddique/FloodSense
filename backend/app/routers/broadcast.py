"""Guest-friendly alerts: count devices, then send one alert to everyone watching a city (push + e-mail + in-app popup).

* Every browser/phone (guest or signed in) registers itself as a *device* with the city it wants alerts for.
* An admin/officer sends a broadcast to one city (or all). Delivery:
    - in-app popup + alarm sound  : any open FloodSense page polls /api/broadcast/active (works for guests, needs no setup)
    - push (OneSignal)            : devices tagged with that city, guests included (needs ONESIGNAL_* on this server)
    - phone push (Firebase)       : signed-in users who registered a device token, if FIREBASE_* is set
    - e-mail                      : signed-in accounts of that city that have an address (guests have none), via Resend or SMTP
"""
from __future__ import annotations

import json
import os
import secrets
import threading
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.core.auth import STAFF, get_actor, need
from app.db import database as db
from app.routers import accounts
from app.services.push_fcm import fcm_configured, fcm_send

router = APIRouter()
SEV = ("info", "warning", "danger")
SOUNDS = ("siren", "bell", "beep", "none")


def _push_ready() -> bool:
    return bool(os.environ.get("ONESIGNAL_APP_ID") and os.environ.get("ONESIGNAL_REST_API_KEY"))


def _mail_kind() -> Optional[str]:
    return "resend" if os.environ.get("RESEND_API_KEY") else ("smtp" if os.environ.get("SMTP_HOST") else None)


def _channels() -> Dict:
    return {"onesignal": _push_ready(), "firebase": fcm_configured(), "email": _mail_kind(), "inapp": True}


# ------------------------------------------------------------------ devices (guests included)
class DeviceIn(BaseModel):
    device_id: str = Field(..., min_length=12, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    city_id: Optional[str] = Field(None, max_length=80)
    push_id: Optional[str] = Field(None, max_length=120)
    push_on: Optional[bool] = None
    installed: Optional[bool] = None
    lang: Optional[str] = Field(None, max_length=4)


@router.post("/api/devices/register")
def device_register(body: DeviceIn, request: Request, actor=Depends(get_actor)):
    """Called by the website on every visit. Keeps one row per browser: city, installed-as-app, push on/off."""
    accounts._throttle("dev:" + accounts._ip(request), limit=60, window=300)
    now = db.now()
    row = db.one("select * from devices where id=?", (body.device_id,))
    uid = actor["id"] if actor else None
    if not row:
        db.run("insert into devices(id,city_id,push_id,installed,push_on,user_id,lang,ua,created_at,last_seen) values(?,?,?,?,?,?,?,?,?,?)",
               (body.device_id, body.city_id, body.push_id, int(bool(body.installed)), int(bool(body.push_on)), uid,
                body.lang or "en", (request.headers.get("user-agent") or "")[:160], now, now))
    else:
        db.run("update devices set city_id=?, push_id=?, installed=?, push_on=?, user_id=?, lang=?, last_seen=? where id=?",
               (body.city_id if body.city_id is not None else row["city_id"], body.push_id or row["push_id"],
                int(body.installed) if body.installed is not None else row["installed"],
                int(body.push_on) if body.push_on is not None else row["push_on"],
                uid or row["user_id"], body.lang or row["lang"], now, body.device_id))
    return {"ok": True}


@router.get("/api/devices/stats")
def device_stats(actor=Depends(get_actor)):
    need(actor, *STAFF)
    one = lambda sql, a=(): (db.one(sql, a) or {"n": 0})["n"]            # noqa: E731
    week = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    total = one("select count(*) n from devices")
    by_city = db.q("select coalesce(city_id,'(no city chosen)') city, count(*) devices, sum(installed) installed, sum(push_on) push, "
                   "sum(case when user_id is not null then 1 else 0 end) signed_in from devices group by 1 order by devices desc limit 60")
    return {
        "devices": total, "active_7d": one("select count(*) n from devices where last_seen>=?", (week,)),
        "installed": one("select count(*) n from devices where installed=1"), "push_on": one("select count(*) n from devices where push_on=1"),
        "guests": one("select count(*) n from devices where user_id is null"), "signed_in": one("select count(*) n from devices where user_id is not null"),
        "accounts": one("select count(*) n from users where active=1"),
        "emailable": one("select count(*) n from users where active=1 and alerts_on=1 and email is not null and email<>'' and email not like '%@example.com'"),
        "by_city": [{k: (int(v) if isinstance(v, (int, float)) and k != "city" else v) for k, v in r.items()} for r in by_city],
        "channels": _channels(),
    }


# ------------------------------------------------------------------ broadcast
class BroadcastIn(BaseModel):
    city_id: Optional[str] = Field(None, max_length=80, description="empty = every city")
    severity: str = Field("warning")
    title: str = Field(..., min_length=3, max_length=100)
    body: str = Field(..., min_length=3, max_length=400)
    sound: str = Field("siren")
    push: bool = True
    email: bool = True


def _city_name(cid: Optional[str]) -> str:
    if not cid:
        return "All cities"
    for c in accounts.all_cities():
        if c["id"] == cid:
            return c["name"]
    return cid


def _onesignal(b: Dict, site: str) -> Dict:
    payload: Dict = {"app_id": os.environ["ONESIGNAL_APP_ID"], "target_channel": "push", "headings": {"en": b["title"]}, "contents": {"en": b["body"]},
                     "priority": 10, "ttl": 86400, "url": site or None,
                     "ios_sound": "default", "android_visibility": 1}
    if b["city_id"]:
        payload["filters"] = [{"field": "tag", "key": "city", "relation": "=", "value": b["city_id"]}]
    else:
        payload["included_segments"] = ["Subscribed Users"]
    payload = {k: v for k, v in payload.items() if v is not None}
    req = urllib.request.Request("https://api.onesignal.com/notifications?c=push", method="POST", data=json.dumps(payload).encode(),
                                 headers={"Authorization": f"Key {os.environ['ONESIGNAL_REST_API_KEY']}", "Content-Type": "application/json"})
    try:
        j = json.loads(urllib.request.urlopen(req, timeout=15).read())
        return {"ok": bool(j.get("id")), "recipients": j.get("recipients", 0), "id": j.get("id"), "errors": j.get("errors")}
    except urllib.error.HTTPError as e:                                   # type: ignore[attr-defined]
        return {"ok": False, "recipients": 0, "errors": e.read().decode()[:200]}
    except Exception as e:                                                # noqa: BLE001
        return {"ok": False, "recipients": 0, "errors": f"{type(e).__name__}"}


def _send_email(kind: str, to: str, subject: str, text: str) -> bool:
    try:
        if kind == "resend":
            html = f"<p style='font:16px Arial'>{text}</p><p style='color:#64748b;font-size:12px'>FloodSense alert. Official NDMA/PMD warnings take priority.</p>"
            req = urllib.request.Request("https://api.resend.com/emails", method="POST",
                                         data=json.dumps({"from": os.environ.get("RESEND_FROM", "FloodSense <onboarding@resend.dev>"), "to": [to], "subject": subject, "html": html}).encode(),
                                         headers={"Authorization": "Bearer " + os.environ["RESEND_API_KEY"], "Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=12).read()
            return True
        import smtplib
        from email.message import EmailMessage
        host, port = os.environ["SMTP_HOST"], int(os.environ.get("SMTP_PORT", "587"))
        user, pw = os.environ.get("SMTP_USER"), os.environ.get("SMTP_PASS")
        m = EmailMessage()
        m["Subject"], m["From"], m["To"] = subject, os.environ.get("SMTP_FROM") or user or "alerts@localhost", to
        m.set_content(text + "\n\nFloodSense alert. Official NDMA/PMD warnings take priority.")
        srv = smtplib.SMTP_SSL(host, port, timeout=12) if port == 465 else smtplib.SMTP(host, port, timeout=12)
        with srv:
            if port != 465 and os.environ.get("SMTP_STARTTLS", "1") != "0":
                srv.starttls()
            if user and pw:
                srv.login(user, pw)
            srv.send_message(m)
        return True
    except Exception:                                                     # noqa: BLE001
        return False


def _deliver(bid: str, b: Dict, want_push: bool, want_mail: bool) -> None:
    """Runs in a background thread so the admin gets an instant answer; the counts are written back to the broadcast row."""
    detail: Dict = {}
    pushed = mailed = 0
    try:
        if want_push:
            if _push_ready():
                r = _onesignal(b, os.environ.get("SITE_URL") or os.environ.get("NEXT_PUBLIC_SITE_URL", ""))
                detail["onesignal"] = r
                pushed += int(r.get("recipients") or 0)
            else:
                detail["onesignal"] = "not configured (ONESIGNAL_APP_ID / ONESIGNAL_REST_API_KEY missing on the API)"
            if fcm_configured():
                where = "and city_id=?" if b["city_id"] else ""
                us = db.q(f"select id from users where active=1 and alerts_on=1 {where}", (b["city_id"],) if b["city_id"] else ())
                toks = [t["token"] for u in us for t in db.q("select token from push_tokens where user_id=?", (u["id"],))]
                if toks:
                    r = fcm_send(toks, b["title"], b["body"], "/inbox", "high" if b["severity"] == "danger" else "normal")
                    detail["firebase"] = r
                    pushed += int(r.get("sent", 0))
        if want_mail:
            kind = _mail_kind()
            if not kind:
                detail["email"] = "no mail provider (set SMTP_HOST or RESEND_API_KEY on the API)"
            else:
                where = "and city_id=?" if b["city_id"] else ""
                us = db.q("select email from users where active=1 and alerts_on=1 and email is not null and email<>'' and email not like '%@example.com' "
                          f"{where} limit 300", (b["city_id"],) if b["city_id"] else ())
                subject = f"[{b['severity'].upper()}] {b['title']}"
                for u in us:
                    mailed += 1 if _send_email(kind, u["email"], subject, b["body"]) else 0
                detail["email"] = f"{mailed} of {len(us)} sent via {kind}"
    except Exception as e:                                                # noqa: BLE001
        detail["error"] = f"{type(e).__name__}: {e}"
    db.run("update broadcasts set push_sent=?, email_sent=?, detail=? where id=?", (pushed, mailed, json.dumps(detail, ensure_ascii=False)[:900], bid))


@router.post("/api/broadcast")
def send_broadcast(body: BroadcastIn, actor=Depends(get_actor)):
    a = need(actor, "officer", "admin")
    if body.severity not in SEV or body.sound not in SOUNDS:
        raise HTTPException(422, "Bad severity or sound")
    bid = "b-" + secrets.token_hex(5)
    now = datetime.now(timezone.utc)
    cname = _city_name(body.city_id or None)
    b = {"city_id": body.city_id or None, "severity": body.severity, "title": body.title.strip(), "body": body.body.strip()}
    reach = (db.one("select count(*) n from devices" + (" where city_id=?" if b["city_id"] else ""), (b["city_id"],) if b["city_id"] else ()) or {"n": 0})["n"]
    db.run("insert into broadcasts(id,city_id,city_name,severity,title,body,sound,by_user,inapp,created_at,expires_at) values(?,?,?,?,?,?,?,?,?,?,?)",
           (bid, b["city_id"], cname, b["severity"], b["title"], b["body"], body.sound, a["id"], reach, now.isoformat(), (now + timedelta(hours=12)).isoformat()))
    db.log(a, "broadcast_sent", "broadcast", bid, {"city": cname, "severity": body.severity, "push": body.push, "email": body.email})
    threading.Thread(target=_deliver, args=(bid, b, body.push, body.email), daemon=True).start()
    return {"id": bid, "city": cname, "devices_in_city": reach, "inapp": True, "channels": _channels(),
            "note": "In-app popups appear within about 20 seconds on pages that are open. Push and e-mail results are filled in below in a few seconds."}


@router.get("/api/broadcast/history")
def history(actor=Depends(get_actor)):
    need(actor, *STAFF)
    return db.q("select * from broadcasts order by created_at desc limit 40")


@router.get("/api/broadcast/active")
def active(city: Optional[str] = None):
    """Public and light: the newest alerts (last 12 h) for a city or for everyone. Open pages poll this to pop up and ring."""
    now = datetime.now(timezone.utc).isoformat()
    rows = db.q("select id,city_id,city_name,severity,title,body,sound,created_at from broadcasts where expires_at>? and (city_id is null or city_id=?) "
                "order by created_at desc limit 5", (now, city or "-"))
    return rows


@router.get("/api/broadcast/feed")
def feed(city: Optional[str] = None, limit: int = 30):
    """Public list of recent alerts (last 30 days) for a city and for everyone. Powers the alert centre, unread counts and detail pages."""
    from datetime import timedelta
    since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    limit = max(1, min(int(limit), 60))
    return db.q("select id,city_id,city_name,severity,title,body,sound,created_at from broadcasts where created_at>? and (city_id is null or city_id=?) "
                "order by created_at desc limit ?", (since, city or "-", limit))
