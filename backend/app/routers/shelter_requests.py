"""Nearest shelters (no login) and place requests: a family asks for places, an officer or admin approves or rejects, the family is told by
e-mail and push. An approved request holds the places for RESERVATION_HOURS; the held places count as occupied until the family arrives
(QR check-in or an officer pressing "Arrived") or the hold runs out."""
from __future__ import annotations

import logging
import math
import os
import re
import secrets
import threading
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from crypto_fields import encrypt
from app.core.auth import STAFF, get_actor, need
from app.db import database as db
from app.routers import accounts
from app.services.geo import haversine_m

router = APIRouter()
log = logging.getLogger("floodsense")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]{2,}$")
HOLD_H = lambda: float(os.environ.get("RESERVATION_HOURS", "12") or 12)      # noqa: E731
FAC = {"food_ok": "food", "water_ok": "water", "medical": "medical help", "women_children": "women and children area", "accessible": "wheelchair access", "livestock": "livestock pen"}


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat()


def expire_holds() -> None:
    """Approved requests whose hold ran out stop counting as occupied."""
    db.run("update shelter_requests set status='released', reason=coalesce(reason,'hold expired') where status='approved' and hold_until is not null and hold_until<?", (db.now(),))


def held_by_shelter() -> Dict[str, int]:
    expire_holds()
    return {r["shelter_id"]: int(r["n"] or 0) for r in db.q("select shelter_id, sum(places) n from shelter_requests where status='approved' group by shelter_id")}


def _free(s: Dict, held: Dict[str, int]) -> int:
    return max(0, int(s["capacity"]) - int(s["occupancy"]) - held.get(s["id"], 0))


def _score(s: Dict, d_km: float, need_: Dict, free: int, people: int) -> float:
    """Lower is better: distance, plus a penalty for each facility the household needs that the shelter lacks, plus a penalty when it is nearly full."""
    pen = 0.0
    for k in ("medical", "women_children", "accessible", "livestock"):
        if need_.get(k) and not s.get(k):
            pen += 6.0
    if not s.get("food_ok"): pen += 3.0
    if not s.get("water_ok"): pen += 3.0
    if s["condition"] == "limited": pen += 2.0
    if free < people: pen += 25.0
    return d_km + pen


@router.get("/api/shelters/nearest")
def nearest(lat: float, lon: float, people: int = 1, children: int = 0, elderly: int = 0, disabled: int = 0, livestock: int = 0, vehicle: bool = False, limit: int = 3):
    """Top shelters closest to a point that are verified (added by an officer or admin), open and have room. No sign-in needed."""
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise HTTPException(422, "Pick a place on the map first.")
    held = held_by_shelter()
    need_ = {"medical": elderly > 0 or disabled > 0, "accessible": disabled > 0, "women_children": children > 0, "livestock": livestock > 0}
    out = []
    for s in db.q("select id,name,lat,lon,capacity,occupancy,food_ok,water_ok,medical,women_children,accessible,livestock,condition,contact,note from shelters where verified=1 and condition in ('open','limited')"):
        free = _free(s, held)
        if free <= 0:
            continue
        d = haversine_m(lat, lon, s["lat"], s["lon"]) / 1000.0
        road = d * 1.3                                                       # a road is longer than the straight line
        speed = 35.0 if vehicle else 4.0                                     # km/h by car or on foot
        missing = [FAC[k] for k in ("medical", "women_children", "accessible", "livestock") if need_.get(k) and not s.get(k)]
        out.append({**s, "free": free, "distance_km": round(d, 2), "road_km": round(road, 2), "eta_min": int(round(road / speed * 60)), "fits": free >= people,
                    "missing": missing, "_s": _score(s, d, need_, free, people)})
    out.sort(key=lambda r: r["_s"])
    for i, r in enumerate(out):
        r.pop("_s"); r["rank"] = i + 1
    return {"people": people, "results": out[: max(1, min(limit, 10))], "searched": len(out)}


