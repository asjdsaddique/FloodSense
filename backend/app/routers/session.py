"""Who am I: demo users, current user, language/city/alerts preferences."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.core.auth import DEMO_AUTH, get_actor, need, row_user
from app.db import database as db

router = APIRouter()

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



