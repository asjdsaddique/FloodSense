"""Guest-friendly alerts: count devices, then send one alert to everyone watching a city (push + e-mail + in-app popup).

* Every browser/phone (guest or signed in) registers itself as a *device* with the city it wants alerts for.
* An admin/officer sends a broadcast to one city (or all). Delivery:
    - in-app popup + alarm sound  : any open FloodSense page polls /api/broadcast/active (works for guests, needs no setup)
    - push (OneSignal)            : devices tagged with that city, guests included (needs ONESIGNAL_* on this server)
    - e-mail                      : signed-in accounts of that city that have an address (guests have none), via Resend
"""
from __future__ import annotations

import json
import re
import os
import secrets
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.core.auth import STAFF, get_actor, need
from app.db import database as db
from app.routers import accounts
from app.core import diag
from app.services import mailer

router = APIRouter()
SEV = ("info", "warning", "danger")
SOUNDS = ("siren", "bell", "beep", "none")


def _push_ready() -> bool:
    return bool(os.environ.get("ONESIGNAL_APP_ID") and os.environ.get("ONESIGNAL_REST_API_KEY"))


def _mail_kind() -> Optional[str]:
    return mailer.provider()


def _channels() -> Dict:
    return {"onesignal": _push_ready(), "email": _mail_kind(), "inapp": True}