class ReqIn(BaseModel):
    shelter_id: str
    name: str = Field(..., min_length=2, max_length=80)
    phone: str = Field(..., min_length=7, max_length=24)
    email: Optional[str] = Field(None, max_length=120)
    people: int = Field(..., ge=1, le=60)
    needs: Optional[str] = Field(None, max_length=200)
    note: Optional[str] = Field(None, max_length=300)
    device_id: Optional[str] = Field(None, min_length=12, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


@router.post("/api/shelter-requests")
def create_request(body: ReqIn, request: Request, actor=Depends(get_actor)):
    """Anyone can ask (no login needed). The request waits for an officer or admin."""
    accounts._throttle("shreq:" + accounts._ip(request), limit=12, window=3600)
    if body.email and not EMAIL_RE.match(body.email.strip()):
        raise HTTPException(422, "That e-mail address does not look right.")
    s = db.one("select id,name,capacity,occupancy,condition,verified from shelters where id=?", (body.shelter_id,))
    if not s or not s["verified"]:
        raise HTTPException(404, "That shelter is not available.")
    if s["condition"] not in ("open", "limited"):
        raise HTTPException(409, "This shelter is not taking people now. Please choose another one.")
    free = _free(s, held_by_shelter())
    if body.people > free:
        raise HTTPException(409, f"Only {free} places are free here. Please choose another shelter or a smaller group.")
    who = actor["id"] if actor else None
    key, args = ("user_id=?", (who,)) if who else ("device_id=?", (body.device_id or "-",))
    if (db.one(f"select count(*) n from shelter_requests where status='pending' and {key}", args) or {"n": 0})["n"] >= 3:
        raise HTTPException(429, "You already have 3 requests waiting. Please wait for an answer.")
    if db.one(f"select 1 x from shelter_requests where status='pending' and shelter_id=? and {key}", (body.shelter_id, *args)):
        raise HTTPException(409, "You already asked this shelter. Please wait for an answer.")
    rid = "r-" + secrets.token_hex(4)
    db.run("insert into shelter_requests(id,shelter_id,device_id,user_id,name,phone,email,people,needs,note,created_at) values(?,?,?,?,?,?,?,?,?,?,?)",
           (rid, body.shelter_id, body.device_id, who, encrypt(body.name.strip()), encrypt(body.phone.strip()), (body.email or "").strip() or None, body.people, encrypt(body.needs), encrypt(body.note), db.now()))
    db.log({"name": body.name.strip(), "role": "citizen"}, "shelter_request_created", "shelter_request", rid, {"shelter": s["name"], "people": body.people})
    return {"ok": True, "id": rid, "shelter": s["name"]}


def _row(r: Dict) -> Dict:
    return {k: r[k] for k in r.keys() if k not in ("device_id",)} | {"has_device": bool(r.get("device_id"))}


@router.get("/api/shelter-requests/mine")
def my_requests(device_id: Optional[str] = None, actor=Depends(get_actor)):
    """A family sees the answer to its requests (by device when not signed in, by account when signed in)."""
    held_by_shelter()
    parts, args = [], []
    if actor:
        parts.append("r.user_id=?"); args.append(actor["id"])
    if device_id and re.fullmatch(r"[A-Za-z0-9_-]{12,64}", device_id):
        parts.append("r.device_id=?"); args.append(device_id)
    if not parts:
        return []
    rows = db.q("select r.id,r.shelter_id,s.name shelter_name,s.lat,s.lon,s.contact,r.people,r.status,r.places,r.reason,r.hold_until,r.created_at,r.decided_at,r.progress,r.progress_at,r.user_seen,r.decided_by "
                f"from shelter_requests r join shelters s on s.id=r.shelter_id where ({' or '.join(parts)}) order by r.created_at desc limit 20", tuple(args))
    return rows


@router.post("/api/shelter-requests/{rid}/cancel")
def cancel_request(rid: str, device_id: Optional[str] = None, actor=Depends(get_actor)):
    r = db.one("select * from shelter_requests where id=?", (rid,))
    if not r or not ((actor and r["user_id"] == actor["id"]) or (device_id and r["device_id"] == device_id)):
        raise HTTPException(404, "Request not found")
    if r["status"] not in ("pending", "approved"):
        raise HTTPException(409, "This request is already closed.")
    db.run("update shelter_requests set status='cancelled', decided_at=?, staff_seen=0 where id=?", (db.now(), rid))
    return {"ok": True}


# ----------------------------------------------------------------------------- officers and admins
@router.get("/api/admin/shelter-requests")
def queue(status: Optional[str] = None, actor=Depends(get_actor)):
    need(actor, "officer", "admin")
    held = held_by_shelter()
    rows = db.q("select r.*, s.name shelter_name, s.capacity, s.occupancy, s.condition, s.lat, s.lon from shelter_requests r join shelters s on s.id=r.shelter_id "
                + ("where r.status=? " if status else "") + "order by case r.status when 'pending' then 0 when 'approved' then 1 else 2 end, r.created_at desc limit 200", (status,) if status else ())
    for r in rows:
        r["free"] = max(0, r["capacity"] - r["occupancy"] - held.get(r["shelter_id"], 0) + (r["places"] if r["status"] == "approved" else 0))
        r["device"] = bool(r.pop("device_id", None))
    return rows


class DecideIn(BaseModel):
    approve: bool
    places: Optional[int] = Field(None, ge=1, le=200)
    reason: Optional[str] = Field(None, max_length=200)


@router.post("/api/admin/shelter-requests/{rid}/decide")
def decide(rid: str, body: DecideIn, actor=Depends(get_actor)):
    a = need(actor, "officer", "admin")
    r = db.one("select * from shelter_requests where id=?", (rid,))
    if not r:
        raise HTTPException(404, "Request not found")
    if r["status"] != "pending":
        raise HTTPException(409, f"Already {r['status']}.")
    s = db.one("select * from shelters where id=?", (r["shelter_id"],))
    places, hold = 0, None
    if body.approve:
        places = body.places or r["people"]
        free = _free(s, held_by_shelter())
        if s["condition"] in ("closed", "full") or places > free:
            raise HTTPException(409, f"Only {free} places are free in {s['name']}. Lower the number or reject.")
        hold = _iso(datetime.now(timezone.utc) + timedelta(hours=HOLD_H()))
    db.run("update shelter_requests set status=?, places=?, decided_by=?, decided_at=?, reason=?, hold_until=?, staff_seen=1, user_seen=0, progress=null where id=?",
           ("approved" if body.approve else "rejected", places, a["name"], db.now(), (body.reason or "").strip() or None, hold, rid))
    db.log(a, "shelter_request_approved" if body.approve else "shelter_request_rejected", "shelter_request", rid, {"shelter": s["name"], "places": places, "people": r["people"]})
    threading.Thread(target=_tell, args=(rid,), daemon=True).start()            # e-mail and push without making the officer wait
    return {"ok": True, "status": "approved" if body.approve else "rejected", "places": places, "hold_until": hold}


class StatusIn(BaseModel):
    status: str = Field(..., pattern="^(arrived|released)$")


@router.post("/api/admin/shelter-requests/{rid}/status")
def set_status(rid: str, body: StatusIn, actor=Depends(get_actor)):
    """Arrived: the family is in the shelter (the held places become occupied). Released: give the held places back."""
    a = need(actor, "officer", "admin")
    r = db.one("select * from shelter_requests where id=?", (rid,))
    if not r or r["status"] != "approved":
        raise HTTPException(409, "Only an approved request can be changed.")
    if body.status == "arrived":
        s = db.one("select * from shelters where id=?", (r["shelter_id"],))
        occ = min(s["capacity"], s["occupancy"] + r["places"])
        cond = "full" if occ >= s["capacity"] else s["condition"]
        db.run("update shelters set occupancy=?, condition=?, updated_at=? where id=?", (occ, cond, db.now(), s["id"]))
    db.run("update shelter_requests set status=?, decided_at=?, user_seen=0, staff_seen=1 where id=?", (body.status, db.now(), rid))
    db.log(a, "shelter_request_" + body.status, "shelter_request", rid, {"places": r["places"]})
    return {"ok": True}


class ProgressIn(BaseModel):
    progress: str = Field(..., pattern="^(going|reached)$")
    device_id: Optional[str] = Field(None, max_length=64)


@router.post("/api/shelter-requests/{rid}/progress")
def family_progress(rid: str, body: ProgressIn, actor=Depends(get_actor)):
    """The family tells the shelter it is on the way or has reached it. Officers see it at once; they confirm arrival."""
    r = db.one("select * from shelter_requests where id=?", (rid,))
    if not r or not ((actor and r["user_id"] == actor["id"]) or (body.device_id and r["device_id"] == body.device_id)):
        raise HTTPException(404, "Request not found")
    if r["status"] != "approved":
        raise HTTPException(409, "Only an approved request can be updated.")
    db.run("update shelter_requests set progress=?, progress_at=?, staff_seen=0 where id=?", (body.progress, db.now(), rid))
    db.log({"name": r["name"], "role": "citizen"}, "shelter_request_" + body.progress, "shelter_request", rid, {})
    return {"ok": True}


@router.get("/api/shelter-requests/counts")
def counts(device_id: Optional[str] = None, actor=Depends(get_actor)):
    """Numbers for the menu badges: what staff must answer, what is new to staff, and what changed for the family."""
    held_by_shelter()
    out: Dict = {"staff": None, "mine": {"active": 0, "unseen": 0}}
    if actor and actor["role"] in ("officer", "admin"):
        c = lambda w: (db.one(f"select count(*) n from shelter_requests where {w}") or {"n": 0})["n"]       # noqa: E731
        out["staff"] = {"pending": c("status='pending'"), "unseen": c("staff_seen=0 and status in ('pending','approved','cancelled')"), "going": c("status='approved' and progress is not null")}
    parts, args = [], []
    if actor:
        parts.append("user_id=?"); args.append(actor["id"])
    if device_id and re.fullmatch(r"[A-Za-z0-9_-]{12,64}", device_id):
        parts.append("device_id=?"); args.append(device_id)
    if parts:
        w = " or ".join(parts)
        out["mine"] = {"active": (db.one(f"select count(*) n from shelter_requests where ({w}) and status in ('pending','approved')", tuple(args)) or {"n": 0})["n"],
                       "unseen": (db.one(f"select count(*) n from shelter_requests where ({w}) and user_seen=0", tuple(args)) or {"n": 0})["n"]}
    return out


@router.post("/api/shelter-requests/seen")
def mine_seen(device_id: Optional[str] = None, actor=Depends(get_actor)):
    parts, args = [], []
    if actor:
        parts.append("user_id=?"); args.append(actor["id"])
    if device_id and re.fullmatch(r"[A-Za-z0-9_-]{12,64}", device_id):
        parts.append("device_id=?"); args.append(device_id)
    if parts:
        db.run(f"update shelter_requests set user_seen=1 where ({' or '.join(parts)}) and user_seen=0", tuple(args))
    return {"ok": True}


@router.post("/api/admin/shelter-requests/seen")
def staff_seen(actor=Depends(get_actor)):
    need(actor, "officer", "admin")
    db.run("update shelter_requests set staff_seen=1 where staff_seen=0")
    return {"ok": True}


def pending_count() -> int:
    return (db.one("select count(*) n from shelter_requests where status='pending'") or {"n": 0})["n"]


# ----------------------------------------------------------------------------- tell the family
def _tell(rid: str) -> None:
    from app.routers import broadcast as bc
    from app.services import mailer
    r = db.one("select r.*, s.name shelter_name, s.lat, s.lon, s.contact from shelter_requests r join shelters s on s.id=r.shelter_id where r.id=?", (rid,))
    if not r:
        return
    ok = r["status"] == "approved"
    site = (os.environ.get("SITE_URL") or os.environ.get("NEXT_PUBLIC_SITE_URL", "")).rstrip("/")
    until = ""
    if ok and r["hold_until"]:
        try:
            until = datetime.fromisoformat(r["hold_until"]).astimezone(timezone(timedelta(hours=5))).strftime("%d %b, %H:%M") + " PKT"
        except Exception:                                                     # noqa: BLE001
            until = ""
    if ok:
        title = f"Shelter place approved: {r['shelter_name']}"
        body = (f"{r['places']} place(s) are kept for {r['name']} at {r['shelter_name']}" + (f" until {until}" if until else "") + ". Please go there as soon as you can."
                + (f" Contact: {r['contact']}." if r["contact"] else ""))
    else:
        title = f"Shelter request not approved: {r['shelter_name']}"
        body = (f"Your request for {r['people']} place(s) at {r['shelter_name']} could not be approved." + (f" Reason: {r['reason']}." if r["reason"] else "")
                + " Please choose another shelter in FloodSense, or call Rescue 1122 in an emergency.")
    notes = {}
    if r["email"]:
        maps = f"https://www.google.com/maps/dir/?api=1&destination={r['lat']},{r['lon']}"
        good, why = mailer.send_alert(r["email"], title, title, body, "info" if ok else "warning", r["shelter_name"], None, link=maps if ok else (site + "/evacuate" if site else None),
                                      button="Get directions" if ok else "Find another shelter", heading="SHELTER APPROVED" if ok else "REQUEST UPDATE",
                                      tips_override=(["Take ID cards, medicines, drinking water and warm clothes.", "Tell the shelter staff your name and phone number at the gate.", "Places are kept for a limited time: go as soon as it is safe."] if ok else ["Open FloodSense > Evacuation planner to see the next nearest shelters.", "In an emergency call Rescue 1122 or your local emergency number."]))
        notes["email"] = "sent" if good else f"failed: {why[:120]}"
    if r["device_id"]:
        try:
            res = bc.push_to_device(r["device_id"], title, body, (site + "/shelters?mine=1") if site else None)
            notes["push"] = "sent" if res.get("ok") else f"failed: {res.get('errors')}"
        except Exception as e:                                                # noqa: BLE001
            notes["push"] = f"failed: {e}"
    db.run("update shelter_requests set notified=? where id=?", (", ".join(f"{k} {v}" for k, v in notes.items()) or "nobody to tell (no e-mail, no push device)", rid))
    log.info("shelter request %s %s: %s", rid, r["status"], notes)
