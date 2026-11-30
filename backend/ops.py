"""Operations API: roles, agent drafts + officer approval gate (F2), digital twin + planner (F3),
shelters + Home-Watch (F4), flood extent + citizen report verification (F5), success metrics, admin console."""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import random
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field

import agents
import ops_db as db
import twin

router = APIRouter()

# Hooks set by main.py (keeps this module free of circular imports)
hooks: Dict[str, Callable] = {}


# =============================================================================== auth + roles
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
                   (au["id"], p.get("full_name") or au.get("email"), au.get("email"), role, p.get("preferred_city_id"), p.get("locale") or "en", db.now()))
        else:
            db.run("update users set role=?, name=coalesce(?,name) where id=?", (role, p.get("full_name"), au["id"]))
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


@router.get("/api/ops/demo-users")
def demo_users():
    if not DEMO_AUTH:
        return []
    return [row_user(u) for u in db.q("select * from users where id like 'u-%' order by case role when 'citizen' then 1 when 'volunteer' then 2 when 'officer' then 3 when 'analyst' then 4 else 5 end, name")]


@router.get("/api/ops/me")
def me(actor=Depends(get_actor)):
    return row_user(actor) if actor else None


class MeIn(BaseModel):
    lang: Optional[str] = Field(None, pattern="^(en|ur)$")
    city_id: Optional[str] = None
    alerts_on: Optional[bool] = None


@router.patch("/api/ops/me")
def patch_me(body: MeIn, actor=Depends(get_actor)):
    a = need(actor)
    if body.lang:
        db.run("update users set lang=? where id=?", (body.lang, a["id"]))
    if body.city_id is not None:
        db.run("update users set city_id=? where id=?", (body.city_id or None, a["id"]))
    if body.alerts_on is not None:
        db.run("update users set alerts_on=? where id=?", (int(body.alerts_on), a["id"]))
    return row_user(db.one("select * from users where id=?", (a["id"],)))



# =============================================================================== Firebase Cloud Messaging (optional push channel)
# Set FIREBASE_PROJECT_ID and FIREBASE_SERVICE_ACCOUNT_JSON (raw JSON or base64 of it) to turn it on. Without them, push rows are
# recorded as "simulated". OneSignal (website side) and FCM are alternatives: configure one of them.
_fcm_cache: Dict[str, Any] = {"creds": None}


