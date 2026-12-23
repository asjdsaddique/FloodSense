"""Hour-by-hour weather, air quality and estimated flood risk for the weekly cards. Open-Meteo, no key."""
from concurrent.futures import ThreadPoolExecutor

from app.services.conditions import _weather
from app.services.live_weather import get_json


def fetch(lat: float, lon: float):
    """(current weather, hourly weather, hourly AQI). Any part that cannot be loaded is empty."""
    urls = (f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
            "&hourly=temperature_2m,precipitation,precipitation_probability&past_days=1&forecast_days=7&timezone=auto",
            f"https://air-quality-api.open-meteo.com/v1/air-quality?latitude={lat}&longitude={lon}"
            "&hourly=us_aqi&forecast_days=7&timezone=auto")
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = [pool.submit(_weather, lat, lon)] + [pool.submit(get_json, u) for u in urls]
    out = []
    for job, key in zip(jobs, ("current", "hourly", "hourly")):
        try:
            out.append(job.result()[key])
        except Exception:                                                    # noqa: BLE001
            out.append({})
    return out
