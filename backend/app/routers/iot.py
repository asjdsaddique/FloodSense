"""IoT sensors: river-level, rain-gauge, soil-moisture and shelter head-count devices that report to FloodSense over HTTP.

A device is any microcontroller or gateway (ESP32, Arduino + SIM800, Raspberry Pi, LoRa gateway...) that can make an HTTPS request:

    POST /api/iot/ingest        header  X-Device-Key: <key shown once when the device is created>
                                body    {"value": 6.82}                       (optional "ts": "2026-11-10T08:00:00Z")
                                batch   {"batch": [{"value": 6.8, "ts": "..."}, ...]}   (up to 100 readings)

* river_level      metres above the gauge zero     warn / danger thresholds you set
* rain_gauge       mm in the last hour             warn / danger thresholds
* soil_moisture    % saturation                    warn / danger thresholds
* shelter_counter  people inside                   linked to a shelter: its occupancy and "full" state follow the counter

Keys are stored only as SHA-256 hashes. Readings are kept for 14 days.
"""
from __future__ import annotations

import hashlib
import math
import random
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.db import database as db
from app.domain.cities import CITIES
from app.core.auth import get_actor, need

router = APIRouter()

KINDS: Dict[str, Dict[str, Any]] = {
    "river_level": {"label": "River level", "unit": "m", "range": (-5.0, 100.0), "warn": 6.5, "danger": 8.0},
    "rain_gauge": {"label": "Rain gauge", "unit": "mm/h", "range": (0.0, 500.0), "warn": 15.0, "danger": 40.0},
    "soil_moisture": {"label": "Soil moisture", "unit": "%", "range": (0.0, 100.0), "warn": 75.0, "danger": 90.0},
    "shelter_counter": {"label": "Shelter head-count", "unit": "people", "range": (0.0, 20000.0), "warn": None, "danger": None},
}
ONLINE_MINUTES = 15
_last_post: Dict[str, float] = {}


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def _status(dev: Dict, value: float) -> str:
    if dev["kind"] == "shelter_counter" and dev.get("shelter_id"):
        s = db.one("select capacity from shelters where id=?", (dev["shelter_id"],))
        if s and s["capacity"]:
            r = value / s["capacity"]
            return "danger" if r >= 1.0 else "warning" if r >= 0.85 else "normal"
        return "normal"
    if dev["danger"] is not None and value >= dev["danger"]:
        return "danger"
    if dev["warn"] is not None and value >= dev["warn"]:
        return "warning"
    return "normal"


def _public(d: Dict) -> Dict:
    last = d["last_seen"]
    online = False
    if last:
        try:
            online = datetime.now(timezone.utc) - datetime.fromisoformat(last) < timedelta(minutes=ONLINE_MINUTES)
        except ValueError:
            pass
    city = next((c["name"] for c in CITIES if c["id"] == d["city_id"]), None) if d["city_id"] else None
    return {"id": d["id"], "name": d["name"], "kind": d["kind"], "kind_label": KINDS[d["kind"]]["label"], "unit": d["unit"], "lat": d["lat"], "lon": d["lon"],
            "city_id": d["city_id"], "city": city, "shelter_id": d["shelter_id"], "warn": d["warn"], "danger": d["danger"], "value": d["last_value"],
            "status": d["status"] if online else ("offline" if last else "no data"), "level": d["status"], "last_seen": last, "online": online, "active": d["active"]}


# ------------------------------------------------------------------------------- device side
class Reading(BaseModel):
    value: float
    ts: Optional[str] = None


class IngestIn(BaseModel):
    value: Optional[float] = None
    ts: Optional[str] = None
    batch: Optional[List[Reading]] = Field(None, max_length=100)


def _store(dev: Dict, value: float, ts: str) -> str:
    lo, hi = KINDS[dev["kind"]]["range"]
    if not math.isfinite(value) or not lo <= value <= hi:
        raise HTTPException(422, f"value {value} is outside the possible range {lo} to {hi} for a {dev['kind']}.")
    db.run("insert into iot_readings(device_id,value,ts) values(?,?,?)", (dev["id"], value, ts))
    return _status(dev, value)


def _parse_ts(ts: Optional[str]) -> str:
    if not ts:
        return _iso(datetime.now(timezone.utc))
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    except ValueError:
        raise HTTPException(422, "ts must be an ISO time such as 2026-11-10T08:00:00Z")
    if dt > datetime.now(timezone.utc) + timedelta(minutes=5):
        raise HTTPException(422, "ts is in the future")
    return _iso(dt)


def _apply_latest(dev: Dict, value: float, status: str, ts: str) -> None:
    prev = dev["status"]
    db.run("update iot_devices set last_seen=?, last_value=?, status=? where id=?", (ts, value, status, dev["id"]))
    if dev["kind"] == "shelter_counter" and dev.get("shelter_id"):
        s = db.one("select capacity,condition from shelters where id=?", (dev["shelter_id"],))
        if s:
            occ = int(min(value, s["capacity"]))
            cond = s["condition"]
            if value >= s["capacity"] and cond in ("open", "limited"):
                cond = "full"
            elif value < s["capacity"] * 0.9 and cond == "full":
                cond = "open"
            db.run("update shelters set occupancy=?, condition=?, updated_at=? where id=?", (occ, cond, db.now(), dev["shelter_id"]))
    if status == "danger" and prev != "danger":
        db.log({"name": dev["name"], "role": "iot"}, "iot_danger", "iot_device", dev["id"], {"value": value, "unit": dev["unit"], "danger": dev["danger"]})


