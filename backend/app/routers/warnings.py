"""Warning drafts written by the agent, officer approval gate, broadcasts, alert banners and inbox."""
from __future__ import annotations

import hashlib
import json
import logging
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


def _run_iter(body: AgentRunIn, a: Dict):
    """Runs the agent team city by city and yields one event per step, so the screen can show results as they are made:
    start -> (working, trace*, result) for every city -> done. The normal endpoint just collects the same events."""
    yield {"type": "stage", "text": "Data in: reading the flood risk of every city"}
    ranked = hooks["rank_all"]()
    if body.city_ids:
        ranked = [r for r in ranked if r["id"] in body.city_ids]
    min_level = body.min_level or db.get_setting("agent_min_level")
    use_llm = bool(db.get_setting("use_llm_wording"))
    engine = "langgraph" if agents.HAVE_LANGGRAPH else "sequential"
    t_all = time.time()
    yield {"type": "start", "engine": engine, "min_level": min_level, "total": len(ranked)}
    out = []
    for i, r in enumerate(ranked):
        t0 = time.time()
        yield {"type": "working", "city": r["name"], "index": i, "total": len(ranked)}
        res = _run_city(r, body, a, min_level, use_llm)
        trace = res.pop("_trace", [])
        for step in trace:
            yield {"type": "trace", "city": r["name"], "agent": step["agent"], "action": step["action"], "detail": step["detail"]}
        res["ms"] = int((time.time() - t0) * 1000)
        out.append(res)
        yield {"type": "result", "index": i, "total": len(ranked), "result": res}
    yield {"type": "done", "engine": engine, "min_level": min_level, "results": out, "ms": int((time.time() - t_all) * 1000)}


def _run_city(r: Dict, body: AgentRunIn, a: Dict, min_level: str, use_llm: bool) -> Dict:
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
    trace = st.get("trace", [])
    for step in trace:
        db.log({"name": f"agent:{step['agent']}", "role": "agent"}, step["action"], "city", r["id"], step["detail"])
    if not st.get("warranted"):
        return {"city": r["name"], "result": "no_alert", "severity": st.get("severity"), "probability": risk["probability"], "_trace": trace}
    if not st.get("passed"):
        return {"city": r["name"], "result": "failed_verification", "checks": st.get("checks"), "_trace": trace}
    d = st["draft"]
    dup = db.one("select id from alert_drafts where city_id=? and severity=? and status in ('pending','approved','sent') and (expires_at is null or expires_at > ?)",
                 (d["city_id"], d["severity"], db.now()))
    if dup:
        return {"city": r["name"], "result": "duplicate_skipped", "draft_id": dup["id"], "severity": d["severity"], "probability": risk["probability"], "_trace": trace}
    did = "d-" + hashlib.sha1(f"{d['city_id']}{time.time()}".encode()).hexdigest()[:10]
    db.run("insert into alert_drafts(id,city_id,city_name,severity,probability,title_en,title_ur,body_en,body_ur,status,wording,agent_trace,checks,created_at)"
           " values(?,?,?,?,?,?,?,?,?,'pending',?,?,?,?)",
           (did, d["city_id"], d["city_name"], d["severity"], d["probability"], d["title_en"], d["title_ur"], d["body_en"], d["body_ur"],
            d["wording"], json.dumps(st["trace"], ensure_ascii=False), json.dumps(st["checks"], ensure_ascii=False), db.now()))
    db.log({"name": "agent:Planner", "role": "agent"}, "draft_created", "alert_draft", did, {"city": d["city_name"], "severity": d["severity"], "triggered_by": a["name"]})
    db.mirror("alert_drafts", {"id": did, "city_id": d["city_id"], "city_name": d["city_name"], "severity": d["severity"], "status": "pending",
                               "title_en": d["title_en"], "title_ur": d["title_ur"], "body_en": d["body_en"], "body_ur": d["body_ur"]}, True)
    return {"city": r["name"], "result": "draft_pending", "draft_id": did, "severity": d["severity"], "probability": risk["probability"], "_trace": trace}


@router.post("/api/agents/run")
def run_agents(body: AgentRunIn, actor=Depends(get_actor)):
    a = need(actor, *STAFF)
    final: Dict = {}
    for ev in _run_iter(body, a):
        if ev["type"] == "done":
            final = ev
    return {"engine": final.get("engine"), "min_level": final.get("min_level"), "results": final.get("results", [])}


