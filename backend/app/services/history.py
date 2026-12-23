"""Last 12 months (so every month Jan-Dec has its latest real data): weather, air quality and river flow from Open-Meteo."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from app.services.live_weather import get_json


def start_of_window(today: date) -> date:
    return date(today.year - 1, today.month + 1, 1) if today.month < 12 else date(today.year, 1, 1)


def fetch(lat: float, lon: float, today: date):
    where = f"latitude={lat}&longitude={lon}&start_date={start_of_window(today)}&end_date={today}&timezone=auto"
    urls = {"weather": ("daily", f"https://archive-api.open-meteo.com/v1/archive?{where}&daily=temperature_2m_max,temperature_2m_min,precipitation_sum"),
            "air": ("hourly", f"https://air-quality-api.open-meteo.com/v1/air-quality?{where}&hourly=us_aqi"),
            "river": ("daily", f"https://flood-api.open-meteo.com/v1/flood?{where}&daily=river_discharge")}
    out = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = {k: pool.submit(get_json, u, 15.0, 6 * 3600) for k, (_, u) in urls.items()}
    for k, job in jobs.items():
        try:
            out[k] = job.result()[urls[k][0]]
        except Exception:                                                    # noqa: BLE001
            out[k] = {}
    return out
