"""Warning drafts written by the agent, officer approval gate, broadcasts, alert banners and inbox."""
from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.core.auth import STAFF, get_actor, need
from app.core.hooks import hooks
from app.db import database as db
from app.services.push_fcm import fcm_configured, fcm_send
from app.services import digital_twin as twin
from app.services import warning_agent as agents

router = APIRouter()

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


def deliver(draft_id: str, actor: Optional[Dict], via: str) -> Dict:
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
    res = deliver(draft_id, a, "approval")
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
        res = deliver(draft_id, a, "direct-send")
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
def draftdeliveries(draft_id: str, actor=Depends(get_actor)):
    need(actor, *STAFF)
    return db.q("select channel,status,count(*) n from deliveries where draft_id=? group by channel,status", (draft_id,))


