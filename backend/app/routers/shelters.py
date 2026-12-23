"""Verified shelters, capacity, QR check-in and Home-Watch patrols."""
from __future__ import annotations

import hashlib
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from crypto_fields import encrypt
from app.core.auth import get_actor, need
from app.db import database as db
from app.services.geo import haversine_m

router = APIRouter()

# =============================================================================== F4: shelters + Home-Watch
def public_shelters(staff: bool = False) -> List[Dict]:
    """Shelters added by an officer or admin are verified at once, and only verified shelters are shown to the public.
    Places held for approved requests count as occupied until the family arrives or the hold ends."""
    from app.routers.shelter_requests import held_by_shelter
    rows = db.q("select id,name,lat,lon,capacity,occupancy,food_ok,water_ok,medical,women_children,accessible,livestock,condition,verified,verified_at,contact,note,updated_at from shelters "
                + ("" if staff else "where verified=1 ") + "order by name")
    held = held_by_shelter()
    for r in rows:
        r["held"] = held.get(r["id"], 0)
        r["occupancy"] = min(r["capacity"], r["occupancy"] + r["held"])
    return rows


@router.get("/api/shelters")
def shelters(actor=Depends(get_actor)):
    staff = bool(actor and actor["role"] in ("officer", "admin"))
    rows = public_shelters(staff)
    if staff:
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
    if not (23.0 <= body.lat <= 37.5 and 60.0 <= body.lon <= 77.5):
        raise HTTPException(422, "That point is outside Pakistan. Click the map to choose the shelter's place again.")
    db.run("insert into shelters(id,name,lat,lon,capacity,food_ok,water_ok,medical,women_children,accessible,livestock,contact,note,token,updated_at,verified,verified_by,verified_at) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?)",
           (sid, body.name, body.lat, body.lon, body.capacity, int(body.food_ok), int(body.water_ok), int(body.medical), int(body.women_children), int(body.accessible),
            int(body.livestock), body.contact, body.note, secrets.token_urlsafe(9), db.now(), a["name"], db.now()))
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
    db.run("update shelter_requests set status='arrived', decided_at=? where shelter_id=? and user_id=? and status='approved'", (db.now(), s["id"], a["id"]))   # the held places are now really occupied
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
    db.run("insert into shelter_reports(shelter_id,user_id,kind,note,created_at) values(?,?,?,?,?)", (sid, a["id"], body.kind, encrypt(body.note), db.now()))
    db.run(f"update shelters set {col}=?, updated_at=? where id=?", (val, db.now(), sid))
    db.log(a, "shelter_condition_report", "shelter", sid, {"kind": body.kind})
    return {"ok": True}


@router.get("/api/shelters/{sid}/reports")
def shelter_reports(sid: str):
    return db.q("select r.kind,r.note,r.created_at,u.name from shelter_reports r join users u on u.id=r.user_id where shelter_id=? order by r.created_at desc limit 20", (sid,))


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