# ------------------------------------------------------------------ devices (guests included)
class DeviceIn(BaseModel):
    device_id: str = Field(..., min_length=12, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    city_id: Optional[str] = Field(None, max_length=80)
    push_id: Optional[str] = Field(None, max_length=120)
    push_on: Optional[bool] = None
    installed: Optional[bool] = None
    lang: Optional[str] = Field(None, max_length=4)


def _convert_guest(actor: dict, row: dict) -> None:
    """Guest -> signed-in user: move the places the guest saved on this device to the account, and keep the guest's city
    as the account's home city when the account has none. Nothing is deleted; the device id stays the same."""
    owner = "g:" + row["id"]
    moved = db.q("select id from custom_cities where owner_id=? and active=1 order by created_at", (owner,))
    if moved:
        db.run("update custom_cities set owner_id=?, created_by=? where owner_id=? and active=1", (actor["id"], actor["id"], owner))
        accounts.CITY_VERSION[0] += 1
    mine = db.one("select city_id from users where id=?", (actor["id"],)) or {}
    home = row.get("city_id") or (moved[0]["id"] if moved else None)
    if home and not mine.get("city_id"):
        db.run("update users set city_id=? where id=?", (home, actor["id"]))
    db.run("update devices set converted_at=? where id=?", (db.now(), row["id"]))
    db.log(actor, "guest_converted", "device", row["id"], {"places_moved": len(moved), "city": home})


def _client_ip(request: Request) -> str:
    """The visitor's public IP as Railway sees it. Browsers never reveal a MAC address, so IP + browser + the anonymous device id is what FloodSense can know.
    Set DEVICE_STORE_IP=0 on Railway to stop storing IP addresses."""
    if os.environ.get("DEVICE_STORE_IP", "1").strip() in ("0", "false", "no"):
        return ""
    fwd = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    return (fwd or (request.client.host if request.client else ""))[:64]


def _gap_minutes(iso: Optional[str]) -> float:
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds() / 60
    except Exception:                                                                    # noqa: BLE001
        return 999.0


@router.post("/api/devices/register")
def device_register(body: DeviceIn, request: Request, actor=Depends(get_actor)):
    """Called by the website on every visit. Keeps one row per browser: city, installed-as-app, push on/off."""
    accounts._throttle("dev:" + accounts._ip(request), limit=60, window=300)
    now = db.now()
    row = db.one("select * from devices where id=?", (body.device_id,))
    uid = actor["id"] if actor else None
    if row and uid and not row["user_id"]:
        _convert_guest(actor, row)                     # a guest just signed in: their data now belongs to the account
        row = db.one("select * from devices where id=?", (body.device_id,))
    if not row:
        db.run("insert into devices(id,city_id,push_id,installed,push_on,user_id,lang,ua,created_at,last_seen,ip,visits) values(?,?,?,?,?,?,?,?,?,?,?,?)",
               (body.device_id, body.city_id, body.push_id, int(bool(body.installed)), int(bool(body.push_on)), uid,
                body.lang or "en", (request.headers.get("user-agent") or "")[:160], now, now, _client_ip(request), 1))
    else:
        new_visit = _gap_minutes(row.get("last_seen")) >= 30          # a new visit = back after at least 30 minutes
        db.run("update devices set city_id=?, push_id=?, installed=?, push_on=?, user_id=?, lang=?, last_seen=?, ip=?, visits=? where id=?",
               (body.city_id if body.city_id is not None else row["city_id"], body.push_id or row["push_id"],
                int(body.installed) if body.installed is not None else row["installed"],
                int(body.push_on) if body.push_on is not None else row["push_on"],
                uid or row["user_id"], body.lang or row["lang"], now, _client_ip(request) or row.get("ip"),
                int(row.get("visits") or 1) + (1 if new_visit else 0), body.device_id))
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
        "new_today": one("select count(*) n from devices where created_at>=?", (datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).isoformat(),)),
        "returning": one("select count(*) n from devices where visits>1"),
        "online_now": one("select count(*) n from devices where last_seen>=?", ((datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat(),)),
        "unique_ips": one("select count(distinct ip) n from devices where ip is not null and ip<>''"),
        "accounts": one("select count(*) n from users where active=1"),
        "emailable": one("select count(*) n from users where active=1 and alerts_on=1 and email is not null and email<>'' and email not like '%@example.com'"),
        "by_city": [{**{k: (int(v) if isinstance(v, (int, float)) and k != "city" else v) for k, v in r.items()},
                     "name": (accounts.find_city(r["city"]) or {}).get("name")} for r in by_city],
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
    c = accounts.find_city(cid)          # also finds a person's own saved place
    return c["name"] if c else cid


def _named(rows):
    """Older alerts stored the raw id as the name: show the real name."""
    for r in rows:
        if r["city_id"] and r["city_name"] == r["city_id"]:
            r["city_name"] = _city_name(r["city_id"])
    return rows


def _clean(v: str) -> str:
    return (v or "").strip().strip("\"'").strip()


def _os_call(url: str, key: str, scheme: str, payload: Optional[Dict]) -> Dict:
    req = urllib.request.Request(url, method="POST" if payload is not None else "GET", data=json.dumps(payload).encode() if payload is not None else None,
                                 headers={"Authorization": f"{scheme} {key}", "Content-Type": "application/json", "Accept": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=15).read() or b"{}")


def _os_request(url: str, payload: Optional[Dict]) -> Dict:
    """Calls OneSignal. New keys (os_v2_...) use 'Key', old base64 keys use 'Basic'; if one is refused the other is tried."""
    key = _clean(os.environ.get("ONESIGNAL_REST_API_KEY", ""))
    first = "Key" if key.startswith("os_") else "Basic"
    last: Exception = RuntimeError("no attempt")
    for scheme in (first, "Basic" if first == "Key" else "Key"):
        try:
            return _os_call(url, key, scheme, payload)
        except urllib.error.HTTPError as e:                              # type: ignore[attr-defined]
            body = e.read().decode("utf8", "ignore")[:200]
            if e.code in (401, 403):
                last = RuntimeError("OneSignal rejected the REST API key. In OneSignal > Settings > Keys & IDs copy the App API Key (starts with os_v2_app_) of the app whose App ID is in ONESIGNAL_APP_ID. No quotes or spaces. Then redeploy Railway.")
                continue
            raise RuntimeError(f"OneSignal HTTP {e.code}: {body}")
    raise last


def _onesignal(b: Dict, site: str) -> Dict:
    app_id = _clean(os.environ.get("ONESIGNAL_APP_ID", ""))
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", app_id):
        return {"ok": False, "recipients": 0, "errors": "ONESIGNAL_APP_ID is not an App ID (it looks like 202d4f61-1ca9-42df-9d36-bb17d8123abc). Copy it from OneSignal > Settings > Keys & IDs."}
    site = (site or "").rstrip("/")
    link = (site + (f"/inbox?open=b-{b['id']}" if b.get("id") else "/inbox")) if site else None      # tapping the notification opens the alert's details
    payload: Dict = {"app_id": app_id, "target_channel": "push", "headings": {"en": b["title"]}, "contents": {"en": b["body"]},
                     "priority": 10, "ttl": 86400, "url": link, "ios_sound": "default", "android_visibility": 1,
                     "chrome_web_icon": f"{site}/icons/icon-192.png" if site else None, "chrome_web_badge": f"{site}/icons/icon-192.png" if site else None}
    if b["city_id"]:
        payload["filters"] = [{"field": "tag", "key": "city", "relation": "=", "value": b["city_id"]}]
    else:
        payload["included_segments"] = ["Subscribed Users"]
    payload = {k: v for k, v in payload.items() if v is not None}
    try:
        j = _os_request("https://api.onesignal.com/notifications?c=push", payload)
        errs = j.get("errors")
        if errs and not j.get("id"):
            txt = json.dumps(errs)
            errs = "Nobody is subscribed for this city yet: open the site, choose the city in Settings and turn push on." if "not subscribed" in txt.lower() or "no subscribed" in txt.lower() else txt[:200]
        # OneSignal's new API does not return the recipient count when it accepts a message: an id means it was accepted.
        # The real delivered number is read afterwards with _os_outcome().
        rec = j.get("recipients")
        return {"ok": bool(j.get("id")), "recipients": int(rec) if rec else 0, "id": j.get("id"), "errors": errs if not j.get("id") else None}
    except Exception as e:                                                # noqa: BLE001
        return {"ok": False, "recipients": 0, "errors": str(e)[:300]}


def push_to_device(device_id: str, title: str, body: str, url: Optional[str] = None) -> Dict:
    """One push to one browser or phone. The device tags itself with its anonymous id when push is turned on (see PushInit)."""
    app_id = _clean(os.environ.get("ONESIGNAL_APP_ID", ""))
    if not _push_ready():
        return {"ok": False, "errors": "push is not set up on the API (ONESIGNAL_APP_ID / ONESIGNAL_REST_API_KEY)"}
    payload = {"app_id": app_id, "target_channel": "push", "headings": {"en": title}, "contents": {"en": body}, "priority": 10, "ttl": 86400,
               "filters": [{"field": "tag", "key": "device", "relation": "=", "value": device_id}]}
    if url:
        payload["url"] = url
    try:
        j = _os_request("https://api.onesignal.com/notifications?c=push", payload)
        return {"ok": bool(j.get("id")), "errors": None if j.get("id") else "this phone has push turned off or never turned it on"}
    except Exception as e:                                                # noqa: BLE001
        return {"ok": False, "errors": str(e)[:200]}


def _os_outcome(os_id: str) -> Dict:
    """Asks OneSignal how many devices a message really reached (successful / failed / still sending)."""
    app_id = _clean(os.environ.get("ONESIGNAL_APP_ID", ""))
    try:
        j = _os_request(f"https://api.onesignal.com/notifications/{os_id}?app_id={app_id}", None)
        return {"delivered": int(j.get("successful") or 0), "failed": int((j.get("failed") or 0) + (j.get("errored") or 0)), "remaining": int(j.get("remaining") or 0),
                "clicked": int(j.get("converted") or 0)}
    except Exception as e:                                                # noqa: BLE001
        diag.log.warning("OneSignal outcome check failed for %s: %s", os_id, e)
        return {}


def _send_email(kind: str, to: str, subject: str, b: Dict) -> tuple:
    return mailer.send_alert(to, subject, b["title"], b["body"], b["severity"], b.get("city_name"), b.get("created_at"))


def _mask(e: str) -> str:
    a, _, dom = (e or "").partition("@")
    return (a[:2] + "***@" + dom) if dom else "***"


def _save(bid: str, pushed: int, mailed: int, detail: Dict, os_id: Optional[str] = None) -> None:
    db.run("update broadcasts set push_sent=?, email_sent=?, detail=?, os_id=coalesce(?, os_id) where id=?",
           (pushed, mailed, json.dumps(detail, ensure_ascii=False)[:900], os_id, bid))


def _deliver(bid: str, b: Dict, want_push: bool, want_mail: bool) -> None:
    """Runs in a background thread so the admin gets an instant answer; the counts are written back to the broadcast row.
    Push: OneSignal accepts the message at once, then we ask it (a few times) how many devices it really reached."""
    detail: Dict = {}
    pushed = mailed = 0
    os_id: Optional[str] = None
    b = {**b, "id": bid}
    try:
        if want_mail:
            kind = _mail_kind()
            if not kind:
                diag.log.error("alert %s: e-mail skipped: no mail provider -> set RESEND_API_KEY + RESEND_FROM on Railway", bid)
                detail["email"] = "no mail provider: set RESEND_API_KEY + RESEND_FROM (your verified domain) on Railway"
            else:
                # accounts whose home city is this city, plus accounts that are signed in on a device that chose this city
                where = "and (city_id=? or id in (select user_id from devices where city_id=? and user_id is not null))" if b["city_id"] else ""
                us = db.q("select distinct email from users where active=1 and alerts_on=1 and email is not null and email<>'' and email not like '%@example.com' "
                          f"{where} limit 300", (b["city_id"], b["city_id"]) if b["city_id"] else ())
                subject = f"[{b['severity'].upper()}] {b['title']}"
                why = ""
                sent_to: List[str] = []
                for u in us:
                    ok, msg = _send_email(kind, u["email"], subject, b)
                    if ok:
                        mailed += 1
                        sent_to.append(_mask(u["email"]))
                    elif not why:
                        why = msg
                detail["email"] = f"{mailed} of {len(us)} sent via {kind}" if us else "no signed-in account with alerts on in this city (guests have no e-mail)"
                if sent_to:
                    detail["email_to"] = sent_to[:6]
                if why:
                    detail["email_error"] = why
        if want_push:
            if _push_ready():
                r = _onesignal(b, os.environ.get("SITE_URL") or os.environ.get("NEXT_PUBLIC_SITE_URL", ""))
                os_id = r.get("id") or None
                detail["onesignal"] = {"ok": r.get("ok"), "id": os_id, "errors": r.get("errors"), "delivered": r.get("recipients") or None, "state": "sent" if r.get("ok") else "failed"}
                if not r.get("ok"):
                    diag.log.warning("alert %s: push NOT accepted by OneSignal: %s", bid, r.get("errors"))
            else:
                detail["onesignal"] = "not configured (ONESIGNAL_APP_ID / ONESIGNAL_REST_API_KEY missing on the API)"
                diag.log.error("alert %s: push skipped: ONESIGNAL_APP_ID / ONESIGNAL_REST_API_KEY missing on the API -> add both on Railway", bid)
        _save(bid, pushed, mailed, detail, os_id)
        # ask OneSignal what really happened (it counts after a few seconds)
        if os_id and isinstance(detail.get("onesignal"), dict) and detail["onesignal"].get("ok"):
            for wait in (4, 8, 15):
                time.sleep(wait)
                o = _os_outcome(os_id)
                if not o:
                    continue
                pushed = o["delivered"]
                detail["onesignal"].update({"delivered": o["delivered"], "failed": o["failed"], "clicked": o["clicked"], "state": "sending" if o["remaining"] and not o["delivered"] else "done"})
                _save(bid, pushed, mailed, detail)
                if o["delivered"] or (not o["remaining"] and (o["failed"] or wait >= 15)):
                    break
            if not pushed:
                diag.log.warning("alert %s: OneSignal accepted the message but reports 0 delivered (nobody subscribed with tag city=%s, or the device is offline)", bid, b["city_id"])
    except Exception as e:                                                # noqa: BLE001
        detail["error"] = f"{type(e).__name__}: {e}"
        diag.log.exception("alert %s: delivery crashed", bid)
        _save(bid, pushed, mailed, detail, os_id)


@router.post("/api/broadcast")
def send_broadcast(body: BroadcastIn, actor=Depends(get_actor)):
    a = need(actor, "officer", "admin")
    if body.severity not in SEV or body.sound not in SOUNDS:
        raise HTTPException(422, "Bad severity or sound")
    bid = "b-" + secrets.token_hex(5)
    now = datetime.now(timezone.utc)
    cname = _city_name(body.city_id or None)
    b = {"city_id": body.city_id or None, "city_name": cname, "created_at": None, "severity": body.severity, "title": body.title.strip(), "body": body.body.strip()}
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
    rows = db.q("select id,city_id,city_name,severity,title,body,sound,created_at from broadcasts where cleared=0 and expires_at>? and (city_id is null or city_id=?) "
                "order by created_at desc limit 5", (now, city or "-"))
    return _named(rows)


@router.get("/api/broadcast/feed")
def feed(city: Optional[str] = None, limit: int = 30):
    """Public list of recent alerts (last 30 days) for a city and for everyone. Powers the alert centre, unread counts and detail pages."""
    from datetime import timedelta
    since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    limit = max(1, min(int(limit), 60))
    return _named(db.q("select id,city_id,city_name,severity,title,body,sound,created_at from broadcasts where cleared=0 and created_at>? and (city_id is null or city_id=?) "
                       "order by created_at desc limit ?", (since, city or "-", limit)))


class AckIn(BaseModel):
    device_id: str = Field(..., min_length=12, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    broadcast_id: str = Field(..., min_length=3, max_length=40)


@router.post("/api/broadcast/ack")
def ack(body: AckIn, request: Request):
    """A device tells us the alert popup reached it (counts devices that really received the alert in the app, guests included)."""
    accounts._throttle("ack:" + accounts._ip(request), limit=120, window=300)
    if not db.one("select id from broadcasts where id=?", (body.broadcast_id,)):
        return {"ok": False}
    db.run("insert into broadcast_seen(broadcast_id,device_id,seen_at) values(?,?,?) on conflict do nothing", (body.broadcast_id, body.device_id, db.now()))
    n = (db.one("select count(*) n from broadcast_seen where broadcast_id=?", (body.broadcast_id,)) or {"n": 0})["n"]
    db.run("update broadcasts set seen=? where id=?", (n, body.broadcast_id))
    return {"ok": True}


def _device_kind(ua: str) -> str:
    u = (ua or "").lower()
    os_ = "Android" if "android" in u else "iPhone/iPad" if ("iphone" in u or "ipad" in u) else "Windows" if "windows" in u else "Mac" if "mac os" in u else "Linux" if "linux" in u else "Other"
    br = "Edge" if "edg/" in u else "Chrome" if "chrome" in u else "Safari" if "safari" in u else "Firefox" if "firefox" in u else ""
    return f"{os_} {br}".strip()


@router.get("/api/devices/list")
def device_list(kind: str = "all", city: Optional[str] = None, q: Optional[str] = None, limit: int = 200, actor=Depends(get_actor)):
    """Staff: every device that opened FloodSense (guests and signed-in), newest activity first."""
    need(actor, *STAFF)
    limit = max(1, min(int(limit), 500))
    where, args = [], []
    if kind == "guests":
        where.append("d.user_id is null")
    elif kind == "converted":
        where.append("d.converted_at is not null")
    elif kind == "signed_in":
        where.append("d.user_id is not null")
    elif kind == "installed":
        where.append("d.installed=1")
    elif kind == "push":
        where.append("d.push_on=1")
    if city == "__none__":
        where.append("(d.city_id is null or d.city_id='')")
    elif city:
        where.append("d.city_id=?"); args.append(city)
    sql = ("select d.*, u.name user_name, u.email user_email, "
           "(select count(*) from custom_cities c where c.owner_id=('g:'||d.id) and c.active=1) guest_places "
           "from devices d left join users u on u.id=d.user_id" + (" where " + " and ".join(where) if where else "") +
           " order by d.last_seen desc limit ?")
    out = []
    rows = db.q(sql, (*args, 100000 if q else limit))
    if q:                                  # names are encrypted, so the search runs after decryption
        t = q.strip().lower()
        rows = [r for r in rows if r["id"].lower().startswith(t) or t in (r.get("user_email") or "").lower()
                or t in (r.get("user_name") or "").lower() or (r.get("ip") or "").startswith(t)][:limit]
    for r in rows:
        c = accounts.find_city(r["city_id"]) if r.get("city_id") else None
        out.append({"id": r["id"], "label": "G-" + r["id"][:6].upper(), "city_id": r.get("city_id"), "city": c["name"] if c else None,
                    "installed": bool(r["installed"]), "push_on": bool(r["push_on"]), "lang": r["lang"], "device": _device_kind(r.get("ua") or ""),
                    "user_id": r.get("user_id"), "user_name": r.get("user_name"), "user_email": r.get("user_email"),
                    "converted_at": r.get("converted_at"), "places": r.get("guest_places") or 0, "ip": r.get("ip") or "", "visits": int(r.get("visits") or 1),
                    "returning": int(r.get("visits") or 1) > 1, "ua": r.get("ua") or "", "device_id": r["id"], "first_seen": r["created_at"], "last_seen": r["last_seen"]})
    return out


@router.post("/api/broadcast/test")
def test_channels(actor=Depends(get_actor)):
    """Admin: check push and e-mail right now and say exactly what is wrong."""
    a = need(actor, *STAFF)
    out: Dict = {}
    if not _push_ready():
        out["push"] = {"ok": False, "message": "Not configured: add ONESIGNAL_APP_ID and ONESIGNAL_REST_API_KEY on Railway."}
    else:
        try:
            _os_request(f"https://api.onesignal.com/notifications?app_id={_clean(os.environ.get('ONESIGNAL_APP_ID', ''))}&limit=1", None)
            out["push"] = {"ok": True, "message": "OneSignal accepted the key."}
        except Exception as e:                                            # noqa: BLE001
            out["push"] = {"ok": False, "message": str(e)[:300]}
    kind = mailer.provider()
    if not kind:
        out["email"] = {"ok": False, "provider": None, "message": "No provider: add RESEND_API_KEY + RESEND_FROM (verified domain) on Railway."}
    elif not a.get("email"):
        out["email"] = {"ok": False, "provider": kind, "message": "Your account has no e-mail address to send the test to."}
    else:
        ok, msg = mailer.send_alert(a["email"], "FloodSense test e-mail", "Test e-mail: alerts are working", "This is a test from FloodSense. If you can read this, e-mail alerts reach your inbox.", "info")
        out["email"] = {"ok": ok, "provider": kind, "to": a["email"], "message": "Sent. Check the inbox and Spam." if ok else msg}
    return out


# ------------------------------------------------------------------ clean up guest devices that are not in touch any more
def _stale_where(days: int, everything: bool) -> tuple:
    cut = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    w = "user_id is null and last_seen<?"
    if not everything:
        w += " and installed=0 and push_on=0"                          # keep devices that can still be reached
    return w, (cut,)


class CleanIn(BaseModel):
    days: int = Field(14, ge=0, le=365)             # 0 = every guest, whatever its age
    include_reachable: bool = False                                   # also remove installed-app and push-on guests


@router.get("/api/admin/devices/cleanup")
def cleanup_preview(days: int = 14, include_reachable: bool = False, actor=Depends(get_actor)):
    need(actor, "admin")
    days = max(0, min(365, days))
    w, a = _stale_where(days, include_reachable)
    n = (db.one(f"select count(*) n from devices where {w}", a) or {"n": 0})["n"]
    total = (db.one("select count(*) n from devices") or {"n": 0})["n"]
    sample = db.q(f"select id, city_id, last_seen, visits from devices where {w} order by last_seen limit 5", a)
    return {"days": days, "stale": n, "total": total, "keep": total - n, "sample": [{"id": "G-" + r["id"][-6:].upper(), "city": r["city_id"], "last_seen": r["last_seen"], "visits": r["visits"]} for r in sample]}


@router.post("/api/admin/devices/cleanup")
def cleanup_run(body: CleanIn, actor=Depends(get_actor)):
    """Removes guest devices that have not opened FloodSense for N days (never signed in; by default also not installed and without push).
    Their private saved places are switched off too. Signed-in and converted devices are never touched. The action is written to the audit log."""
    a = need(actor, "admin")
    w, args = _stale_where(body.days, body.include_reachable)
    ids = [r["id"] for r in db.q(f"select id from devices where {w}", args)]
    for i in range(0, len(ids), 200):
        chunk = ids[i:i + 200]
        ph = ",".join("?" * len(chunk))
        db.run(f"update custom_cities set active=0 where owner_id in ({','.join('?' * len(chunk))})", tuple("g:" + x for x in chunk))
        db.run(f"delete from broadcast_seen where device_id in ({ph})", tuple(chunk))
        db.run(f"delete from devices where id in ({ph})", tuple(chunk))
    db.log(a, "devices_cleanup", "device", "*", {"removed": len(ids), "days": body.days, "include_reachable": body.include_reachable})
    return {"ok": True, "removed": len(ids), "left": (db.one("select count(*) n from devices") or {"n": 0})["n"]}


@router.delete("/api/admin/devices/{device_id}")
def delete_device(device_id: str, actor=Depends(get_actor)):
    a = need(actor, "admin")
    d = db.one("select id, user_id from devices where id=?", (device_id,))
    if not d:
        raise HTTPException(404, "Device not found")
    if d["user_id"]:
        raise HTTPException(409, "This device belongs to a signed-in account. Remove it by deleting the account.")
    db.run("update custom_cities set active=0 where owner_id=?", ("g:" + device_id,))
    db.run("delete from broadcast_seen where device_id=?", (device_id,))
    db.run("delete from devices where id=?", (device_id,))
    db.log(a, "device_deleted", "device", device_id, {})
    return {"ok": True}


class PickIn(BaseModel):
    ids: List[str] = Field(..., min_length=1, max_length=500)


@router.post("/api/admin/devices/delete")
def delete_picked(body: PickIn, actor=Depends(get_actor)):
    """Removes the guest devices the admin ticked in the list (any age). Signed-in devices are skipped."""
    a = need(actor, "admin")
    ids = [r["id"] for r in db.q(f"select id from devices where user_id is null and id in ({','.join('?' * len(body.ids))})", tuple(body.ids))]
    for i in range(0, len(ids), 200):
        chunk = ids[i:i + 200]
        ph = ",".join("?" * len(chunk))
        db.run(f"update custom_cities set active=0 where owner_id in ({ph})", tuple("g:" + x for x in chunk))
        db.run(f"delete from broadcast_seen where device_id in ({ph})", tuple(chunk))
        db.run(f"delete from devices where id in ({ph})", tuple(chunk))
    db.log(a, "devices_deleted", "device", "*", {"removed": len(ids), "asked": len(body.ids)})
    return {"ok": True, "removed": len(ids), "skipped": len(body.ids) - len(ids)}
