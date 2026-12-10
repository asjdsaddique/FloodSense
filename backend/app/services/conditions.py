"""Weather and air quality for any point, from Open-Meteo (free, no key): temperature, rain, fog, wind, UV and the US AQI with pollutants.
Answers are cached for 10 minutes by live_weather.get_json, and the last good answer is reused if the network fails."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional

from app.services.live_weather import get_json

# WMO weather code -> (label, icon key)
WMO = {0: ("Clear sky", "clear"), 1: ("Mainly clear", "clear"), 2: ("Partly cloudy", "partly"), 3: ("Overcast", "cloudy"),
       45: ("Fog", "fog"), 48: ("Freezing fog", "fog"), 51: ("Light drizzle", "drizzle"), 53: ("Drizzle", "drizzle"), 55: ("Heavy drizzle", "drizzle"),
       56: ("Freezing drizzle", "drizzle"), 57: ("Freezing drizzle", "drizzle"), 61: ("Light rain", "rain"), 63: ("Rain", "rain"), 65: ("Heavy rain", "rain"),
       66: ("Freezing rain", "rain"), 67: ("Freezing rain", "rain"), 71: ("Light snow", "snow"), 73: ("Snow", "snow"), 75: ("Heavy snow", "snow"), 77: ("Snow grains", "snow"),
       80: ("Rain showers", "rain"), 81: ("Rain showers", "rain"), 82: ("Violent rain showers", "rain"), 85: ("Snow showers", "snow"), 86: ("Snow showers", "snow"),
       95: ("Thunderstorm", "storm"), 96: ("Thunderstorm with hail", "storm"), 99: ("Thunderstorm with hail", "storm")}
RAINY = {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}


def describe(code: Optional[int]) -> Dict:
    label, icon = WMO.get(int(code), ("Unknown", "cloudy")) if code is not None else ("Unknown", "cloudy")
    return {"code": code, "label": label, "icon": icon}


# US AQI bands: (upper bound, category, colour)
AQI_BANDS = [(50, "Good", "#16a34a"), (100, "Moderate", "#eab308"), (150, "Unhealthy for sensitive groups", "#f97316"),
             (200, "Unhealthy", "#dc2626"), (300, "Very unhealthy", "#9333ea"), (10_000, "Hazardous", "#7f1d1d")]


def aqi_band(v: Optional[float]) -> Dict:
    if v is None:
        return {"category": "No data", "color": "#94a3b8"}
    for hi, cat, col in AQI_BANDS:
        if v <= hi:
            return {"category": cat, "color": col}
    return {"category": "Hazardous", "color": "#7f1d1d"}


def compass(deg: Optional[float]) -> str:
    if deg is None:
        return ""
    return ["N", "NE", "E", "SE", "S", "SW", "W", "NW"][int(((deg % 360) + 22.5) // 45) % 8]


def tips(cur: Dict, aqi: Optional[float], pm25: Optional[float]) -> List[Dict]:
    """Plain rules, not model output: what the conditions mean for people today."""
    out: List[Dict] = []
    code, vis, t = cur.get("code"), cur.get("visibility_m"), cur.get("temp")
    if code in (45, 48) or (vis is not None and vis < 1000):
        out.append({"level": "warn", "text": f"Fog{f': visibility about {round(vis)} m' if vis is not None else ''}. Drive slowly with low-beam lights and keep your distance."})
    if code in RAINY or (cur.get("precip_mm") or 0) >= 0.2:
        heavy = code in (65, 82, 95, 96, 99) or (cur.get("precip_mm") or 0) >= 7
        out.append({"level": "danger" if heavy else "info", "text": ("Heavy rain now: stay away from low-lying roads, underpasses and river banks." if heavy else "It is raining now. Roads can become slippery; check the weekly flood risk below.")})
    if code in (95, 96, 99):
        out.append({"level": "danger", "text": "Thunderstorm: stay indoors, away from trees, poles and open water."})
    if t is not None and t >= 40:
        out.append({"level": "warn", "text": f"Extreme heat ({round(t)}°C). Drink water often and avoid the afternoon sun."})
    elif t is not None and t <= 4:
        out.append({"level": "info", "text": f"Very cold ({round(t)}°C). Keep warm, especially children and elderly people."})
    if (cur.get("wind_kmh") or 0) >= 40 or (cur.get("gust_kmh") or 0) >= 60:
        out.append({"level": "warn", "text": "Strong wind. Secure loose objects and avoid weak structures."})
    if (cur.get("uv") or 0) >= 8:
        out.append({"level": "info", "text": "Very high UV. Use shade, a hat and sun cream at midday."})
    if aqi is not None:
        if aqi >= 201:
            out.append({"level": "danger", "text": "Air quality is very unhealthy. Stay indoors, close windows and wear an N95 mask outside."})
        elif aqi >= 151:
            out.append({"level": "warn", "text": "Air quality is unhealthy. Everyone should limit time outdoors; children and people with asthma should stay in."})
        elif aqi >= 101:
            out.append({"level": "warn", "text": "Air quality is unhealthy for sensitive groups (children, elderly, asthma, heart disease): reduce outdoor effort."})
    return out


def _weather(lat: float, lon: float) -> Dict:
    return get_json("https://api.open-meteo.com/v1/forecast"
                    f"?latitude={lat}&longitude={lon}"
                    "&current=temperature_2m,apparent_temperature,relative_humidity_2m,is_day,precipitation,weather_code,cloud_cover,pressure_msl,wind_speed_10m,wind_direction_10m,wind_gusts_10m,visibility,uv_index"
                    "&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,precipitation_probability_max,uv_index_max,wind_speed_10m_max"
                    "&forecast_days=7&timezone=auto")


def _air(lat: float, lon: float) -> Dict:
    return get_json("https://air-quality-api.open-meteo.com/v1/air-quality"
                    f"?latitude={lat}&longitude={lon}"
                    "&current=us_aqi,pm10,pm2_5,carbon_monoxide,nitrogen_dioxide,sulphur_dioxide,ozone,dust"
                    "&hourly=us_aqi&forecast_days=5&timezone=auto")


def conditions(lat: float, lon: float, name: str = "") -> Dict:
    out: Dict = {"place": name, "lat": lat, "lon": lon, "weather_ok": False, "aqi_ok": False}
    with ThreadPoolExecutor(max_workers=2) as pool:
        fw, fa = pool.submit(_weather, lat, lon), pool.submit(_air, lat, lon)
        try:
            w = fw.result(timeout=10)
            c, d = w["current"], w["daily"]
            code = c.get("weather_code")
            cur = {**describe(code), "temp": c.get("temperature_2m"), "feels_like": c.get("apparent_temperature"), "humidity": c.get("relative_humidity_2m"),
                   "is_day": bool(c.get("is_day", 1)), "precip_mm": c.get("precipitation"), "cloud": c.get("cloud_cover"), "pressure": c.get("pressure_msl"),
                   "wind_kmh": c.get("wind_speed_10m"), "wind_dir": compass(c.get("wind_direction_10m")), "gust_kmh": c.get("wind_gusts_10m"),
                   "visibility_m": c.get("visibility"), "uv": c.get("uv_index"), "time": c.get("time")}
            cur["foggy"] = code in (45, 48) or (cur["visibility_m"] is not None and cur["visibility_m"] < 1000)
            cur["raining"] = code in RAINY or (cur["precip_mm"] or 0) >= 0.2
            out["current"] = cur
            out["daily"] = [{"date": d["time"][i], **describe(d["weather_code"][i]), "tmax": d["temperature_2m_max"][i], "tmin": d["temperature_2m_min"][i], "rain_mm": d["precipitation_sum"][i],
                             "rain_prob": d["precipitation_probability_max"][i], "uv_max": d["uv_index_max"][i], "wind_max": d["wind_speed_10m_max"][i]} for i in range(len(d["time"]))]
            out["weather_ok"] = True
        except Exception as e:                                               # noqa: BLE001
            out["weather_error"] = type(e).__name__
        aq = None
        try:
            a = fa.result(timeout=10)
            c = a["current"]
            v = c.get("us_aqi")
            by_day: Dict[str, float] = {}
            for tstr, val in zip(a["hourly"]["time"], a["hourly"]["us_aqi"]):
                if val is not None:
                    by_day[tstr[:10]] = max(by_day.get(tstr[:10], 0), val)
            pol = {"PM2.5": c.get("pm2_5"), "PM10": c.get("pm10"), "NO2": c.get("nitrogen_dioxide"), "O3": c.get("ozone"), "SO2": c.get("sulphur_dioxide"), "CO": c.get("carbon_monoxide"), "Dust": c.get("dust")}
            aq = {"us_aqi": v, **aqi_band(v), "pollutants": {k: (round(x, 1) if x is not None else None) for k, x in pol.items()}, "pm25": c.get("pm2_5"),
                  "daily": [{"date": k, "us_aqi": round(x), **aqi_band(x)} for k, x in sorted(by_day.items())]}
            out["aqi"] = aq
            out["aqi_ok"] = v is not None
        except Exception as e:                                               # noqa: BLE001
            out["aqi_error"] = type(e).__name__
    out["tips"] = tips(out.get("current", {}), (out.get("aqi") or {}).get("us_aqi"), (out.get("aqi") or {}).get("pm25")) if (out["weather_ok"] or out["aqi_ok"]) else []
    out["source"] = "Open-Meteo weather + Open-Meteo air quality (CAMS)"
    return out
