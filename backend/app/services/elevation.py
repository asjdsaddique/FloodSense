"""Real terrain for any place in Pakistan: elevation grid from the Open-Meteo Elevation API (Copernicus DEM, 90 m, free, no key).
A 20 km x 20 km window is sampled on a 40 x 40 grid (1,600 points = 16 requests of 100 points, fetched in parallel), cached in memory and on disk."""
from __future__ import annotations

import hashlib
import math
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, Tuple

import numpy as np

from app.services.live_weather import get_json

CACHE_DIR = Path(__file__).resolve().parents[2] / "data" / "dem_cache"
SNAP = 0.05                                      # centres are snapped to 0.05 deg (~5 km) so nearby requests share one terrain
_MEM: Dict[str, Tuple[np.ndarray, Dict]] = {}
_LOCK = threading.Lock()


class ElevationError(RuntimeError):
    pass


def snap(v: float) -> float:
    return round(round(v / SNAP) * SNAP, 4)


def _geometry(lat: float, lon: float, size_km: float, n: int) -> Dict:
    km_lat, km_lon = 110.574, 111.320 * math.cos(math.radians(lat))
    half = size_km / 2.0
    return {"south": lat - half / km_lat, "north": lat + half / km_lat, "west": lon - half / km_lon, "east": lon + half / km_lon, "cell_m": size_km * 1000.0 / n}


def fetch_grid(lat: float, lon: float, size_km: float = 20.0, n: int = 40) -> Tuple[np.ndarray, Dict]:
    """(elevation[n, n] in metres with row 0 at the NORTH edge, geometry). Raises ElevationError when the data cannot be fetched."""
    lat, lon = snap(lat), snap(lon)
    key = f"{lat}_{lon}_{size_km}_{n}"
    with _LOCK:
        if key in _MEM:
            return _MEM[key]
    f = CACHE_DIR / (hashlib.sha1(key.encode()).hexdigest()[:16] + ".npy")
    g = _geometry(lat, lon, size_km, n)
    if f.exists():
        try:
            out = (np.load(f).astype(np.float32), g)
            with _LOCK:
                _MEM[key] = out
            return out
        except Exception:                                                  # noqa: BLE001
            pass
    lats = [g["north"] - (r + 0.5) / n * (g["north"] - g["south"]) for r in range(n)]
    lons = [g["west"] + (c + 0.5) / n * (g["east"] - g["west"]) for c in range(n)]
    pts = [(la, lo) for la in lats for lo in lons]
    chunks = [pts[i:i + 100] for i in range(0, len(pts), 100)]

    def one(ch):
        url = ("https://api.open-meteo.com/v1/elevation?latitude=" + ",".join(f"{a:.5f}" for a, _ in ch) + "&longitude=" + ",".join(f"{b:.5f}" for _, b in ch))
        d = get_json(url, timeout=12.0, ttl=30 * 86400.0)
        e = d.get("elevation")
        if not e or len(e) != len(ch):
            raise ElevationError("unexpected elevation answer")
        return e
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            parts = list(pool.map(one, chunks))
    except Exception as e:                                                 # noqa: BLE001
        raise ElevationError(f"Elevation data could not be fetched ({type(e).__name__}).") from e
    dem = np.array([v for p in parts for v in p], dtype=np.float32).reshape(n, n)
    if not np.isfinite(dem).all():
        dem = np.where(np.isfinite(dem), dem, np.nanmedian(dem))
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        np.save(f, dem)
    except Exception:                                                      # noqa: BLE001
        pass
    with _LOCK:
        if len(_MEM) > 24:
            _MEM.pop(next(iter(_MEM)))
        _MEM[key] = (dem, g)
    return dem, g