@router.post("/api/iot/ingest")
def ingest(body: IngestIn, request: Request):
    key = request.headers.get("x-device-key", "")
    dev = db.one("select * from iot_devices where key_hash=? and active=1", (_hash(key),)) if key else None
    if not dev:
        raise HTTPException(401, "Unknown or disabled device key.")
    now = time.time()
    if now - _last_post.get(dev["id"], 0) < 1.0:
        raise HTTPException(429, "Slow down: one request per second per device.")
    _last_post[dev["id"]] = now
    items = [(r.value, _parse_ts(r.ts)) for r in body.batch] if body.batch else ([(body.value, _parse_ts(body.ts))] if body.value is not None else [])
    if not items:
        raise HTTPException(422, 'Send {"value": 1.23} or {"batch": [...]}.')
    items.sort(key=lambda x: x[1])
    status = "normal"
    for v, ts in items:
        status = _store(dev, v, ts)
    v, ts = items[-1]
    _apply_latest(dev, v, status, ts)
    if secrets.randbelow(200) == 0:      # light housekeeping
        db.run("delete from iot_readings where ts < ?", (_iso(datetime.now(timezone.utc) - timedelta(days=14)),))
    return {"ok": True, "stored": len(items), "status": status}


# ------------------------------------------------------------------------------- public read
@router.get("/api/iot/devices")
def devices():
    return [_public(d) for d in db.q("select * from iot_devices where active=1 order by name")]


@router.get("/api/iot/devices/{did}/readings")
def readings(did: str, hours: int = 24):
    d = db.one("select * from iot_devices where id=?", (did,))
    if not d:
        raise HTTPException(404, "Device not found")
    since = _iso(datetime.now(timezone.utc) - timedelta(hours=max(1, min(hours, 336))))
    rows = db.q("select ts,value from iot_readings where device_id=? and ts>=? order by ts", (did, since))
    if len(rows) > 240:
        step = math.ceil(len(rows) / 240)
        rows = rows[::step] + ([rows[-1]] if rows[-1] not in rows[::step] else [])
    return {"device": _public(d), "readings": rows}


# ------------------------------------------------------------------------------- admin
class DeviceIn(BaseModel):
    name: str = Field(..., min_length=3, max_length=80)
    kind: str = Field(..., pattern="^(river_level|rain_gauge|soil_moisture|shelter_counter)$")
    lat: float = Field(..., ge=23.0, le=38.0)
    lon: float = Field(..., ge=60.0, le=78.0)
    city_id: Optional[str] = None
    shelter_id: Optional[str] = None
    warn: Optional[float] = None
    danger: Optional[float] = None
    active: bool = True


def _check(b: DeviceIn) -> None:
    if b.kind == "shelter_counter" and not b.shelter_id:
        raise HTTPException(422, "A shelter head-count device must be linked to a shelter.")
    if b.shelter_id and not db.one("select 1 x from shelters where id=?", (b.shelter_id,)):
        raise HTTPException(422, "Unknown shelter.")
    if b.warn is not None and b.danger is not None and b.warn >= b.danger:
        raise HTTPException(422, "The warning level must be lower than the danger level.")


@router.get("/api/admin/iot/devices")
def admin_devices(actor=Depends(get_actor)):
    need(actor, "admin", "officer", "analyst")
    return [_public(d) | {"created_at": d["created_at"]} for d in db.q("select * from iot_devices order by created_at desc")]


@router.post("/api/admin/iot/devices")
def admin_create(body: DeviceIn, actor=Depends(get_actor)):
    a = need(actor, "admin", "officer")
    _check(body)
    k = KINDS[body.kind]
    did = "iot-" + secrets.token_hex(3)
    key = "fsk_" + secrets.token_urlsafe(24)
    db.run("insert into iot_devices(id,name,kind,unit,city_id,shelter_id,lat,lon,key_hash,warn,danger,active,created_by,created_at) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
           (did, body.name.strip(), body.kind, k["unit"], body.city_id, body.shelter_id, body.lat, body.lon, _hash(key),
            body.warn if body.warn is not None else k["warn"], body.danger if body.danger is not None else k["danger"], int(body.active), a["id"], db.now()))
    db.log(a, "iot_device_created", "iot_device", did, {"name": body.name, "kind": body.kind})
    return {"id": did, "key": key, "note": "Copy this key now. It is shown only once; rotate it if you lose it."}


