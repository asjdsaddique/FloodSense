"""7-day predicted flood risk for one area."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException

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