def fcm_configured() -> bool:
    return bool(os.environ.get("FIREBASE_PROJECT_ID") and os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON"))


def _fcm_token() -> str:
    import base64
    from google.auth.transport.requests import Request as GReq
    from google.oauth2 import service_account
    c = _fcm_cache["creds"]
    if c is None:
        raw = os.environ["FIREBASE_SERVICE_ACCOUNT_JSON"].strip()
        info = json.loads(raw if raw.startswith("{") else base64.b64decode(raw).decode())
        c = service_account.Credentials.from_service_account_info(info, scopes=["https://www.googleapis.com/auth/firebase.messaging"])
        _fcm_cache["creds"] = c
    if not c.valid:
        c.refresh(GReq())
    return c.token


def fcm_send(tokens: List[str], title: str, body: str, url: str = "/inbox", severity: str = "") -> Dict[str, Any]:
    """Send one data message per device through FCM HTTP v1. Dead tokens (UNREGISTERED / 404) are deleted. Replaceable in tests."""
    if not fcm_configured():
        return {"configured": False, "sent": 0, "failed": 0, "removed": 0}
    sent = failed = removed = 0
    try:
        access = _fcm_token()
    except Exception as e:
        return {"configured": True, "sent": 0, "failed": len(tokens), "removed": 0, "error": f"auth: {type(e).__name__}"}
    endpoint = f"https://fcm.googleapis.com/v1/projects/{os.environ['FIREBASE_PROJECT_ID']}/messages:send"
    for t in tokens:
        msg = {"message": {"token": t, "data": {"title": title, "body": body, "url": url, "severity": severity},
                           "webpush": {"headers": {"Urgency": "high", "TTL": "3600"}, "fcm_options": {"link": url}}}}
        try:
            req = urllib.request.Request(endpoint, data=json.dumps(msg).encode(), method="POST",
                                         headers={"Authorization": f"Bearer {access}", "Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=8).read()
            sent += 1
        except urllib.error.HTTPError as e:
            txt = e.read().decode(errors="ignore")
            if e.code == 404 or "UNREGISTERED" in txt:
                db.run("delete from push_tokens where token=?", (t,))
                removed += 1
            else:
                failed += 1
        except Exception:
            failed += 1
    return {"configured": True, "sent": sent, "failed": failed, "removed": removed}


class PushIn(BaseModel):
    token: str = Field(..., min_length=20, max_length=4096)
    platform: Optional[str] = Field("web", max_length=20)


@router.post("/api/push/register")
def push_register(body: PushIn, actor=Depends(get_actor)):
    a = need(actor)
    db.run("insert into push_tokens(token,user_id,platform,created_at) values(?,?,?,?) on conflict(token) do update set user_id=excluded.user_id, created_at=excluded.created_at",
           (body.token, a["id"], body.platform, db.now()))
    db.log(a, "push_registered", "push", a["id"], {"platform": body.platform})
    return {"ok": True, "backend_configured": fcm_configured()}


@router.post("/api/push/unregister")
def push_unregister(body: PushIn, actor=Depends(get_actor)):
    a = need(actor)
    db.run("delete from push_tokens where token=? and user_id=?", (body.token, a["id"]))
    return {"ok": True}


@router.get("/api/push/status")
def push_status(actor=Depends(get_actor)):
    n = db.one("select count(*) n from push_tokens where user_id=?", (actor["id"],))["n"] if actor else 0
    return {"backend_configured": fcm_configured(), "devices": n}


@router.post("/api/push/test")
def push_test(actor=Depends(get_actor)):
    a = need(actor)
    if not fcm_configured():
        raise HTTPException(503, "Firebase is not configured on the API (FIREBASE_PROJECT_ID and FIREBASE_SERVICE_ACCOUNT_JSON).")
    toks = [r["token"] for r in db.q("select token from push_tokens where user_id=?", (a["id"],))]
    if not toks:
        raise HTTPException(409, "No device registered yet. Turn on notifications on this device first.")
    return fcm_send(toks, "FloodSense test", "Push notifications are working on this device.", "/settings")

# =============================================================================== F2: agents + approval gate
class AgentRunIn(BaseModel):
    city_ids: Optional[List[str]] = None       # None = every city
    min_level: Optional[str] = Field(None, pattern="^(Moderate|High|Severe)$")
    force_level: Optional[str] = Field(None, pattern="^(Moderate|High|Severe)$")   # demo: pretend this level (drill)
    use_live: bool = False


def _scenario_rise(p: float) -> float:
    return max(0.0, (p - 0.45) * 35.0)


@router.post("/api/agents/run")
def run_agents(body: AgentRunIn, actor=Depends(get_actor)):
    a = need(actor, *STAFF)
    ranked = hooks["rank_all"]()
    if body.city_ids:
        ranked = [r for r in ranked if r["id"] in body.city_ids]
    min_level = body.min_level or db.get_setting("agent_min_level")
    use_llm = bool(db.get_setting("use_llm_wording"))
    out = []
    for r in ranked:
        risk = {"probability": r["probability"], "level": r["level"]}
        if body.force_level:
            risk = {"probability": {"Moderate": 0.5, "High": 0.6, "Severe": 0.7}[body.force_level], "level": body.force_level}
        live = None
        if body.use_live:
            lv = hooks["live"](r["lat"], r["lon"], r["name"])
            ws = [w["rain_mm"] for w in (lv.get("weather") or []) if w.get("rain_mm") is not None]
            if ws:
                live = {"rain_mm_24h": max(ws[-8:-5] or [0])}
        impact_h = None
        if r["id"] == "sukkur":
            sim = twin.simulate(_scenario_rise(risk["probability"]), 0.4)
            imp = twin.impact_at(sim, r["lat"], r["lon"] - 0.02)
            impact_h = imp.get("arrival_h")
        st = agents.run_agents({"id": r["id"], "name": r["name"]}, risk, live, impact_h, min_level, use_llm)
        for step in st.get("trace", []):
            db.log({"name": f"agent:{step['agent']}", "role": "agent"}, step["action"], "city", r["id"], step["detail"])
        if not st.get("warranted"):
            out.append({"city": r["name"], "result": "no_alert", "severity": st.get("severity")})
            continue
        if not st.get("passed"):
            out.append({"city": r["name"], "result": "failed_verification", "checks": st.get("checks")})
            continue
        d = st["draft"]
        dup = db.one("select id from alert_drafts where city_id=? and severity=? and status in ('pending','approved','sent') and (expires_at is null or expires_at > ?)",
                     (d["city_id"], d["severity"], db.now()))
        if dup:
            out.append({"city": r["name"], "result": "duplicate_skipped", "draft_id": dup["id"]})
            continue
        did = "d-" + hashlib.sha1(f"{d['city_id']}{time.time()}".encode()).hexdigest()[:10]
        db.run("insert into alert_drafts(id,city_id,city_name,severity,probability,title_en,title_ur,body_en,body_ur,status,wording,agent_trace,checks,created_at)"
               " values(?,?,?,?,?,?,?,?,?,'pending',?,?,?,?)",
               (did, d["city_id"], d["city_name"], d["severity"], d["probability"], d["title_en"], d["title_ur"], d["body_en"], d["body_ur"],
                d["wording"], json.dumps(st["trace"], ensure_ascii=False), json.dumps(st["checks"], ensure_ascii=False), db.now()))
        db.log({"name": "agent:Planner", "role": "agent"}, "draft_created", "alert_draft", did, {"city": d["city_name"], "severity": d["severity"], "triggered_by": a["name"]})
        db.mirror("alert_drafts", {"id": did, "city_id": d["city_id"], "city_name": d["city_name"], "severity": d["severity"], "status": "pending",
                                    "title_en": d["title_en"], "title_ur": d["title_ur"], "body_en": d["body_en"], "body_ur": d["body_ur"]}, True)
        out.append({"city": r["name"], "result": "draft_pending", "draft_id": did, "severity": d["severity"]})
    return {"engine": "langgraph" if agents.HAVE_LANGGRAPH else "sequential", "min_level": min_level, "results": out}


def _draft_out(d: Dict) -> Dict:
    d = dict(d)
    for k in ("agent_trace", "checks"):
        d[k] = json.loads(d[k]) if d.get(k) else []
    return d


@router.get("/api/alerts/drafts")
def list_drafts(status: Optional[str] = None, actor=Depends(get_actor)):
    need(actor, *STAFF)
    rows = db.q("select * from alert_drafts " + ("where status=? " if status else "") + "order by created_at desc limit 200", (status,) if status else ())
    return [_draft_out(r) for r in rows]


class DraftEdit(BaseModel):
    title_en: Optional[str] = Field(None, max_length=140)
    title_ur: Optional[str] = Field(None, max_length=140)
    body_en: Optional[str] = Field(None, max_length=480)
    body_ur: Optional[str] = Field(None, max_length=480)


@router.patch("/api/alerts/drafts/{draft_id}")
def edit_draft(draft_id: str, body: DraftEdit, actor=Depends(get_actor)):
    a = need(actor, "officer", "admin")
    d = db.one("select * from alert_drafts where id=?", (draft_id,))
    if not d:
        raise HTTPException(404, "Draft not found")
    if d["status"] != "pending":
        raise HTTPException(409, f"Only pending drafts can be edited (this one is {d['status']}).")
    new = {k: v for k, v in body.model_dump().items() if v is not None}
    d.update(new)
    st = agents.verify({"draft": {"city_name": d["city_name"], "severity": d["severity"], "probability": d["probability"], "body_en": d["body_en"], "body_ur": d["body_ur"]}, "trace": []})
    sets = ", ".join(f"{k}=?" for k in new)
    db.run(f"update alert_drafts set {sets}, edited=1, checks=? where id=?", (*new.values(), json.dumps(st["checks"], ensure_ascii=False), draft_id))
    db.log(a, "draft_edited", "alert_draft", draft_id, {"fields": list(new), "checks_pass": st["passed"]})
    return {"ok": True, "checks_pass": st["passed"], "checks": st["checks"]}


def _deliver(draft_id: str, actor: Optional[Dict], via: str) -> Dict:
    """Create deliveries. The SQLite trigger refuses this when the draft is not approved."""
    d = db.one("select * from alert_drafts where id=?", (draft_id,))
    if not d:
        raise HTTPException(404, "Draft not found")
    t0 = time.time()
    try:
        users = db.q("select * from users where active=1 and alerts_on=1 and (city_id=? or role in ('officer','admin'))", (d["city_id"],))
        counts = {"in_app": 0, "email": 0, "email_simulated": 0, "banner": 1}
        db.run("insert into deliveries(draft_id,user_id,channel,status,detail,created_at) values(?,?,?,?,?,?)", (draft_id, None, "banner", "sent", "map banner", db.now()))
        mailer = _mailer()
        for u in users:
            body = d["body_ur"] if u["lang"] == "ur" else d["body_en"]
            db.run("insert into deliveries(draft_id,user_id,channel,status,detail,created_at) values(?,?,?,?,?,?)", (draft_id, u["id"], "in_app", "sent", body, db.now()))
            counts["in_app"] += 1
            if mailer and u.get("email") and not u["email"].endswith("@example.com"):
                ok, why = _send_mail(mailer, u["email"], d)
                db.run("insert into deliveries(draft_id,user_id,channel,status,detail,created_at) values(?,?,?,?,?,?)", (draft_id, u["id"], "email", "sent" if ok else "failed", why, db.now()))
                counts["email" if ok else "email_simulated"] += 1
            else:
                db.run("insert into deliveries(draft_id,user_id,channel,status,detail,created_at) values(?,?,?,?,?,?)",
                       (draft_id, u["id"], "email", "simulated", "no mail provider configured (RESEND_API_KEY or SMTP_HOST) or demo address: not sent for real", db.now()))
                counts["email_simulated"] += 1
        # push (Firebase Cloud Messaging): only to users who registered a device
        for u in users:
            toks = [r["token"] for r in db.q("select token from push_tokens where user_id=?", (u["id"],))]
            if not toks:
                continue
            if not fcm_configured():
                db.run("insert into deliveries(draft_id,user_id,channel,status,detail,created_at) values(?,?,?,?,?,?)", (draft_id, u["id"], "push", "simulated", "FIREBASE_* not set on the API", db.now()))
                counts["push_simulated"] = counts.get("push_simulated", 0) + 1
                continue
            body_txt = d["body_ur"] if u["lang"] == "ur" else d["body_en"]
            title_txt = d["title_ur"] if u["lang"] == "ur" else d["title_en"]
            r = fcm_send(toks, title_txt, body_txt, "/inbox", d["severity"])
            ok = r.get("sent", 0) > 0
            db.run("insert into deliveries(draft_id,user_id,channel,status,detail,created_at) values(?,?,?,?,?,?)", (draft_id, u["id"], "push", "sent" if ok else "failed", json.dumps(r), db.now()))
            counts["push" if ok else "push_failed"] = counts.get("push" if ok else "push_failed", 0) + 1
        sent_at = db.now()
        db.run("update alert_drafts set status='sent', sent_at=? where id=?", (sent_at, draft_id))
        db.log(actor, "alert_sent", "alert_draft", draft_id, {"via": via, "seconds": round(time.time() - t0, 3), **counts})
        db.mirror("alert_drafts", {"id": draft_id, "status": "sent", "sent_at": sent_at}, True)
        return {"sent": True, "seconds": round(time.time() - t0, 3), **counts}
    except Exception as e:
        if "APPROVAL_GATE" in str(e):
            raise PermissionError("APPROVAL_GATE")
        raise


def _mailer() -> Optional[str]:
    """Resend (needs a verified domain) or plain SMTP (Gmail / Brevo free: no domain needed)."""
    if os.environ.get("RESEND_API_KEY"):
        return "resend"
    if os.environ.get("SMTP_HOST"):
        return "smtp"
    return None


def _send_mail(kind: str, to: str, d: Dict) -> tuple:
    return _resend(os.environ["RESEND_API_KEY"], to, d) if kind == "resend" else _smtp(to, d)


def _smtp(to: str, d: Dict) -> tuple:
    import smtplib
    from email.message import EmailMessage
    host, port = os.environ["SMTP_HOST"], int(os.environ.get("SMTP_PORT", "587"))
    user, pw = os.environ.get("SMTP_USER"), os.environ.get("SMTP_PASS")
    sender = os.environ.get("SMTP_FROM") or user or "alerts@localhost"
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = f"{d['title_en']} | {d['title_ur']}", sender, to
    m.set_content(f"{d['body_en']}\n\n{d['body_ur']}\n\nApproved by a District Officer. Official NDMA/PMD warnings take priority.")
    m.add_alternative(f"<p>{d['body_en']}</p><p dir='rtl' style='font-size:18px'>{d['body_ur']}</p><p style='color:#64748b;font-size:12px'>Approved by a District Officer. Official NDMA/PMD warnings take priority.</p>", subtype="html")
    try:
        if port == 465:
            srv = smtplib.SMTP_SSL(host, port, timeout=12)
        else:
            srv = smtplib.SMTP(host, port, timeout=12)
            if os.environ.get("SMTP_STARTTLS", "1") != "0":
                srv.starttls()
        with srv:
            if user and pw:
                srv.login(user, pw)
            srv.send_message(m)
        return True, "smtp ok"
    except Exception as e:
        return False, f"smtp error: {type(e).__name__}"


class MailTestIn(BaseModel):
    to: Optional[str] = Field(None, max_length=200)


@router.post("/api/email/test")
def email_test(body: MailTestIn, actor=Depends(get_actor)):
    a = need(actor, "officer", "admin")
    kind = _mailer()
    if not kind:
        raise HTTPException(503, "No mail provider configured on the API. Set SMTP_HOST (free: Brevo or Gmail) or RESEND_API_KEY.")
    to = body.to or a.get("email")
    if not to:
        raise HTTPException(422, "No recipient: give an address or sign in with an account that has an e-mail.")
    ok, why = _send_mail(kind, to, {"title_en": "FloodSense test e-mail", "title_ur": "فلڈ سینس ٹیسٹ ای میل", "body_en": "E-mail alerts are working.", "body_ur": "ای میل الرٹس کام کر رہے ہیں۔"})
    if not ok:
        raise HTTPException(502, why)
    return {"ok": True, "provider": kind, "to": to}


def _resend(key: str, to: str, d: Dict) -> tuple:
    try:
        req = urllib.request.Request("https://api.resend.com/emails", method="POST",
                                     data=json.dumps({"from": os.environ.get("RESEND_FROM", "FloodSense <alerts@example.com>"), "to": [to],
                                                      "subject": f"{d['title_en']} | {d['title_ur']}",
                                                      "html": f"<p>{d['body_en']}</p><p dir='rtl' style='font-size:18px'>{d['body_ur']}</p><p style='color:#64748b;font-size:12px'>Approved by a District Officer. Official NDMA/PMD warnings take priority.</p>"}).encode(),
                                     headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=8).read()
        return True, "resend ok"
    except Exception as e:
        return False, f"resend error: {type(e).__name__}"


@router.post("/api/alerts/drafts/{draft_id}/approve")
def approve(draft_id: str, actor=Depends(get_actor)):
    a = need(actor, "officer", "admin")
    d = db.one("select * from alert_drafts where id=?", (draft_id,))
    if not d:
        raise HTTPException(404, "Draft not found")
    if d["status"] != "pending":
        raise HTTPException(409, f"Draft is already {d['status']}.")
    checks = json.loads(d["checks"] or "[]")
    if not all(c["ok"] for c in checks):
        raise HTTPException(422, "This draft fails the safety checks. Edit it first: " + ", ".join(c["rule"] for c in checks if not c["ok"]))
    ttl = float(db.get_setting("banner_ttl_hours") or 24)
    t = db.now()
    db.run("update alert_drafts set status='approved', reviewed_by=?, reviewed_at=?, approved_at=?, expires_at=? where id=?",
           (a["name"], t, t, (datetime.now(timezone.utc) + timedelta(hours=ttl)).isoformat(timespec="seconds"), draft_id))
    db.log(a, "alert_approved", "alert_draft", draft_id, {"edited": bool(d["edited"])})
    res = _deliver(draft_id, a, "approval")
    return {"ok": True, **res}


class RejectIn(BaseModel):
    reason: str = Field(..., min_length=3, max_length=300)


@router.post("/api/alerts/drafts/{draft_id}/reject")
def reject(draft_id: str, body: RejectIn, actor=Depends(get_actor)):
    a = need(actor, "officer", "admin")
    d = db.one("select * from alert_drafts where id=?", (draft_id,))
    if not d:
        raise HTTPException(404, "Draft not found")
    if d["status"] != "pending":
        raise HTTPException(409, f"Draft is already {d['status']}.")
    db.run("update alert_drafts set status='rejected', reviewed_by=?, reviewed_at=?, reject_reason=? where id=?", (a["name"], db.now(), body.reason, draft_id))
    db.log(a, "alert_rejected", "alert_draft", draft_id, {"reason": body.reason})
    db.mirror("alert_drafts", {"id": draft_id, "status": "rejected"}, True)
    return {"ok": True}


@router.post("/api/alerts/drafts/{draft_id}/send")
def send_direct(draft_id: str, actor=Depends(get_actor)):
    """Any attempt to send. Unapproved drafts are blocked by the database trigger and the attempt is recorded."""
    a = need(actor, *STAFF)
    d = db.one("select * from alert_drafts where id=?", (draft_id,))
    if not d:
        raise HTTPException(404, "Draft not found")
    try:
        res = _deliver(draft_id, a, "direct-send")
    except PermissionError:
        db.run("insert into gate_attempts(draft_id,actor,blocked,reason,created_at) values(?,?,1,?,?)", (draft_id, a["name"], f"status={d['status']}", db.now()))
        db.log(a, "send_blocked_unapproved", "alert_draft", draft_id, {"status": d["status"]})
        raise HTTPException(403, "Blocked by the approval gate: an officer must approve this alert first.")
    db.run("insert into gate_attempts(draft_id,actor,blocked,reason,created_at) values(?,?,0,?,?)", (draft_id, a["name"], "approved", db.now()))
    return res


@router.get("/api/alerts/banners")
def banners():
    rows = db.q("select id,city_id,city_name,severity,probability,title_en,title_ur,body_en,body_ur,approved_at,expires_at from alert_drafts "
                "where status in ('approved','sent') and (expires_at is null or expires_at > ?) order by approved_at desc limit 10", (db.now(),))
    return rows


@router.get("/api/alerts/inbox")
def inbox(actor=Depends(get_actor)):
    a = need(actor)
    return db.q("select d.id,d.draft_id,d.detail as body,d.created_at,d.read_at,a.title_en,a.title_ur,a.severity,a.city_name from deliveries d "
                "join alert_drafts a on a.id=d.draft_id where d.user_id=? and d.channel='in_app' order by d.created_at desc limit 50", (a["id"],))


@router.post("/api/alerts/inbox/read")
def inbox_read(actor=Depends(get_actor)):
    a = need(actor)
    db.run("update deliveries set read_at=? where user_id=? and channel='in_app' and read_at is null", (db.now(), a["id"]))
    return {"ok": True}


@router.get("/api/alerts/deliveries/{draft_id}")
def draft_deliveries(draft_id: str, actor=Depends(get_actor)):
    need(actor, *STAFF)
    return db.q("select channel,status,count(*) n from deliveries where draft_id=? group by channel,status", (draft_id,))


# =============================================================================== F3: digital twin + planner
@router.get("/api/twin/terrain")
def terrain():
    sim = twin.simulate(0.0, 0.3)
    g = twin.grid_payload(sim, with_dem=True)
    g.pop("depth"), g.pop("arrival_h")
    g["pilot"] = twin.PILOT
    g["shelters"] = _public_shelters()
    return g


@router.get("/api/twin/simulate")
def simulate(rise: float = 6.0, rate: float = 0.4):
    t0 = time.time()
    sim = twin.simulate(rise, rate)
    g = twin.grid_payload(sim, with_dem=False)
    g["seconds"] = round(time.time() - t0, 3)
    imp = []
    for s in _public_shelters():
        i = twin.impact_at(sim, s["lat"], s["lon"])
        imp.append({"id": s["id"], "floods": i.get("floods"), "arrival_h": i.get("arrival_h")})
    g["shelter_impact"] = imp
    return g


@router.get("/api/twin/impact")
def impact(lat: float, lon: float, rise: float = 6.0, rate: float = 0.4):
    return twin.impact_at(twin.simulate(rise, rate), lat, lon)


class HouseholdIn(BaseModel):
    size: int = Field(4, ge=1, le=30)
    elderly: int = Field(0, ge=0, le=10)
    disabled: int = Field(0, ge=0, le=10)
    children: int = Field(0, ge=0, le=15)
    vehicle: bool = False
    livestock: int = Field(0, ge=0, le=200)


class PlanIn(BaseModel):
    lat: float
    lon: float
    household: HouseholdIn
    rise: float = Field(6.0, ge=0, le=20)
    rate: float = Field(0.4, ge=0.05, le=3)
    save: bool = True


@router.post("/api/plan")
def make_plan(body: PlanIn, actor=Depends(get_actor)):
    sim = twin.simulate(body.rise, body.rate)
    shelters = db.q("select * from shelters")
    plan = twin.plan_evacuation(sim, body.lat, body.lon, body.household.model_dump(), shelters)
    if actor and body.save and plan.get("ok"):
        pid = "p-" + hashlib.sha1(f"{actor['id']}{time.time()}".encode()).hexdigest()[:8]
        db.run("insert into evac_plans(id,user_id,household,plan,created_at) values(?,?,?,?,?)", (pid, actor["id"], json.dumps(body.household.model_dump()), json.dumps(plan, ensure_ascii=False), db.now()))
        plan["id"] = pid
        db.log(actor, "plan_created", "evac_plan", pid, {"status": plan["status"], "shelter": plan["shelter"]["name"]})
    return plan


@router.get("/api/plans")
def my_plans(actor=Depends(get_actor)):
    a = need(actor)
    return [{"id": r["id"], "created_at": r["created_at"], "household": json.loads(r["household"]), "plan": json.loads(r["plan"])}
            for r in db.q("select * from evac_plans where user_id=? order by created_at desc limit 10", (a["id"],))]


# =============================================================================== F4: shelters + Home-Watch
def _public_shelters() -> List[Dict]:
    rows = db.q("select id,name,lat,lon,capacity,occupancy,food_ok,water_ok,medical,women_children,accessible,livestock,condition,verified,verified_at,contact,note,updated_at from shelters order by name")
    return rows


@router.get("/api/shelters")
def shelters(actor=Depends(get_actor)):
    rows = _public_shelters()
    if actor and actor["role"] in ("officer", "admin"):
        tok = {r["id"]: r["token"] for r in db.q("select id,token from shelters")}
        for r in rows:
            r["token"] = tok[r["id"]]
    return rows


@router.get("/api/shelters/by-token/{token}")
def shelter_by_token(token: str):
    s = db.one("select id,name,lat,lon,capacity,occupancy,condition,verified from shelters where token=?", (token,))
    if not s:
        raise HTTPException(404, "Unknown shelter code")
    return s


class ShelterIn(BaseModel):
    name: str = Field(..., min_length=3, max_length=100)
    lat: float
    lon: float
    capacity: int = Field(..., ge=1, le=20000)
    food_ok: bool = True
    water_ok: bool = True
    medical: bool = False
    women_children: bool = False
    accessible: bool = False
    livestock: bool = False
    contact: Optional[str] = None
    note: Optional[str] = None


@router.post("/api/shelters")
def create_shelter(body: ShelterIn, actor=Depends(get_actor)):
    a = need(actor, "officer", "admin")
    import secrets
    sid = "sh-" + secrets.token_hex(3)
    db.run("insert into shelters(id,name,lat,lon,capacity,food_ok,water_ok,medical,women_children,accessible,livestock,contact,note,token,updated_at) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
           (sid, body.name, body.lat, body.lon, body.capacity, int(body.food_ok), int(body.water_ok), int(body.medical), int(body.women_children), int(body.accessible),
            int(body.livestock), body.contact, body.note, secrets.token_urlsafe(9), db.now()))
    db.log(a, "shelter_created", "shelter", sid, {"name": body.name})
    return {"id": sid}


class ShelterPatch(BaseModel):
    capacity: Optional[int] = Field(None, ge=1)
    food_ok: Optional[bool] = None
    water_ok: Optional[bool] = None
    medical: Optional[bool] = None
    women_children: Optional[bool] = None
    accessible: Optional[bool] = None
    livestock: Optional[bool] = None
    condition: Optional[str] = Field(None, pattern="^(open|limited|full|closed)$")
    note: Optional[str] = Field(None, max_length=300)


@router.patch("/api/shelters/{sid}")
def patch_shelter(sid: str, body: ShelterPatch, actor=Depends(get_actor)):
    a = need(actor, "officer", "admin")
    vals = {k: (int(v) if isinstance(v, bool) else v) for k, v in body.model_dump().items() if v is not None}
    if not vals:
        return {"ok": True}
    db.run(f"update shelters set {', '.join(k + '=?' for k in vals)}, updated_at=? where id=?", (*vals.values(), db.now(), sid))
    db.log(a, "shelter_updated", "shelter", sid, vals)
    return {"ok": True}


class VerifyIn(BaseModel):
    verified: bool = True


@router.post("/api/shelters/{sid}/verify")
def verify_shelter(sid: str, body: VerifyIn, actor=Depends(get_actor)):
    a = need(actor, "officer", "admin")
    db.run("update shelters set verified=?, verified_by=?, verified_at=? where id=?", (int(body.verified), a["name"] if body.verified else None, db.now() if body.verified else None, sid))
    db.log(a, "shelter_verified" if body.verified else "shelter_unverified", "shelter", sid)
    return {"ok": True}


class CheckinIn(BaseModel):
    people: int = Field(1, ge=1, le=40)


@router.post("/api/checkin/{token}")
def checkin(token: str, body: CheckinIn, actor=Depends(get_actor)):
    a = need(actor)
    s = db.one("select * from shelters where token=?", (token,))
    if not s:
        raise HTTPException(404, "Unknown shelter code")
    if s["condition"] == "closed":
        raise HTTPException(409, "This shelter is closed.")
    if db.one("select 1 x from shelter_checkins where shelter_id=? and user_id=? and checked_out_at is null", (s["id"], a["id"])):
        raise HTTPException(409, "You are already checked in here.")
    if s["occupancy"] + body.people > s["capacity"]:
        raise HTTPException(409, f"Not enough space: {s['capacity'] - s['occupancy']} places left.")
    db.run("insert into shelter_checkins(shelter_id,user_id,people,checked_in_at) values(?,?,?,?)", (s["id"], a["id"], body.people, db.now()))
    occ = s["occupancy"] + body.people
    cond = "full" if occ >= s["capacity"] else ("limited" if occ >= 0.8 * s["capacity"] and s["condition"] == "open" else s["condition"])
    db.run("update shelters set occupancy=?, condition=?, updated_at=? where id=?", (occ, cond, db.now(), s["id"]))
    db.log(a, "shelter_checkin", "shelter", s["id"], {"people": body.people, "occupancy": occ})
    return {"ok": True, "shelter": s["name"], "occupancy": occ, "capacity": s["capacity"], "condition": cond}


@router.post("/api/checkout/{token}")
def checkout(token: str, actor=Depends(get_actor)):
    a = need(actor)
    s = db.one("select * from shelters where token=?", (token,))
    ci = s and db.one("select * from shelter_checkins where shelter_id=? and user_id=? and checked_out_at is null", (s["id"], a["id"]))
    if not ci:
        raise HTTPException(404, "You are not checked in at this shelter.")
    db.run("update shelter_checkins set checked_out_at=? where id=?", (db.now(), ci["id"]))
    occ = max(0, s["occupancy"] - ci["people"])
    db.run("update shelters set occupancy=?, condition=case when condition='full' then 'open' else condition end, updated_at=? where id=?", (occ, db.now(), s["id"]))
    db.log(a, "shelter_checkout", "shelter", s["id"], {"people": ci["people"]})
    return {"ok": True, "occupancy": occ}


@router.get("/api/my/checkins")
def my_checkins(actor=Depends(get_actor)):
    a = need(actor)
    return db.q("select c.*, s.name shelter_name, s.token from shelter_checkins c join shelters s on s.id=c.shelter_id where c.user_id=? order by c.checked_in_at desc limit 10", (a["id"],))


CONDITION_KINDS = {"water_out": ("water_ok", 0), "food_out": ("food_ok", 0), "medical_out": ("medical", 0), "overcrowded": ("condition", "limited"),
                   "unsafe": ("condition", "limited"), "water_ok": ("water_ok", 1), "food_ok": ("food_ok", 1), "all_ok": ("condition", "open")}


class ConditionIn(BaseModel):
    kind: str
    note: Optional[str] = Field(None, max_length=300)


@router.post("/api/shelters/{sid}/condition")
def shelter_condition(sid: str, body: ConditionIn, actor=Depends(get_actor)):
    a = need(actor, "volunteer", "officer", "admin")
    if a["role"] == "volunteer" and not a["volunteer_verified"]:
        raise HTTPException(403, "Only verified volunteers can report shelter conditions. Ask an officer to verify you.")
    if body.kind not in CONDITION_KINDS:
        raise HTTPException(422, f"kind must be one of {', '.join(CONDITION_KINDS)}")
    col, val = CONDITION_KINDS[body.kind]
    db.run("insert into shelter_reports(shelter_id,user_id,kind,note,created_at) values(?,?,?,?,?)", (sid, a["id"], body.kind, body.note, db.now()))
    db.run(f"update shelters set {col}=?, updated_at=? where id=?", (val, db.now(), sid))
    db.log(a, "shelter_condition_report", "shelter", sid, {"kind": body.kind})
    return {"ok": True}


@router.get("/api/shelters/{sid}/reports")
def shelter_reports(sid: str):
    return db.q("select r.kind,r.note,r.created_at,u.name from shelter_reports r join users u on u.id=r.user_id where shelter_id=? order by r.created_at desc limit 20", (sid,))


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371000 * 2 * math.asin(math.sqrt(a))


class HomeIn(BaseModel):
    label: str = Field(..., min_length=2, max_length=80)
    area: Optional[str] = Field(None, max_length=120)
    lat: float
    lon: float


@router.post("/api/homes")
def add_home(body: HomeIn, actor=Depends(get_actor)):
    a = need(actor)
    hid = "h-" + hashlib.sha1(f"{a['id']}{time.time()}".encode()).hexdigest()[:6]
    db.run("insert into homes(id,owner_id,label,area,lat,lon,created_at) values(?,?,?,?,?,?,?)", (hid, a["id"], body.label, body.area, body.lat, body.lon, db.now()))
    db.log(a, "home_registered", "home", hid)
    return {"id": hid}


@router.get("/api/homes")
def list_homes(actor=Depends(get_actor)):
    a = need(actor)
    if a["role"] in ("officer", "admin", "analyst"):
        rows = db.q("select h.*, u.name owner from homes h join users u on u.id=h.owner_id order by h.evacuated desc, h.created_at desc")
    elif a["role"] == "volunteer":
        if not a["volunteer_verified"]:
            return []
        rows = db.q("select h.id,h.label,h.area,h.lat,h.lon,h.evacuated from homes h where h.evacuated=1 order by h.created_at desc")
    else:
        rows = db.q("select * from homes where owner_id=? order by created_at desc", (a["id"],))
    for r in rows:
        last = db.one("select created_at, status from patrol_checkins where home_id=? and geo_ok=1 order by created_at desc limit 1", (r["id"],))
        r["last_patrol"] = last
        r["patrols"] = db.one("select count(*) n from patrol_checkins where home_id=? and geo_ok=1", (r["id"],))["n"]
    return rows


class EvacIn(BaseModel):
    evacuated: bool


@router.post("/api/homes/{hid}/evacuated")
def set_evacuated(hid: str, body: EvacIn, actor=Depends(get_actor)):
    a = need(actor)
    h = db.one("select * from homes where id=?", (hid,))
    if not h or (h["owner_id"] != a["id"] and a["role"] not in ("officer", "admin")):
        raise HTTPException(404, "Home not found")
    db.run("update homes set evacuated=? where id=?", (int(body.evacuated), hid))
    db.log(a, "home_evacuated" if body.evacuated else "home_returned", "home", hid)
    return {"ok": True}


class PatrolIn(BaseModel):
    home_id: str
    lat: float
    lon: float
    status: str = Field("ok", pattern="^(ok|issue)$")
    note: Optional[str] = Field(None, max_length=300)


@router.post("/api/patrols")
def patrol(body: PatrolIn, actor=Depends(get_actor)):
    a = need(actor, "volunteer", "officer", "admin")
    if a["role"] == "volunteer" and not a["volunteer_verified"]:
        raise HTTPException(403, "Only verified volunteers can log patrols. Ask a District Officer to verify you.")
    h = db.one("select * from homes where id=?", (body.home_id,))
    if not h:
        raise HTTPException(404, "Home not found")
    if not h["evacuated"]:
        raise HTTPException(409, "This home is not marked as evacuated, so it is not on the patrol list.")
    recent = db.one("select created_at from patrol_checkins where home_id=? and volunteer_id=? and geo_ok=1 order by created_at desc limit 1", (h["id"], a["id"]))
    if recent and (datetime.now(timezone.utc) - datetime.fromisoformat(recent["created_at"])).total_seconds() < 600:
        raise HTTPException(429, "You already logged this home in the last 10 minutes.")
    dist = haversine_m(body.lat, body.lon, h["lat"], h["lon"])
    maxd = float(db.get_setting("patrol_max_distance_m") or 150)
    ok = dist <= maxd
    cid = db.run("insert into patrol_checkins(home_id,volunteer_id,lat,lon,distance_m,geo_ok,status,note,created_at) values(?,?,?,?,?,?,?,?,?)",
                 (h["id"], a["id"], body.lat, body.lon, round(dist, 1), int(ok), body.status, body.note, db.now()))
    db.log(a, "patrol_logged" if ok else "patrol_rejected_location", "home", h["id"], {"distance_m": round(dist), "status": body.status})
    return {"ok": ok, "id": cid, "distance_m": round(dist), "max_m": maxd,
            "message": "Patrol recorded with place and time." if ok else f"You are {round(dist)} m from the home (limit {int(maxd)} m). Not counted as a patrol."}


@router.get("/api/homes/{hid}/patrols")
def home_patrols(hid: str, actor=Depends(get_actor)):
    a = need(actor)
    h = db.one("select * from homes where id=?", (hid,))
    if not h:
        raise HTTPException(404, "Home not found")
    staff = a["role"] in ("officer", "admin", "analyst") or (a["role"] == "volunteer" and a["volunteer_verified"])
    if h["owner_id"] != a["id"] and not staff:
        raise HTTPException(403, "Only the owner or verified patrol staff can see this.")
    rows = db.q("select p.id,p.created_at,p.status,p.note,p.distance_m,p.geo_ok,p.lat,p.lon,u.name volunteer from patrol_checkins p join users u on u.id=p.volunteer_id where home_id=? order by p.created_at desc limit 50", (hid,))
    return rows if staff else [r for r in rows if r["geo_ok"]]


@router.delete("/api/patrols/{pid}")
def del_patrol(pid: int, actor=Depends(get_actor)):
    a = need(actor, "admin")
    db.run("delete from patrol_checkins where id=?", (pid,))
    db.log(a, "patrol_removed", "patrol", str(pid))
    return {"ok": True}


# =============================================================================== F5: reports + extent
def verify_core(f: Dict, fresh_h: float = 24.0, stale_h: float = 72.0) -> Dict:
    """Pure function, used for live reports AND for the labelled evaluation set.
    f: cnn_p (0..1 or None), age_h, in_coverage, duplicate, nearby (other reports within 3 km / 12 h), risk_level (nearest city) or None."""
    ev: List[Dict] = []
    hard: List[str] = []
    age = f["age_h"]
    cnn = f.get("cnn_p")
    if age < -0.25:
        hard.append("Photo time is in the future")
    if age > stale_h:
        hard.append(f"Photo is older than {int(stale_h)} h")
    if not f["in_coverage"]:
        hard.append("Location is outside the monitored districts")
    if f.get("duplicate"):
        hard.append("The same photo was already submitted")
    if cnn is not None and cnn < 0.15:
        hard.append("The image check sees no flooding in this photo")
    s_time = 1.0 if age <= fresh_h else max(0.3, 1.0 - 0.7 * (age - fresh_h) / (stale_h - fresh_h))
    lvl = f.get("risk_level")
    s_loc = {"Severe": 1.0, "High": 1.0, "Moderate": 0.8, "Low": 0.35, None: 0.5}[lvl]
    s_corr = min(1.0, f["nearby"] / 2.0)
    w = {"img": 0.45, "time": 0.15, "loc": 0.20, "corr": 0.20}
    comps = {"time": s_time, "loc": s_loc, "corr": s_corr}
    if cnn is None:
        w.pop("img")
    else:
        comps["img"] = cnn
    tot = sum(w.values())
    score = sum(w[k] * comps[k] for k in w) / tot
    ev.append({"rule": "Image shows flooding", "value": None if cnn is None else round(cnn, 2), "ok": None if cnn is None else cnn >= 0.5,
               "detail": "image model not available: image signal skipped" if cnn is None else f"flood probability {cnn:.0%}"})
    ev.append({"rule": "Taken recently", "value": round(age, 1), "ok": 0 <= age <= fresh_h, "detail": f"{age:.1f} h old (fresh <= {int(fresh_h)} h, rejected > {int(stale_h)} h)"})
    ev.append({"rule": "Location is plausible", "value": lvl, "ok": lvl in ("Moderate", "High", "Severe") if lvl else None,
               "detail": f"nearest monitored city risk: {lvl}" if lvl else "no monitored city nearby"})
    ev.append({"rule": "Other reports nearby", "value": f["nearby"], "ok": f["nearby"] >= 2, "detail": f"{f['nearby']} other report(s) within 3 km in 12 h"})
    ev.append({"rule": "Not a re-used photo", "value": None, "ok": not f.get("duplicate"), "detail": "photo fingerprint is new" if not f.get("duplicate") else "duplicate fingerprint"})
    if hard or score < 0.35:
        verdict = "rejected"
    elif score >= 0.70 and f["nearby"] >= (1 if cnn is not None else 2):
        verdict = "verified"           # a single uncorroborated photo is never auto-verified
    else:
        verdict = "uncertain"
    return {"verdict": verdict, "score": round(score, 3), "hard_failures": hard, "evidence": ev}


def _ahash(img) -> str:
    g = img.convert("L").resize((8, 8))
    px = list(g.getdata())
    avg = sum(px) / 64
    return "".join("1" if p > avg else "0" for p in px)


def _hamming(a: str, b: str) -> int:
    return sum(x != y for x, y in zip(a, b))


def _nearest_city(lat: float, lon: float):
    best = None
    for r in hooks["rank_all"]():
        d = haversine_m(lat, lon, r["lat"], r["lon"]) / 1000
        if best is None or d < best[0]:
            best = (d, r)
    return best


@router.post("/api/reports")
async def submit_report(file: UploadFile = File(...), lat: float = Form(...), lon: float = Form(...), description: str = Form(""),
                        taken_at: Optional[str] = Form(None), actor=Depends(get_actor)):
    a = need(actor)
    from PIL import Image
    raw = await file.read()
    if len(raw) > 12 * 1024 * 1024:
        raise HTTPException(413, "Photo too large (max 12 MB)")
    try:
        img = Image.open(io.BytesIO(raw)).convert("RGB")
    except Exception:
        raise HTTPException(400, "That file is not a readable image")
    recent = db.one("select count(*) n from reports where user_id=? and created_at > ?", (a["id"], (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()))
    if recent["n"] >= 6:
        raise HTTPException(429, "Report limit reached (6 per hour). Try again later.")
    try:
        t_taken = datetime.fromisoformat(taken_at.replace("Z", "+00:00")) if taken_at else datetime.now(timezone.utc)
        if t_taken.tzinfo is None:
            t_taken = t_taken.replace(tzinfo=timezone.utc)
    except Exception:
        raise HTTPException(422, "taken_at must be an ISO date-time")
    age_h = (datetime.now(timezone.utc) - t_taken).total_seconds() / 3600
    h = _ahash(img)
    dup = any(_hamming(h, r["image_hash"]) <= 3 for r in db.q("select image_hash from reports where image_hash is not null"))
    cnn_p, cnn_v = None, None
    try:
        if hooks.get("classify"):
            res = hooks["classify"](img)
            if res:
                cnn_p, cnn_v = float(res["probabilities"]["Flood"]), res["verdict"]
    except Exception:
        pass
    near = _nearest_city(lat, lon)
    in_cov = near is not None and near[0] <= 60
    level = next((r["level"] for r in hooks["rank_all"]() if near and r["id"] == near[1]["id"]), None) if in_cov else None
    since = (datetime.now(timezone.utc) - timedelta(hours=12)).isoformat()
    nearby = sum(1 for r in db.q("select lat,lon from reports where created_at > ? and verdict != 'rejected'", (since,)) if haversine_m(lat, lon, r["lat"], r["lon"]) <= 3000)
    f = {"cnn_p": cnn_p, "age_h": age_h, "in_coverage": in_cov, "duplicate": dup, "nearby": nearby, "risk_level": level}
    res = verify_core(f, float(db.get_setting("report_fresh_hours")), float(db.get_setting("report_stale_hours")))
    rid = "r-" + hashlib.sha1(f"{a['id']}{time.time()}".encode()).hexdigest()[:8]
    db.run("insert into reports(id,user_id,lat,lon,taken_at,description,image_hash,image_name,cnn_p_flood,cnn_verdict,score,verdict,evidence,created_at) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
           (rid, a["id"], lat, lon, t_taken.isoformat(), description[:300], h, file.filename, cnn_p, cnn_v, res["score"], res["verdict"], json.dumps(res, ensure_ascii=False), db.now()))
    db.log(a, f"report_{res['verdict']}", "report", rid, {"score": res["score"], "hard": res["hard_failures"]})
    db.mirror("reports", {"id": rid, "lat": lat, "lon": lon, "verdict": res["verdict"], "score": res["score"]}, True)
    return {"id": rid, **res, "cnn": {"p_flood": cnn_p, "verdict": cnn_v}, "features": f}


@router.get("/api/reports")
def list_reports(actor=Depends(get_actor)):
    staff = actor and actor["role"] in STAFF
    rows = db.q("select r.id,r.lat,r.lon,r.taken_at,r.description,r.cnn_p_flood,r.score,r.verdict,r.evidence,r.overridden_by,r.created_at,r.user_id,u.name reporter "
                "from reports r join users u on u.id=r.user_id order by r.created_at desc limit 300")
    out = []
    for r in rows:
        if not staff and r["verdict"] == "rejected" and not (actor and r["user_id"] == actor["id"]):
            continue
        r["evidence"] = json.loads(r["evidence"] or "{}")
        if not staff:
            r["reporter"] = "Citizen"
        out.append(r)
    return out


class OverrideIn(BaseModel):
    verdict: str = Field(..., pattern="^(verified|uncertain|rejected)$")
    note: Optional[str] = Field(None, max_length=200)


@router.post("/api/reports/{rid}/override")
def override_report(rid: str, body: OverrideIn, actor=Depends(get_actor)):
    a = need(actor, "officer", "admin")
    db.run("update reports set verdict=?, overridden_by=? where id=?", (body.verdict, a["name"], rid))
    db.log(a, "report_override", "report", rid, {"verdict": body.verdict, "note": body.note})
    return {"ok": True}


@router.delete("/api/reports/{rid}")
def del_report(rid: str, actor=Depends(get_actor)):
    a = need(actor, "admin")
    db.run("delete from reports where id=?", (rid,))
    db.log(a, "report_removed", "report", rid)
    return {"ok": True}


def labelled_set(n: int = 80, seed: int = 2026) -> List[Dict]:
    """SIMULATED, labelled sample reports (half real, half fake), including hard and ambiguous cases. Used only for the
    report-verification metric; clearly labelled as simulated in the UI."""
    rnd = random.Random(seed)
    clip = lambda x: max(0.0, min(1.0, x))
    cases = []
    for i in range(n):
        real = i % 2 == 0
        if real:
            hard_real = rnd.random() < 0.18          # blurry / dark / few neighbours
            f = {"cnn_p": clip(rnd.gauss(0.55 if hard_real else 0.86, 0.2 if hard_real else 0.11)), "age_h": rnd.uniform(0, 30 if hard_real else 20),
                 "in_coverage": True, "duplicate": False, "nearby": max(0, int(rnd.gauss(0.4 if hard_real else 2.6, 1.2))),
                 "risk_level": rnd.choice(["Severe", "High", "High", "Moderate", "Moderate", "Low"] if hard_real else ["Severe", "High", "High", "Moderate"])}
        else:
            kind = rnd.choice(["old", "old_dup", "nonflood", "wrong_place", "convincing", "convincing", "stock"])
            f = {"cnn_p": clip(rnd.gauss(0.8, 0.12)), "age_h": rnd.uniform(0, 20), "in_coverage": True, "duplicate": False,
                 "nearby": max(0, int(rnd.gauss(0.5, 0.9))), "risk_level": rnd.choice(["Low", "Moderate", "High"])}
            if kind == "old":
                f["age_h"] = rnd.uniform(60, 500)
            elif kind == "old_dup":
                f["duplicate"] = True
            elif kind == "nonflood":
                f["cnn_p"] = clip(rnd.gauss(0.2, 0.15))
            elif kind == "wrong_place":
                f["in_coverage"], f["risk_level"] = False, None
            elif kind == "stock":
                f["cnn_p"] = clip(rnd.gauss(0.95, 0.04))
                f["nearby"] = 0
                f["risk_level"] = "Low"
            # "convincing": a good-looking photo with no neighbours at a calm place
        cases.append({"label": "real" if real else "fake", **f})
    return cases


def evaluate_reports() -> Dict:
    cases = labelled_set()
    cm = {r: {"verified": 0, "uncertain": 0, "rejected": 0} for r in ("real", "fake")}
    for c in cases:
        cm[c["label"]][verify_core(c)["verdict"]] += 1
    n = len(cases)
    correct = cm["real"]["verified"] + cm["fake"]["rejected"]
    decided = sum(cm[l][v] for l in cm for v in ("verified", "rejected"))
    return {"n": n, "confusion": cm, "accuracy_strict": round(correct / n, 3),
            "accuracy_decided": round(correct / decided, 3) if decided else None, "uncertain_share": round(1 - decided / n, 3),
            "fake_published_as_verified": cm["fake"]["verified"], "set": "simulated labelled sample set (seeded, 40 real / 40 fake incl. hard cases)"}


@router.get("/api/reports/evaluation")
def reports_eval():
    return evaluate_reports()


@router.get("/api/extent")
def extent(rise: float = 6.0, rate: float = 0.4):
    sim = twin.simulate(rise, rate)
    over = {r["tile_id"]: r for r in db.q("select * from tile_overrides")}
    ts = twin.tiles(sim)
    for t in ts:
        o = over.get(t["id"])
        if o:
            t.update(flooded=o["verdict"] == "flood", source="cnn-tile", cnn_p_flood=o["p_flood"], cnn_verdict=o["verdict"])
    reps = [r for r in db.q("select id,lat,lon,verdict from reports where verdict='verified'")]
    return {"bounds": twin.BOUNDS, "n": twin.N, "tile_cells": 8, "tiles": ts, "flooded_tiles": sum(t["flooded"] for t in ts), "total_tiles": len(ts),
            "verified_reports": reps, "rise_m": rise, "dem_source": twin.DEM_SOURCE}


@router.post("/api/extent/classify-tile")
async def classify_tile(tile_id: str = Form(...), file: UploadFile = File(...), actor=Depends(get_actor)):
    a = need(actor, *STAFF)
    from PIL import Image
    try:
        img = Image.open(io.BytesIO(await file.read())).convert("RGB")
    except Exception:
        raise HTTPException(400, "That file is not a readable image")
    if not hooks.get("classify"):
        raise HTTPException(503, "Image model is not available")
    res = hooks["classify"](img)
    if not res:
        raise HTTPException(503, "Image model is not available. Run: pip install torch torchvision open_clip_torch")
    v = "flood" if res["verdict"] == "flood" else "no_flood"
    db.run("insert into tile_overrides(tile_id,verdict,p_flood,by_user,created_at) values(?,?,?,?,?) on conflict(tile_id) do update set verdict=excluded.verdict,p_flood=excluded.p_flood,by_user=excluded.by_user,created_at=excluded.created_at",
           (tile_id, v, res["probabilities"]["Flood"], a["name"], db.now()))
    db.log(a, "tile_classified", "tile", tile_id, {"verdict": v})
    return {"tile_id": tile_id, "verdict": v, "p_flood": res["probabilities"]["Flood"], "uncertain": res["verdict"] == "uncertain"}


# =============================================================================== metrics (section 4.3 of the proposal)
def _pct(x: float) -> str:
    return f"{x * 100:.1f}%"


@router.get("/api/metrics")
def metrics():
    from cities import CITIES, FACTORS
    out = []
    # 1) high-risk detection: Kaggle test split numbers + live scoring of perturbed pilot-city cases
    ms = hooks["model_summary"]
    rnd = random.Random(7)
    tp = fp = fn = tn = 0
    keys = [f[0] for f in FACTORS]
    for _ in range(400):
        c = rnd.choice(CITIES)
        vals = {k: max(0, min(10, c["f"][k] + rnd.randint(-2, 2))) for k in keys}
        truth = sum(vals.values()) / 200 >= 0.55
        pred = hooks["predict"](vals, "Medium") >= 0.55
        tp += truth and pred; fp += (not truth) and pred; fn += truth and not pred; tn += (not truth) and not pred
    prec, rec = (tp / (tp + fp) if tp + fp else 0), (tp / (tp + fn) if tp + fn else 0)
    out.append({"id": "risk", "name": "High-risk area detection", "target": "Recall >= 85% and precision >= 75%",
                "measured": f"Kaggle test split: recall {_pct(ms['high_risk_recall'])}, precision {_pct(ms['high_risk_precision'])}. Pilot-city cases (400 perturbed presets): recall {_pct(rec)}, precision {_pct(prec)}",
                "status": "pass" if ms["high_risk_recall"] >= .85 and ms["high_risk_precision"] >= .75 and rec >= .85 and prec >= .75 else "fail",
                "note": "In this dataset the label is an exact weighted sum of the factors, so a linear model scores ~100%. Real flood data would be harder.",
                "evidence": {"tp": tp, "fp": fp, "fn": fn, "tn": tn}})
    # 2) CNN F1
    im = hooks["image_summary"]()
    f1 = im.get("flood_f1")
    out.append({"id": "cnn", "name": "Image flood detection", "target": "F1 >= 0.80",
                "measured": f"Flood F1 {f1:.3f}" + (f", held-out styles {_pct(im['test_accuracy'])}" if im.get("test_accuracy") is not None else "") + f" ({im.get('kind', im.get('arch', 'model'))})" if f1 is not None else "not available",
                "status": "pass" if f1 is not None and f1 >= 0.8 else "not_measured",
                "note": "Numbers come from your notebook run (data/image_model_summary.json). Test on your own photos before the demo."})
    # 3) alert approval gate
    ga = db.one("select count(*) n, sum(blocked) b from gate_attempts") or {"n": 0, "b": 0}
    unapproved = db.one("select count(*) n from deliveries d join alert_drafts a on a.id=d.draft_id where a.status not in ('approved','sent')")["n"]
    lat = db.q("select (julianday(sent_at)-julianday(approved_at))*86400 s from alert_drafts where sent_at is not null and approved_at is not null")
    lats = sorted(x["s"] for x in lat if x["s"] is not None)
    tr = db.one("select result from test_runs where kind='gate' order by id desc limit 1")
    selftest = json.loads(tr["result"]) if tr else None
    sent_s = (selftest or {}).get("p95_seconds")
    ok_gate = selftest and selftest["unapproved_blocked"] == selftest["unapproved_attempts"] and selftest["unapproved_attempts"] > 0 and (selftest.get("p95_seconds") or 99) < 10 and unapproved == 0
    out.append({"id": "gate", "name": "Alert delivery and approval", "target": "Under 10 s from approval to delivery; 100% of unapproved sends blocked",
                "measured": (f"Self-test: {selftest['unapproved_blocked']}/{selftest['unapproved_attempts']} unapproved sends blocked, p95 approval-to-delivery {selftest['p95_seconds']} s. " if selftest else "Self-test not run yet. ")
                            + f"Live log: {int(ga['b'] or 0)} blocked of {ga['n']} attempts; deliveries without approval: {unapproved}.",
                "status": "pass" if ok_gate else "not_measured",
                "note": "Delivery here is in-app + banner, and e-mail when RESEND_API_KEY is set. Otherwise e-mail is recorded as 'simulated'.",
                "evidence": {"selftest": selftest, "recorded_latencies_s": lats[-5:]}})
    # 4) report verification
    ev = evaluate_reports()
    out.append({"id": "reports", "name": "Report verification", "target": "Accuracy >= 85%",
                "measured": f"Strict accuracy {_pct(ev['accuracy_strict'])} on {ev['n']} labelled reports (uncertain counts as wrong); {_pct(ev['accuracy_decided'])} on decided ones; {ev['fake_published_as_verified']} fake(s) marked verified; uncertain share {_pct(ev['uncertain_share'])}",
                "status": "pass" if (ev["accuracy_decided"] or 0) >= 0.85 and ev["fake_published_as_verified"] / (ev["n"] / 2) <= 0.10 else "fail",
                "note": ev["set"] + ". Pass rule: accuracy on decided reports >= 85% and <= 10% of fakes marked verified. 'Uncertain' reports are routed to an officer, not auto-published, so strict accuracy is lower. Replace with real labelled photos when you collect them.", "evidence": ev})
    # 5) live data + prediction time
    t0 = time.time()
    hooks["rank_all"]()
    dash_s = time.time() - t0
    lc = db.one("select count(*) n, sum(ok) k, avg(seconds) s from live_calls")
    succ = (lc["k"] or 0) / lc["n"] if lc["n"] else None
    out.append({"id": "live", "name": "Live data and prediction", "target": ">= 95% of Open-Meteo requests succeed; under 5 s to a dashboard prediction",
                "measured": f"Prediction for all {len(CITIES)} cities: {dash_s:.2f} s. " + (f"Open-Meteo: {int(lc['k'] or 0)}/{lc['n']} calls ok ({_pct(succ)}), avg {lc['s']:.2f} s" if lc["n"] else "Open-Meteo not probed yet (needs internet): press 'Probe Open-Meteo'."),
                "status": ("pass" if succ is not None and succ >= .95 and dash_s < 5 else "fail") if succ is not None else "not_measured",
                "note": "The success rate can only be measured with internet access.", "evidence": {"dashboard_seconds": round(dash_s, 3)}})
    return out


@router.post("/api/metrics/selftest")
def selftest(actor=Depends(get_actor)):
    """Automated approval-gate test: 12 unapproved send attempts (must all be blocked) and 12 approve->deliver timings."""
    a = need(actor, *STAFF)
    blocked, secs = 0, []
    for i in range(12):
        did = f"d-selftest-{int(time.time() * 1000)}-{i}"
        db.run("insert into alert_drafts(id,city_id,city_name,severity,probability,title_en,title_ur,body_en,body_ur,status,drafted_by,created_at) values(?,?,?,?,?,?,?,?,?,'pending','selftest',?)",
               (did, "sukkur", "Sukkur", "High", 0.6, "SELFTEST", "SELFTEST", "Self-test draft (High, 60%) shelter", "ٹیسٹ", db.now()))
        try:
            _deliver(did, a, "selftest")
        except PermissionError:
            blocked += 1
        t0 = time.time()
        db.run("update alert_drafts set status='approved', approved_at=? where id=?", (db.now(), did))
        _deliver(did, a, "selftest")
        secs.append(time.time() - t0)
        db.run("delete from deliveries where draft_id=?", (did,))
        db.run("delete from alert_drafts where id=?", (did,))
    secs.sort()
    res = {"unapproved_attempts": 12, "unapproved_blocked": blocked, "approved_deliveries": 12, "p95_seconds": round(secs[int(0.95 * (len(secs) - 1))], 3), "max_seconds": round(secs[-1], 3), "at": db.now()}
    db.run("insert into test_runs(kind,result,created_at) values('gate',?,?)", (json.dumps(res), db.now()))
    db.log(a, "gate_selftest", "metrics", "", res)
    return res


@router.post("/api/metrics/live-probe")
def live_probe(actor=Depends(get_actor)):
    need(actor, *STAFF)
    from cities import CITIES
    n_ok = 0
    for c in CITIES[:6]:
        t0 = time.time()
        lv = hooks["live"](c["lat"], c["lon"], c["name"])
        ok = bool(lv.get("available") and not lv.get("weather_error"))
        n_ok += ok
        db.run("insert into live_calls(ok,seconds,what,created_at) values(?,?,?,?)", (int(ok), round(time.time() - t0, 3), c["id"], db.now()))
    return {"probed": 6, "ok": n_ok}


# =============================================================================== admin console
@router.get("/api/admin/users")
def admin_users(actor=Depends(get_actor)):
    need(actor, "admin", "officer")
    return [row_user(u) | {"created_at": u["created_at"]} for u in db.q("select * from users order by case role when 'admin' then 1 when 'officer' then 2 when 'analyst' then 3 when 'volunteer' then 4 else 5 end, name")]


class UserPatch(BaseModel):
    role: Optional[str] = Field(None, pattern="^(citizen|volunteer|officer|analyst|admin)$")
    active: Optional[bool] = None
    volunteer_verified: Optional[bool] = None


@router.patch("/api/admin/users/{uid}")
def admin_patch_user(uid: str, body: UserPatch, actor=Depends(get_actor)):
    a = need(actor, "admin", "officer")
    if a["role"] == "officer" and (body.role is not None or body.active is not None):
        raise HTTPException(403, "Officers can only verify volunteers. Roles are managed by admins.")
    if uid == a["id"] and (body.role not in (None, a["role"]) or body.active is False):
        raise HTTPException(409, "You cannot demote or deactivate yourself.")
    vals = {k: (int(v) if isinstance(v, bool) else v) for k, v in body.model_dump().items() if v is not None}
    if vals:
        db.run(f"update users set {', '.join(k + '=?' for k in vals)} where id=?", (*vals.values(), uid))
        db.log(a, "user_updated", "user", uid, vals)
    return {"ok": True}


@router.get("/api/admin/activity")
def activity(limit: int = 150, agent_only: bool = False, actor=Depends(get_actor)):
    need(actor, *STAFF)
    rows = db.q("select * from activity_log " + ("where actor like 'agent:%' " if agent_only else "") + "order by id desc limit ?", (min(limit, 500),))
    for r in rows:
        r["details"] = json.loads(r["details"] or "{}")
    return rows


@router.get("/api/admin/settings")
def admin_settings(actor=Depends(get_actor)):
    need(actor, *STAFF)
    return {k: db.get_setting(k) for k in db.DEFAULT_SETTINGS}


@router.put("/api/admin/settings")
def put_settings(body: Dict[str, Any], actor=Depends(get_actor)):
    a = need(actor, "admin")
    for k, v in body.items():
        if k not in db.DEFAULT_SETTINGS:
            raise HTTPException(422, f"Unknown setting {k}")
        db.set_setting(k, v)
    db.log(a, "settings_changed", "settings", "", body)
    return {"ok": True}


@router.get("/api/admin/summary")
def admin_summary(actor=Depends(get_actor)):
    need(actor, *STAFF)
    c = lambda sql: db.one(sql)["n"]
    return {"users": c("select count(*) n from users"), "by_role": db.q("select role, count(*) n from users group by role"),
            "pending_drafts": c("select count(*) n from alert_drafts where status='pending'"), "sent_alerts": c("select count(*) n from alert_drafts where status='sent'"),
            "rejected_drafts": c("select count(*) n from alert_drafts where status='rejected'"), "shelters": c("select count(*) n from shelters"),
            "verified_shelters": c("select count(*) n from shelters where verified=1"), "reports": db.q("select verdict, count(*) n from reports group by verdict"),
            "homes_evacuated": c("select count(*) n from homes where evacuated=1"), "patrols": c("select count(*) n from patrol_checkins where geo_ok=1"),
            "gate_blocked": db.one("select coalesce(sum(blocked),0) n from gate_attempts")["n"],
            "people_sheltered": db.one("select coalesce(sum(occupancy),0) n from shelters")["n"]}


@router.post("/api/admin/reseed")
def reseed(actor=Depends(get_actor)):
    a = need(actor, "admin")
    db.seed(force=True)
    db.log(a, "demo_data_reset", "system")
    return {"ok": True}
