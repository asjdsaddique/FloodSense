"""7-day predicted flood risk for one area."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from statistics import median
from typing import Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.services import history, hourly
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
    today = datetime.now(timezone(timedelta(hours=5))).date().isoformat()     # Pakistan time, not UTC
    cur_wx, hw, ha = hourly.fetch(city["lat"], city["lon"])
    ht, rain_h = hw.get("time") or [], hw.get("precipitation") or []
    aqi_h = {t: v for t, v in zip(ha.get("time") or [], ha.get("us_aqi") or []) if v is not None}
    memo: Dict = {}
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
        hours = []
        for i, t in enumerate(ht):
            if t[:10] != d:
                continue
            # hourly estimate: the same model, fed with the rain of the 24 hours up to this hour
            add = round(min(3.0, sum(x or 0 for x in rain_h[max(0, i - 23):i + 1]) / 20.0), 2)
            if add not in memo.setdefault(d, {}):
                hv = dict(vals)
                hv["MonsoonIntensity"] = min(16.0, f0["MonsoonIntensity"] + add)
                memo[d][add] = run_model(hv, level)
            hp = memo[d][add]
            hours.append({"time": t[11:16], "temp": hw["temperature_2m"][i], "rain_mm": rain_h[i], "rain_prob": hw["precipitation_probability"][i],
                          "aqi": round(aqi_h[t]) if t in aqi_h else None, "probability": round(hp, 4), "color": level_for(hp)["color"]})
        aqis = [h["aqi"] for h in hours if h["aqi"] is not None]
        days.append({"hours": hours, "aqi": max(aqis) if aqis else None, "date": d, "weekday": _weekday(d), "rain_mm": rain, "rain_prob": w.get("rain_prob") if w else None, "temp_max": w.get("temp_max") if w else None, "temp_min": w.get("temp_min") if w else None,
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
    return {"now": {"temp": cur_wx.get("temperature_2m"), "feels_like": cur_wx.get("apparent_temperature"), "time": cur_wx.get("time")},
            "city": city["name"], "province": city.get("province", ""), "lat": city["lat"], "lon": city["lon"], "estimated_from": city.get("estimated_from"),
            "factors": f0, "monsoon_level": level, "baseline": round(base, 4), "days": days, "peak": {"date": peak["date"], "weekday": peak["weekday"], "probability": peak["probability"], "level": peak["level"]},
            "headline": head, "high_days": len(high), "live": live_rain, "sources": sources,
            "source": " + ".join(sources) if live_rain else "baseline only: live rain and river data are not reachable right now",
            "today": {"temp_max": now.get("temp_max") if now else None, "rain_mm": now.get("rain_mm") if now else None, "rain_prob": now.get("rain_prob") if now else None}}


@router.post("/api/year")
def year(body: WeekIn):
    """One row per calendar month from the last 12 months of real weather, air quality and river flow."""
    city = _resolve(body)
    today = datetime.now(timezone(timedelta(hours=5))).date()
    data = history.fetch(city["lat"], city["lon"], today)
    wx, air, river = data["weather"], data["air"], data["river"]
    f0, level = dict(city["f"]), city.get("level", "Medium")
    flows = {d: v for d, v in zip(river.get("time") or [], river.get("river_discharge") or []) if v is not None}
    norm = median(flows.values()) if flows else None
    months: Dict[str, Dict] = {}

    def bucket(day: str) -> Dict:
        return months.setdefault(day[:7], {"hi": [], "lo": [], "rain": [], "aqi": [], "risk": []})

    memo: Dict = {}
    for d, hi, lo, rain in zip(wx.get("time") or [], wx.get("temperature_2m_max") or [], wx.get("temperature_2m_min") or [], wx.get("precipitation_sum") or []):
        b = bucket(d)
        if hi is not None:
            b["hi"].append(hi)
        if lo is not None:
            b["lo"].append(lo)
        if rain is None:
            continue
        b["rain"].append(rain)
        ratio = flows[d] / norm if (d in flows and norm) else 1.0
        key = (round(min(3.0, rain / 20.0), 1), round(min(2.0, max(0.0, ratio - 1.0) * 2.5), 1))     # same rules as the week
        if key not in memo:
            vals = dict(f0)
            vals["MonsoonIntensity"] = min(16.0, vals["MonsoonIntensity"] + key[0])
            vals["RiverManagement"] = min(16.0, vals["RiverManagement"] + key[1])
            memo[key] = run_model(vals, level)
        b["risk"].append(memo[key])
    for t, v in zip(air.get("time") or [], air.get("us_aqi") or []):
        if v is not None:
            bucket(t[:10])["aqi"].append(v)

    out = []
    y, m = history.start_of_window(today).year, history.start_of_window(today).month
    for _ in range(12):
        b = months.get(f"{y}-{m:02d}", {})
        risk, aqi = b.get("risk") or [], b.get("aqi") or []
        lvl = level_for(max(risk)) if risk else {}
        out.append({"month": m, "year": y, "current": (y, m) == (today.year, today.month), "days": len(b.get("hi") or []),
                    "tmax": max(b.get("hi") or [], default=None), "tmin": min(b.get("lo") or [], default=None),
                    "rain_mm": round(sum(b["rain"]), 1) if b.get("rain") else None,
                    "aqi_max": round(max(aqi)) if aqi else None, "aqi_min": round(min(aqi)) if aqi else None,
                    "risk_max": round(max(risk), 4) if risk else None, "risk_min": round(min(risk), 4) if risk else None,
                    "level": lvl.get("level"), "color": lvl.get("color")})
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return {"city": city["name"], "months": sorted(out, key=lambda r: r["month"])}
