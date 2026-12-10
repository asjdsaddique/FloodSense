"""Flood digital twin and personal evacuation planner."""
from __future__ import annotations

import hashlib
import json
import time

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.core.auth import get_actor, need
from app.db import database as db
from app.routers.shelters import public_shelters
from app.services import digital_twin as twin

router = APIRouter()


def _in_district(rows):
    """The twin is one pilot district: only shelters inside its terrain grid (not the demo shelters of other cities) belong on its map."""
    b = twin.BOUNDS
    return [s for s in rows if b["south"] <= s["lat"] <= b["north"] and b["west"] <= s["lon"] <= b["east"]]

# =============================================================================== F3: digital twin + planner
@router.get("/api/twin/terrain")
def terrain():
    sim = twin.simulate(0.0, 0.3)
    g = twin.grid_payload(sim, with_dem=True)
    g.pop("depth"), g.pop("arrival_h")
    g["pilot"] = twin.PILOT
    g["shelters"] = _in_district(public_shelters())
    return g


@router.get("/api/twin/simulate")
def simulate(rise: float = 6.0, rate: float = 0.4):
    t0 = time.time()
    sim = twin.simulate(rise, rate)
    g = twin.grid_payload(sim, with_dem=False)
    g["seconds"] = round(time.time() - t0, 3)
    imp = []
    for s in _in_district(public_shelters()):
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
    shelters = db.q("select * from shelters where verified=1")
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


