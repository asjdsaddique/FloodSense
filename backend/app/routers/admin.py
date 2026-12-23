"""Admin console: users, roles, settings, audit log and data export."""
from __future__ import annotations

import json
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.core.auth import STAFF, get_actor, need, row_user
from app.db import database as db

router = APIRouter()

# =============================================================================== admin console
@router.get("/api/admin/users")
def admin_users(actor=Depends(get_actor)):
    need(actor, "admin", "officer")
    last = {r["user_id"]: r["t"] for r in db.q("select user_id, max(created_at) t from sessions group by user_id")}
    out = [row_user(u) | {"created_at": u["created_at"], "last_login": last.get(u["id"]), "login_via": "Password" if u.get("pw_hash") else "Google"}
            for u in db.q("select * from users order by case role when 'admin' then 1 when 'officer' then 2 when 'analyst' then 3 when 'volunteer' then 4 else 5 end, name")]
    order = ["admin", "officer", "analyst", "volunteer", "citizen"]
    return sorted(out, key=lambda x: (order.index(x["role"]) if x["role"] in order else 9, x["name"].lower()))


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
            "rejected_drafts": c("select count(*) n from alert_drafts where status='rejected' and coalesce(reject_reason,'')<>'cleared-for-demo'"), "pending_shelter_requests": c("select count(*) n from shelter_requests where status='pending'"), "shelters": c("select count(*) n from shelters"),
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

