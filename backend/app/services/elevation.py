"""Real terrain for any place in Pakistan: elevation grid from the Open-Meteo Elevation API (Copernicus DEM, 90 m, free, no key).
A 20 km x 20 km window is sampled on a 40 x 40 grid (1,600 points = 16 requests of 100 points, fetched in parallel), cached in memory and on disk."""
from __future__ import annotations

import hashlib
import json
import math
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, Tuple

import numpy as np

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
        """One request of up to 100 points. Retries on rate limits / hiccups; the error names the HTTP status so problems are easy to see."""
        url = ("https://api.open-meteo.com/v1/elevation?latitude=" + ",".join(f"{a:.5f}" for a, _ in ch) + "&longitude=" + ",".join(f"{b:.5f}" for _, b in ch))
        last = "no answer"
        for attempt in range(4):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "FloodSense/1.0 (student flood project)"})
                with urllib.request.urlopen(req, timeout=15) as r:
                    e = json.loads(r.read().decode()).get("elevation")
                if e and len(e) == len(ch):
                    return e
                last = "unexpected answer"
            except urllib.error.HTTPError as ex:
                last = f"HTTP {ex.code}"
                if ex.code not in (429, 500, 502, 503, 504):
                    break
            except Exception as ex:                                        # noqa: BLE001
                last = type(ex).__name__
            time.sleep(0.8 * (2 ** attempt))
        raise ElevationError(last)

    def topo(ch):
        """Backup source (OpenTopoData SRTM 90 m), one request per second."""
        loc = "|".join(f"{a:.5f},{b:.5f}" for a, b in ch)
        req = urllib.request.Request("https://api.opentopodata.org/v1/srtm90m?locations=" + loc, headers={"User-Agent": "FloodSense/1.0"})
        with urllib.request.urlopen(req, timeout=20) as r:
            res = json.loads(r.read().decode())["results"]
        if len(res) != len(ch):
            raise ElevationError("unexpected answer")
        return [x["elevation"] if x["elevation"] is not None else 0.0 for x in res]

    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            parts = list(pool.map(one, chunks))
    except Exception as e1:                                                # noqa: BLE001
        try:
            parts = []
            for ch in chunks:
                parts.append(topo(ch))
                time.sleep(1.1)
        except Exception as e2:                                            # noqa: BLE001
            raise ElevationError(f"Elevation data could not be fetched (Open-Meteo: {e1}; backup: {type(e2).__name__}).") from e2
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
