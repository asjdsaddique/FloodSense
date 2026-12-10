"""Weather and air quality for any place (Open-Meteo, no key)."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.services import conditions as cond

router = APIRouter()


@router.get("/api/conditions")
def conditions(lat: float, lon: float, name: str = ""):
    """Current weather (temperature, rain, fog, wind, UV), a 7-day weather outlook and the US AQI with pollutants, plus plain-language tips."""
    if not (23.0 <= lat <= 38.0 and 60.0 <= lon <= 78.0):
        raise HTTPException(422, "Choose a place inside Pakistan.")
    return cond.conditions(lat, lon, name[:80])
