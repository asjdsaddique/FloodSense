"""Free, keyless live data from Open-Meteo (rain, temperature, river discharge). Answers are cached and the last good copy is reused if the network fails."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Dict, Optional


from app.db import database as ops_db

JSON_CACHE: Dict[str, tuple] = {}


def get_json(url: str, timeout: float = 6.0, ttl: float = 600.0):
    """Open-Meteo answers are reused for `ttl` seconds, so repeated page loads do not wait on the internet.
    If Open-Meteo is slow or down, the last good answer (up to 6 hours old) is used instead of an error."""
    import time as _t
    hit = JSON_CACHE.get(url)
    if hit and _t.time() - hit[0] < ttl:
        return hit[1]
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "FloodSense/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode())
    except Exception:
        if hit and _t.time() - hit[0] < 6 * 3600:
            return hit[1]
        raise
    JSON_CACHE[url] = (_t.time(), data)
    return data


def live_for(lat: float, lon: float, name: str):
    out = {"city": name, "available": False}
    from concurrent.futures import ThreadPoolExecutor
    _u_r = ("https://flood-api.open-meteo.com/v1/flood"
            f"?latitude={lat}&longitude={lon}&daily=river_discharge&past_days=3&forecast_days=7")
    _pool = ThreadPoolExecutor(max_workers=1)
    _rf = _pool.submit(get_json, _u_r)                      # river call runs at the same time as the weather call
    try:
        w = get_json(
            "https://api.open-meteo.com/v1/forecast"
            f"?latitude={lat}&longitude={lon}"
            "&daily=precipitation_sum,precipitation_probability_max,temperature_2m_max,temperature_2m_min,weather_code"
            "&past_days=3&forecast_days=7&timezone=auto"
        )
        d = w["daily"]
        out["weather"] = [
            {"date": d["time"][i], "rain_mm": d["precipitation_sum"][i],
             "rain_prob": d["precipitation_probability_max"][i], "temp_max": d["temperature_2m_max"][i],
             "temp_min": d.get("temperature_2m_min", [None] * len(d["time"]))[i], "code": d.get("weather_code", [None] * len(d["time"]))[i]}
            for i in range(len(d["time"]))
        ]
        out["available"] = True
    except Exception as e:  # network, DNS, API shape...
        out["weather_error"] = type(e).__name__
    try:
        r = _rf.result(timeout=8)
        d = r["daily"]
        out["river"] = [{"date": d["time"][i], "discharge": d["river_discharge"][i]} for i in range(len(d["time"]))]
        out["available"] = True
    except Exception as e:
        out["river_error"] = type(e).__name__
    _pool.shutdown(wait=False)
    return out



# ---- free automatic weather: rain and river flow for every city from Open-Meteo (no key, no hardware)
def feed_status(rain_today: float, ratio: Optional[float]) -> str:
    if rain_today >= 50 or (ratio is not None and ratio >= 1.8):
        return "danger"
    if rain_today >= 20 or (ratio is not None and ratio >= 1.3):
        return "warning"
    return "normal"


def live_logged(lat: float, lon: float, name: str):
    import time as _t
    t0 = _t.time()
    r = live_for(lat, lon, name)
    try:
        ops_db.run("insert into live_calls(ok,seconds,what,created_at) values(?,?,?,?)",
                   (int(bool(r.get("available")) and "weather_error" not in r), round(_t.time() - t0, 3), name, ops_db.now()))
    except Exception:
        pass
    return r