@router.put("/api/admin/iot/devices/{did}")
def admin_update(did: str, body: DeviceIn, actor=Depends(get_actor)):
    a = need(actor, "admin", "officer")
    if not db.one("select 1 x from iot_devices where id=?", (did,)):
        raise HTTPException(404, "Device not found")
    _check(body)
    db.run("update iot_devices set name=?,kind=?,unit=?,city_id=?,shelter_id=?,lat=?,lon=?,warn=?,danger=?,active=? where id=?",
           (body.name.strip(), body.kind, KINDS[body.kind]["unit"], body.city_id, body.shelter_id, body.lat, body.lon, body.warn, body.danger, int(body.active), did))
    db.log(a, "iot_device_updated", "iot_device", did, {"name": body.name})
    return {"ok": True}


@router.post("/api/admin/iot/devices/{did}/rotate-key")
def admin_rotate(did: str, actor=Depends(get_actor)):
    a = need(actor, "admin", "officer")
    if not db.one("select 1 x from iot_devices where id=?", (did,)):
        raise HTTPException(404, "Device not found")
    key = "fsk_" + secrets.token_urlsafe(24)
    db.run("update iot_devices set key_hash=? where id=?", (_hash(key), did))
    db.log(a, "iot_key_rotated", "iot_device", did)
    return {"key": key, "note": "The old key stopped working. Copy this one now."}


@router.delete("/api/admin/iot/devices/{did}")
def admin_delete(did: str, actor=Depends(get_actor)):
    a = need(actor, "admin")
    d = db.one("select name from iot_devices where id=?", (did,))
    if not d:
        raise HTTPException(404, "Device not found")
    db.run("delete from iot_readings where device_id=?", (did,))
    db.run("delete from iot_devices where id=?", (did,))
    db.log(a, "iot_device_deleted", "iot_device", did, {"name": d["name"]})
    return {"ok": True}


@router.post("/api/admin/iot/simulate")
def admin_simulate(actor=Depends(get_actor)):
    """Demo helper: every active device reports one new reading, drifting from its last value. Lets you see the live map move without hardware."""
    a = need(actor, "admin", "officer")
    n = 0
    for d in db.q("select * from iot_devices where active=1"):
        _simulate_one(d)
        n += 1
    db.log(a, "iot_simulated", "iot_device", "", {"devices": n})
    return {"ok": True, "devices": n}


def _simulate_one(d: Dict, ts: Optional[str] = None) -> float:
    lo, hi = KINDS[d["kind"]]["range"]
    base = d["last_value"]
    if base is None:
        base = (d["warn"] or 10) * 0.6 if d["kind"] != "shelter_counter" else 40
    step = {"river_level": 0.25, "rain_gauge": 4.0, "soil_moisture": 3.0, "shelter_counter": 8.0}[d["kind"]]
    v = min(hi, max(max(lo, 0.0), base + random.uniform(-step, step * 1.2)))
    if d["kind"] == "shelter_counter" and d.get("shelter_id"):
        s = db.one("select capacity from shelters where id=?", (d["shelter_id"],))
        v = float(min(round(v), s["capacity"] if s else 100))
    v = round(v, 2)
    ts = ts or _iso(datetime.now(timezone.utc))
    status = _store(d, v, ts)
    d = db.one("select * from iot_devices where id=?", (d["id"],))  # type: ignore[assignment]
    _apply_latest(d, v, status, ts)
    return v


def seed_demo() -> None:
    import os
    if os.environ.get("SEED_DEMO", "1") == "0" or db.one("select 1 x from iot_devices limit 1"):
        return
    city = {c["id"]: c for c in CITIES}
    shelters = db.q("select id,name,lat,lon,capacity from shelters order by name limit 2")
    spec = [("Indus at Sukkur Barrage", "river_level", "sukkur", None, 6.9), ("Swat River at Mingora", "river_level", "swat", None, 4.2),
            ("Karachi Gulshan rain gauge", "rain_gauge", "karachi", None, 3.0), ("Multan canal soil probe", "soil_moisture", "multan", None, 58.0)]
    for s in shelters:
        spec.append((f"Head-count: {s['name'][:40]}", "shelter_counter", None, s, float(int(s["capacity"] * 0.62))))
    for i, (name, kind, cid, sh, start) in enumerate(spec):
        k = KINDS[kind]
        did = f"iot-demo{i + 1}"
        lat, lon = (sh["lat"], sh["lon"]) if sh else (city[cid]["lat"] + 0.02, city[cid]["lon"] + 0.02)
        db.run("insert into iot_devices(id,name,kind,unit,city_id,shelter_id,lat,lon,key_hash,warn,danger,created_by,created_at) values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (did, name, kind, k["unit"], cid, sh["id"] if sh else None, lat, lon, _hash(f"demo-key-{did}"), k["warn"], k["danger"], "system", db.now()))
        d = db.one("select * from iot_devices where id=?", (did,))
        d["last_value"] = start
        t0 = datetime.now(timezone.utc) - timedelta(hours=24)
        for h in range(24):
            d["last_value"] = _simulate_one(d, _iso(t0 + timedelta(hours=h + 1)))
            d = db.one("select * from iot_devices where id=?", (did,))
