"""Live weather, river flow, 7-day rain outlook and the free automatic weather feed."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Dict, List

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.core.config import DATA
from app.domain.cities import CITIES
from app.routers import accounts
from app.services.live_weather import feed_status, get_json, live_logged

router = APIRouter()


@router.get("/api/robustness")
def robustness():
    """Stress test (tools/robustness_eval.py): precision/recall when inputs and labels are noisy, as in real data."""
    p = DATA / "robustness.json"
    if not p.exists():
        raise HTTPException(404, "Run tools/robustness_eval.py first")
    return json.loads(p.read_text())


@router.get("/api/live-feed")
def live_feed():
    """One batched Open-Meteo call per kind for all preset cities. Returns today's rain, 3-day rain and river-flow change.
    Free and keyless. If the internet is down the answer says available=false and the app keeps its last copy."""
    cs = list(CITIES)
    la = ",".join(str(c["lat"]) for c in cs)
    lo = ",".join(str(c["lon"]) for c in cs)
    out = {"available": False, "items": [], "source": "Open-Meteo (free, no key)"}
    try:
        w = get_json(f"https://api.open-meteo.com/v1/forecast?latitude={la}&longitude={lo}&current=precipitation,temperature_2m"
                      "&daily=precipitation_sum&past_days=2&forecast_days=3&timezone=auto", ttl=600)
        w = w if isinstance(w, list) else [w]
    except Exception:
        return out
    try:
        r = get_json(f"https://flood-api.open-meteo.com/v1/flood?latitude={la}&longitude={lo}&daily=river_discharge&past_days=3&forecast_days=3", ttl=1800)
        r = r if isinstance(r, list) else [r]
    except Exception:
        r = [None] * len(cs)
    for i, c in enumerate(cs):
        try:
            d = w[i]["daily"]["precipitation_sum"]          # index 2 is today (2 past days first)
            today = float(d[2] or 0)
            rain3 = round(sum(float(x or 0) for x in d[2:5]), 1)
            cur = w[i].get("current", {})
            ratio = None; flow = None
            if r[i]:
                q = [x for x in r[i]["daily"]["river_discharge"]]
                flow = q[3]
                base = [x for x in q[:3] if x]
                if flow and base:
                    ratio = round(flow / (sum(base) / len(base)), 2)
            out["items"].append({"city_id": c["id"], "name": c["name"], "lat": c["lat"], "lon": c["lon"], "rain_now": cur.get("precipitation"), "temp": cur.get("temperature_2m"),
                                 "rain_today": round(today, 1), "rain_3d": rain3, "river_flow": flow, "river_ratio": ratio, "status": feed_status(today, ratio)})
        except Exception:
            continue
    out["available"] = bool(out["items"])
    return out


@router.get("/api/live/{city_id}")
def live(city_id: str):
    city = accounts.find_city(city_id)
    if not city:
        raise HTTPException(404, "Unknown city")
    return live_logged(city["lat"], city["lon"], city["name"])


@router.get("/api/live-coords")
def live_coords(lat: float, lon: float, name: str = "Location"):
    """Same as /api/live but by coordinates (works for areas added in the database)."""
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise HTTPException(422, "Bad coordinates")
    return live_logged(round(lat, 4), round(lon, 4), name[:60])


class OutItem(BaseModel):
    id: str
    name: str
    lat: float
    lon: float


class OutIn(BaseModel):
    items: List[OutItem]


OUTLOOK_CACHE: Dict[tuple, tuple] = {}


@router.post("/api/outlook")
def outlook(body: OutIn):
    """7-day rain outlook for many areas in ONE Open-Meteo request (cached for 30 minutes)."""
    items = body.items[:60]
    if not items:
        return {"available": False, "rows": [], "error": "no areas"}
    key = tuple((round(i.lat, 3), round(i.lon, 3)) for i in items)
    hit = OUTLOOK_CACHE.get(key)
    now = datetime.now(timezone.utc).timestamp()
    if hit and now - hit[0] < 1800:
        data = hit[1]
    else:
        try:
            data = get_json(
                "https://api.open-meteo.com/v1/forecast"
                f"?latitude={','.join(str(k[0]) for k in key)}&longitude={','.join(str(k[1]) for k in key)}"
                "&daily=precipitation_sum,precipitation_probability_max,temperature_2m_max&forecast_days=7&timezone=auto",
                timeout=12,
            )
            if isinstance(data, dict):
                data = [data]
            OUTLOOK_CACHE[key] = (now, data)
        except Exception as e:
            return {"available": False, "rows": [], "error": type(e).__name__}
    rows = []
    for it, w in zip(items, data):
        d = w["daily"]
        days = [{"date": d["time"][i], "rain_mm": d["precipitation_sum"][i] or 0,
                 "rain_prob": d["precipitation_probability_max"][i], "temp_max": d["temperature_2m_max"][i]}
                for i in range(len(d["time"]))]
        rows.append({"id": it.id, "name": it.name, "days": days, "total_mm": round(sum(x["rain_mm"] for x in days), 1)})
    return {"available": True, "rows": rows}

