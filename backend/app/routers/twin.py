"""Flood digital twin and personal evacuation planner."""
from __future__ import annotations

import hashlib
import json
import time

from typing import Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from crypto_fields import encrypt
from app.core.auth import get_actor, need
from app.db import database as db
from app.routers.shelters import public_shelters
from app.services import digital_twin as twin
from app.services import elevation as elev

router = APIRouter()


_TERRAINS: Dict[str, twin.Terrain] = {}


def get_terrain(lat: Optional[float], lon: Optional[float], size_km: float = 20.0, river_lat: Optional[float] = None, river_lon: Optional[float] = None,
                name: Optional[str] = None, fallback_pilot: bool = False) -> twin.Terrain:
    """Terrain for a chosen place: a real Copernicus DEM window (anywhere in Pakistan), or the Sukkur demo terrain when no place is given.
    fallback_pilot: if the elevation service is unreachable and the place is inside the demo district, use the demo terrain."""
    if lat is None or lon is None:
        return twin.PILOT_TERRAIN
    if not (23.0 <= lat <= 38.0 and 60.0 <= lon <= 78.0):
        raise HTTPException(422, "Choose a place inside Pakistan.")
    size = max(10.0, min(40.0, float(size_km or 20.0)))
    rp = (round(river_lat, 4), round(river_lon, 4)) if river_lat is not None and river_lon is not None else None
    key = f"{elev.snap(lat)}|{elev.snap(lon)}|{size}|{rp}"
    t = _TERRAINS.get(key)
    if t is None:
        try:
            dem, geom = elev.fetch_grid(lat, lon, size, 32)
        except elev.ElevationError as e:
            if fallback_pilot and twin.PILOT_TERRAIN.cell(lat, lon):
                return twin.PILOT_TERRAIN
            raise HTTPException(503, f"{e} Try again in a moment, or use the Sukkur demo terrain.")
        t = twin.build_terrain((name or f"Area near {lat:.2f}, {lon:.2f}")[:80], elev.snap(lat), elev.snap(lon), dem, geom, rp)
        if len(_TERRAINS) > 24:
            _TERRAINS.pop(next(iter(_TERRAINS)))
        _TERRAINS[key] = t
    return t


def _in_area(rows, T: twin.Terrain):
    """Only shelters inside the terrain window belong on its map."""
    b = T.bounds
    return [s for s in rows if b["south"] <= s["lat"] <= b["north"] and b["west"] <= s["lon"] <= b["east"]]


# =============================================================================== F3: digital twin + planner
@router.get("/api/twin/terrain")
def terrain(area_lat: Optional[float] = None, area_lon: Optional[float] = None, size_km: float = 20.0, river_lat: Optional[float] = None,
            river_lon: Optional[float] = None, name: Optional[str] = None):
    T = get_terrain(area_lat, area_lon, size_km, river_lat, river_lon, name)
    sim = twin.simulate(0.0, 0.3, T)
    g = twin.grid_payload(sim, with_dem=True)
    g.pop("depth"), g.pop("arrival_h")
    g["area"] = {"id": T.id, "name": T.name, "lat": T.lat, "lon": T.lon, "custom": T is not twin.PILOT_TERRAIN, "size_km": round(T.n * T.cell_m / 1000.0, 1),
                 "river_cells": int(T.river.sum()), "elev_min": round(float(T.dem.min()), 1), "elev_max": round(float(T.dem.max()), 1)}
    g["pilot"] = twin.PILOT
    g["shelters"] = _in_area(public_shelters(), T)
    return g


SCENARIO_RISE = {"Low": 2.0, "Moderate": 4.0, "High": 6.0, "Severe": 9.0}      # river rise (m) used for each flood-risk level


def _hav(a, b, c, d):
    import math
    p = math.pi / 180
    x = math.sin((c - a) * p / 2) ** 2 + math.cos(a * p) * math.cos(c * p) * math.sin((d - b) * p / 2) ** 2
    return 12742 * math.asin(math.sqrt(x))


def _place(area_lat, area_lon, name):
    if area_lat is not None and area_lon is not None:
        return area_lat, area_lon, (name or f"Area near {area_lat:.2f}, {area_lon:.2f}")
    return twin.PILOT["lat"], twin.PILOT["lon"], (name or "Sukkur")


def _risk(lat, lon, label):
    """Flood-risk level of the place from the risk model (a searched place uses the factor scores of the nearest listed city)."""
    from app.routers.forecast import WeekIn, _resolve
    from app.services.risk_model import level_for, run_model
    city = _resolve(WeekIn(lat=lat, lon=lon, name=label))
    p = run_model(city["f"], city.get("level", "Medium"))
    lv = level_for(p)
    return {"probability": round(p, 4), "level": lv["level"], "color": lv["color"], "estimated_from": city.get("estimated_from"), "rise_m": SCENARIO_RISE[lv["level"]]}


def _shelter_rows(lat, lon, sim=None):
    rows = []
    for s in public_shelters():
        d = _hav(lat, lon, s["lat"], s["lon"])
        if d > 80:
            continue
        i = twin.impact_at(sim, s["lat"], s["lon"]) if sim is not None else {}
        rows.append({"id": s["id"], "name": s["name"], "lat": s["lat"], "lon": s["lon"], "distance_km": round(d, 1), "free": max(0, s["capacity"] - s["occupancy"]),
                     "condition": s.get("condition"), "checked": sim is not None, "in_area": bool(i.get("in_model")), "floods": bool(i.get("floods")), "arrival_h": i.get("arrival_h")})
    rows.sort(key=lambda x: x["distance_km"])
    return rows[:8]


