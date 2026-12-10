"""7-day predicted flood risk for one area."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from statistics import median
from typing import Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.services.conditions import describe
from app.services.live_weather import live_logged
from app.services.risk_model import level_for, run_model
from app.routers import accounts

router = APIRouter()


# --------------------------------------------------------------------------- 7-day predicted risk (F1)
@router.get("/api/forecast7/{city_id}")
def forecast7(city_id: str, demo: bool = False):
    """Rain-adjusted risk for the next 7 days. Each day the MonsoonIntensity score is raised by the forecast rain
    (+1 point per 20 mm, max +3) and the Ridge model is re-run. demo=true uses a labelled synthetic rain series (no internet needed)."""
    city = accounts.find_city(city_id)
    if not city:
        raise HTTPException(404, "Unknown city")
    base = run_model(city["f"], city.get("level", "Medium"))
    rain, source = None, "baseline only (live rain unavailable)"
    if demo:
        import math as _m
        today = datetime.now(timezone.utc).date()
        rain = [{"date": str(today + timedelta(days=i)), "rain_mm": round(max(0.0, 38 * _m.sin((i + 1) / 7 * _m.pi) ** 2 + (12 if i == 4 else 0)), 1)} for i in range(7)]
        source = "DEMO rain series (synthetic, not a forecast)"
    else:
        lv = live_logged(city["lat"], city["lon"], city["name"])
        w = [x for x in (lv.get("weather") or [])]
        today = datetime.now(timezone.utc).date().isoformat()
        fut = [x for x in w if x["date"] >= today][:7]
        if fut and all(x["rain_mm"] is not None for x in fut):
            rain, source = [{"date": x["date"], "rain_mm": x["rain_mm"]} for x in fut], "Open-Meteo forecast"
    days = []
    for i in range(7):
        r = rain[i] if rain and i < len(rain) else None
        vals = dict(city["f"])
        if r:
            vals["MonsoonIntensity"] = min(16.0, vals["MonsoonIntensity"] + min(3.0, r["rain_mm"] / 20.0))
        p = run_model(vals, city.get("level", "Medium"))
        days.append({"date": r["date"] if r else None, "rain_mm": r["rain_mm"] if r else None, "probability": round(p, 4), "level": level_for(p)["level"], "color": level_for(p)["color"]})
    return {"city": city["name"], "baseline": round(base, 4), "source": source, "live": bool(rain) and not demo, "days": days}


# --------------------------------------------------------------------------- weekly prediction for any place in Pakistan
class WeekIn(BaseModel):
    city_id: Optional[str] = None
    lat: Optional[float] = Field(None, ge=23.0, le=38.0)
    lon: Optional[float] = Field(None, ge=60.0, le=78.0)
    name: Optional[str] = Field(None, max_length=80)
    factors: Optional[Dict[str, float]] = None          # what-if values from the sliders; default = the place's own factor scores
    monsoon_level: Optional[str] = Field(None, pattern="^(Low|Medium|High)$")


def _resolve(body: WeekIn) -> Dict:
    """A listed city, or any searched place: a searched place uses the factor scores of the nearest listed city (labelled as an estimate)."""
    if body.city_id:
        c = accounts.find_city(body.city_id)
        if not c:
            raise HTTPException(404, "Unknown city")
        return {**c, "estimated_from": c.get("estimated_from")}
    if body.lat is None or body.lon is None:
        raise HTTPException(422, "Choose a city or search a place first.")
    near = accounts.nearest_preset(body.lat, body.lon)
    return {"id": None, "name": (body.name or "Selected place").strip(), "province": near.get("province", ""), "lat": body.lat, "lon": body.lon,
            "f": dict(near["f"]), "level": near.get("level", "Medium"), "estimated_from": near["name"]}


def _weekday(d: Optional[str]) -> str:
    try:
        return datetime.fromisoformat(d).strftime("%a") if d else ""
    except Exception:                                                        # noqa: BLE001
        return ""


@router.post("/api/week")
def week(body: WeekIn):
    """7-day flood risk from three sources at once: the 20 factor scores of the place (risk model), the Open-Meteo rain forecast and the
    Open-Meteo river-flow forecast. Each day the model is re-run: monsoon score +1 per 20 mm of rain (max +3), river-management score up to
    +2 when the river runs above its recent normal. Temperature and rain chance are shown for context. No key, no sign-in."""
    city = _resolve(body)
    f0 = dict(city["f"])
    if body.factors:
        for k, v in body.factors.items():
            if k in f0:
                f0[k] = max(0.0, min(16.0, float(v)))
    level = body.monsoon_level or city.get("level", "Medium")
    base = run_model(f0, level)
    lv = live_logged(city["lat"], city["lon"], city["name"])
    today = datetime.now(timezone.utc).date().isoformat()
    wx = {x["date"]: x for x in (lv.get("weather") or [])}
    rv_rows = [x for x in (lv.get("river") or []) if x.get("discharge") is not None]
    rv = {x["date"]: x["discharge"] for x in rv_rows}
    norm = median([x["discharge"] for x in rv_rows]) if rv_rows else None
    dates = sorted(d for d in wx if d >= today)[:7] or [str(datetime.now(timezone.utc).date() + timedelta(days=i)) for i in range(7)]
    days: List[Dict] = []
    for d in dates:
        w, vals, why = wx.get(d), dict(f0), []
        rain = w["rain_mm"] if w and w.get("rain_mm") is not None else None
        if rain is not None:
            add = min(3.0, rain / 20.0)
            vals["MonsoonIntensity"] = min(16.0, vals["MonsoonIntensity"] + add)
            if rain >= 1:
                why.append(f"rain {rain:g} mm")
        ratio = (rv[d] / norm) if (d in rv and norm and norm > 0) else None
        if ratio is not None and ratio > 1:
            vals["RiverManagement"] = min(16.0, vals["RiverManagement"] + min(2.0, (ratio - 1.0) * 2.5))
            if ratio >= 1.15:
                why.append(f"river {ratio:.1f}x normal")
        p = run_model(vals, level)
        lvl = level_for(p)
        days.append({"date": d, "weekday": _weekday(d), "rain_mm": rain, "rain_prob": w.get("rain_prob") if w else None, "temp_max": w.get("temp_max") if w else None, "temp_min": w.get("temp_min") if w else None,
                     "weather": describe(w.get("code")) if w and w.get("code") is not None else None, "river": round(rv[d], 1) if d in rv else None, "river_ratio": round(ratio, 2) if ratio is not None else None,
                     "probability": round(p, 4), "level": lvl["level"], "color": lvl["color"], "why": why})
    live_rain = any(x["rain_mm"] is not None for x in days)
    live_river = any(x["river_ratio"] is not None for x in days)
    peak = max(days, key=lambda x: x["probability"])
    high = [x for x in days if x["probability"] >= 0.55]
    wettest = max(days, key=lambda x: x["rain_mm"] or 0)
    if high:
        head = f"High risk on {', '.join(x['weekday'] for x in high)}; the peak is {round(peak['probability'] * 100)}% on {peak['weekday']}."
    else:
        head = f"No high-risk day this week; the highest is {round(peak['probability'] * 100)}% on {peak['weekday']}."
    if (wettest["rain_mm"] or 0) >= 10:
        head += f" Most rain: {wettest['rain_mm']:g} mm on {wettest['weekday']}."
    sources = ["risk model on the place's 20 factor scores"] + (["Open-Meteo rain forecast"] if live_rain else []) + (["Open-Meteo river-flow forecast"] if live_river else [])
    cur = lv.get("weather") or []
    now = next((x for x in cur if x["date"] == today), None)
    return {"city": city["name"], "province": city.get("province", ""), "lat": city["lat"], "lon": city["lon"], "estimated_from": city.get("estimated_from"),
            "factors": f0, "monsoon_level": level, "baseline": round(base, 4), "days": days, "peak": {"date": peak["date"], "weekday": peak["weekday"], "probability": peak["probability"], "level": peak["level"]},
            "headline": head, "high_days": len(high), "live": live_rain, "sources": sources,
            "source": " + ".join(sources) if live_rain else "baseline only: live rain and river data are not reachable right now",
            "today": {"temp_max": now.get("temp_max") if now else None, "rain_mm": now.get("rain_mm") if now else None, "rain_prob": now.get("rain_prob") if now else None}}
