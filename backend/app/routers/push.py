"""Optional Firebase Cloud Messaging (phone push) channel."""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.core.auth import get_actor, need
from app.db import database as db

router = APIRouter()

# =============================================================================== Firebase Cloud Messaging (optional push channel)
# Set FIREBASE_PROJECT_ID and FIREBASE_SERVICE_ACCOUNT_JSON (raw JSON or base64 of it) to turn it on. Without them, push rows are
# recorded as "simulated". OneSignal (website side) and FCM are alternatives: configure one of them.
_fcm_cache: Dict[str, Any] = {"creds": None}


from app.services.push_fcm import fcm_configured, fcm_send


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