def _build(T, lat, lon, label, risk):
    sim = twin.simulate(risk["rise_m"], 0.4, T)
    g = twin.grid_payload(sim, with_dem=True)
    g["area"] = {"id": T.id, "name": label, "lat": T.lat, "lon": T.lon, "custom": T is not twin.PILOT_TERRAIN, "size_km": round(T.n * T.cell_m / 1000.0, 1),
                 "river_cells": int(T.river.sum()), "elev_min": round(float(T.dem.min()), 1), "elev_max": round(float(T.dem.max()), 1)}
    g["risk"] = risk
    g["shelters"] = _shelter_rows(lat, lon, sim)
    return g


@router.get("/api/twin/overview")
def overview(area_lat: Optional[float] = None, area_lon: Optional[float] = None, name: Optional[str] = None, size_km: float = 20.0,
             river_lat: Optional[float] = None, river_lon: Optional[float] = None):
    """Everything the twin page needs in one call (terrain, risk level, flood scenario chosen from the level, flood extent, nearest shelters)."""
    lat, lon, label = _place(area_lat, area_lon, name)
    T = get_terrain(area_lat, area_lon, size_km, river_lat, river_lon, label)
    return _build(T, lat, lon, label, _risk(lat, lon, label))


@router.get("/api/twin/stream")
def stream(area_lat: Optional[float] = None, area_lon: Optional[float] = None, name: Optional[str] = None, size_km: float = 20.0,
           river_lat: Optional[float] = None, river_lon: Optional[float] = None):
    """Same answer as /overview, sent in stages (one JSON line each) so the page can show the risk level and shelters at once
    while the slower terrain download and simulation finish."""
    from fastapi.responses import StreamingResponse

    def gen():
        def ev(o):
            return json.dumps(o, ensure_ascii=False) + "\n"
        try:
            lat, lon, label = _place(area_lat, area_lon, name)
            yield ev({"type": "stage", "step": 1, "text": "Reading the flood risk of this place"})
            risk = _risk(lat, lon, label)
            yield ev({"type": "risk", "name": label, "lat": lat, "lon": lon, "risk": risk, "shelters": _shelter_rows(lat, lon)})
            yield ev({"type": "stage", "step": 2, "text": "Reading the ground height (the first visit to a place takes a few seconds)"})
            T = get_terrain(area_lat, area_lon, size_km, river_lat, river_lon, label)
            yield ev({"type": "stage", "step": 3, "text": "Simulating the flood"})
            yield ev({"type": "result", "data": _build(T, lat, lon, label, risk)})
        except HTTPException as e:
            yield ev({"type": "error", "message": str(e.detail)})
        except Exception as e:                                                  # noqa: BLE001
            yield ev({"type": "error", "message": f"{type(e).__name__}: {e}"})
    return StreamingResponse(gen(), media_type="application/x-ndjson", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/api/twin/simulate")
def simulate(rise: float = 6.0, rate: float = 0.4, area_lat: Optional[float] = None, area_lon: Optional[float] = None, size_km: float = 20.0,
             river_lat: Optional[float] = None, river_lon: Optional[float] = None):
    T = get_terrain(area_lat, area_lon, size_km, river_lat, river_lon)
    t0 = time.time()
    sim = twin.simulate(rise, rate, T)
    g = twin.grid_payload(sim, with_dem=False)
    g["seconds"] = round(time.time() - t0, 3)
    imp = []
    for s in _in_area(public_shelters(), T):
        i = twin.impact_at(sim, s["lat"], s["lon"])
        imp.append({"id": s["id"], "floods": i.get("floods"), "arrival_h": i.get("arrival_h")})
    g["shelter_impact"] = imp
    return g


@router.get("/api/twin/impact")
def impact(lat: float, lon: float, rise: float = 6.0, rate: float = 0.4, area_lat: Optional[float] = None, area_lon: Optional[float] = None,
           size_km: float = 20.0, river_lat: Optional[float] = None, river_lon: Optional[float] = None):
    T = get_terrain(area_lat, area_lon, size_km, river_lat, river_lon)
    return twin.impact_at(twin.simulate(rise, rate, T), lat, lon)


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
    size_km: float = Field(20.0, ge=10, le=40)
    demo: bool = False                # True = use the Sukkur demo terrain instead of the real elevation around the home


@router.post("/api/plan")
def make_plan(body: PlanIn, actor=Depends(get_actor)):
    T = twin.PILOT_TERRAIN if body.demo else get_terrain(body.lat, body.lon, body.size_km, fallback_pilot=True)
    sim = twin.simulate(body.rise, body.rate, T)
    shelters = db.q("select * from shelters where verified=1")
    plan = twin.plan_evacuation(sim, body.lat, body.lon, body.household.model_dump(), shelters)
    if actor and body.save and plan.get("ok"):
        pid = "p-" + hashlib.sha1(f"{actor['id']}{time.time()}".encode()).hexdigest()[:8]
        db.run("insert into evac_plans(id,user_id,household,plan,created_at) values(?,?,?,?,?)", (pid, actor["id"], encrypt(json.dumps(body.household.model_dump())), json.dumps(plan, ensure_ascii=False), db.now()))
        plan["id"] = pid
        db.log(actor, "plan_created", "evac_plan", pid, {"status": plan["status"], "shelter": plan["shelter"]["name"]})
    return plan


@router.get("/api/plans")
def my_plans(actor=Depends(get_actor)):
    a = need(actor)
    return [{"id": r["id"], "created_at": r["created_at"], "household": json.loads(r["household"]), "plan": json.loads(r["plan"])}
            for r in db.q("select * from evac_plans where user_id=? order by created_at desc limit 10", (a["id"],))]