@router.post("/api/agents/run/stream")
def run_agents_stream(body: AgentRunIn, actor=Depends(get_actor)):
    """Same as /api/agents/run, but answers one JSON line per step as soon as it is ready (newline-delimited JSON)."""
    from fastapi.responses import StreamingResponse
    a = need(actor, *STAFF)

    def gen():
        try:
            for ev in _run_iter(body, a):
                yield json.dumps(ev, ensure_ascii=False, default=str) + "\n"
        except Exception as e:                                            # noqa: BLE001
            logging.getLogger("floodsense").exception("agent stream failed")
            yield json.dumps({"type": "error", "message": f"{type(e).__name__}: {e}"}) + "\n"
    return StreamingResponse(gen(), media_type="application/x-ndjson", headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})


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
                       (draft_id, u["id"], "email", "simulated", "no mail provider configured (RESEND_API_KEY + RESEND_FROM) or demo address: not sent for real", db.now()))
                counts["email_simulated"] += 1
        # push (OneSignal): one message to every subscribed device tagged with this city, guests included
        try:
            from app.routers import broadcast as bc
            if bc._push_ready():
                pr = bc._onesignal({"title": f"{d['title_en']} | {d['title_ur']}", "body": d["body_en"], "city_id": d.get("city_id"), "severity": d["severity"]}, os.environ.get("SITE_URL", ""))
                counts["push"] = int(pr.get("recipients") or 0)      # OneSignal does not give the count when it accepts a message
                counts["push_accepted"] = 1 if pr.get("ok") else 0
                if not pr.get("ok"):
                    counts["push_failed"] = 1
            else:
                counts["push_simulated"] = 1
        except Exception:                                                                    # noqa: BLE001
            counts["push_failed"] = 1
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
    """Resend is the only e-mail provider."""
    from app.services import mailer
    return mailer.provider()


def _send_mail(kind: str, to: str, d: Dict) -> tuple:
    from app.services import mailer
    return mailer.send_alert(to, f"[{str(d.get('severity') or 'warning').upper()}] {d['title_en']}", d["title_en"], d["body_en"], d.get("severity") or "warning",
                             d.get("city_name"), d.get("approved_at") or d.get("created_at"), d.get("title_ur"), d.get("body_ur"),
                             (d.get("probability") or 0) * (100 if (d.get("probability") or 0) <= 1 else 1) or None)


class MailTestIn(BaseModel):
    to: Optional[str] = Field(None, max_length=200)


@router.post("/api/email/test")
def email_test(body: MailTestIn, actor=Depends(get_actor)):
    a = need(actor, "officer", "admin")
    kind = _mailer()
    if not kind:
        raise HTTPException(503, "No mail provider configured on the API. Set RESEND_API_KEY and RESEND_FROM on Railway.")
    to = body.to or a.get("email")
    if not to:
        raise HTTPException(422, "No recipient: give an address or sign in with an account that has an e-mail.")
    ok, why = _send_mail(kind, to, {"title_en": "FloodSense test e-mail", "title_ur": "فلڈ سینس ٹیسٹ ای میل", "body_en": "E-mail alerts are working.", "body_ur": "ای میل الرٹس کام کر رہے ہیں۔", "severity": "info"})
    if not ok:
        raise HTTPException(502, why)
    return {"ok": True, "provider": kind, "to": to}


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


@router.post("/api/alerts/clear-all")
def clear_all(actor=Depends(get_actor)):
    """Demo reset: make every existing alert disappear (drafts waiting, approved banners, admin broadcasts) so the agents can find them
    again live. Nothing is deleted: rows are marked cleared and the action is written to the audit log."""
    a = need(actor, "officer", "admin")
    t = db.now()
    pend = db.one("select count(*) n from alert_drafts where status='pending'")["n"]
    live = db.one("select count(*) n from alert_drafts where status in ('approved','sent') and (expires_at is null or expires_at>?) and coalesce(reject_reason,'')<>'cleared-for-demo'", (t,))["n"]
    bc = db.one("select count(*) n from broadcasts where cleared=0")["n"]
    db.run("update alert_drafts set status='rejected', reviewed_by=?, reviewed_at=?, reject_reason='cleared-for-demo' where status='pending'", (a["name"], t))
    db.run("update alert_drafts set expires_at=?, reject_reason='cleared-for-demo' where status in ('approved','sent') and coalesce(reject_reason,'')<>'cleared-for-demo'", (t,))
    db.run("update broadcasts set cleared=1, expires_at=? where cleared=0", (t,))
    db.log(a, "alerts_cleared_for_demo", "alert_draft", "*", {"pending": pend, "live": live, "broadcasts": bc})
    return {"ok": True, "pending_cleared": pend, "live_cleared": live, "broadcasts_cleared": bc}


@router.get("/api/alerts/banners")
def banners():
    rows = db.q("select id,city_id,city_name,severity,probability,title_en,title_ur,body_en,body_ur,approved_at,expires_at from alert_drafts "
                "where status in ('approved','sent') and (expires_at is null or expires_at > ?) order by approved_at desc limit 10", (db.now(),))
    return rows


@router.get("/api/alerts/inbox")
def inbox(actor=Depends(get_actor)):
    a = need(actor)
    return db.q("select d.id,d.draft_id,d.detail as body,d.created_at,d.read_at,a.title_en,a.title_ur,a.severity,a.city_name from deliveries d "
                "join alert_drafts a on a.id=d.draft_id where d.user_id=? and d.channel='in_app' and coalesce(a.reject_reason,'')<>'cleared-for-demo' order by d.created_at desc limit 50", (a["id"],))


@router.post("/api/alerts/inbox/read")
def inbox_read(actor=Depends(get_actor)):
    a = need(actor)
    db.run("update deliveries set read_at=? where user_id=? and channel='in_app' and read_at is null", (db.now(), a["id"]))
    return {"ok": True}


@router.get("/api/alerts/deliveries/{draft_id}")
def draftdeliveries(draft_id: str, actor=Depends(get_actor)):
    need(actor, *STAFF)
    return db.q("select channel,status,count(*) n from deliveries where draft_id=? group by channel,status", (draft_id,))


