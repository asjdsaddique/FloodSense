"""Flood digital twin (F3) - a small elevation-based simulator and personal evacuation planner.

Terrain: a cropped DEM for ONE pilot district (the Indus floodplain at Sukkur, Sindh).
  * If backend/data/dem/pilot_dem.npy (or a GeoTIFF read through rasterio) exists, it is used.
  * Otherwise a deterministic synthetic floodplain DEM is generated so the demo runs offline.
    The synthetic terrain is clearly labelled "synthetic" in every API response.

Simulation: water level W = river bed + rise. A cell floods when it is lower than W AND is connected to the river
through other flooded cells. Arrival time is a Dijkstra search where a cell cannot flood before the river has risen
to its height (rise_rate m/h) and water needs travel time across the floodplain (speed grows with water head).

Everything is NumPy + heapq: no GPU, no network.
"""
from __future__ import annotations

import heapq
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

DATA = Path(__file__).resolve().parents[2] / "data"

# ---- pilot district geometry -------------------------------------------------
PILOT = {"id": "sukkur-pilot", "name": "Sukkur pilot district (Indus floodplain)", "lat": 27.7052, "lon": 68.8574}
N = 80                      # grid is N x N cells
CELL_M = 250.0              # metres per cell -> 20 km x 20 km
RIVER_BED_M = 55.0
KM_PER_DEG_LAT = 110.574
KM_PER_DEG_LON = 111.320 * math.cos(math.radians(PILOT["lat"]))
HALF_KM = N * CELL_M / 2000.0
BOUNDS = {  # south, west, north, east
    "south": PILOT["lat"] - HALF_KM / KM_PER_DEG_LAT, "north": PILOT["lat"] + HALF_KM / KM_PER_DEG_LAT,
    "west": PILOT["lon"] - HALF_KM / KM_PER_DEG_LON, "east": PILOT["lon"] + HALF_KM / KM_PER_DEG_LON,
}


def latlon_to_cell(lat: float, lon: float) -> Optional[Tuple[int, int]]:
    """(row, col) with row 0 at the NORTH edge. None when outside the DEM."""
    if not (BOUNDS["south"] <= lat <= BOUNDS["north"] and BOUNDS["west"] <= lon <= BOUNDS["east"]):
        return None
    r = int((BOUNDS["north"] - lat) / (BOUNDS["north"] - BOUNDS["south"]) * N)
    c = int((lon - BOUNDS["west"]) / (BOUNDS["east"] - BOUNDS["west"]) * N)
    return min(N - 1, max(0, r)), min(N - 1, max(0, c))


def cell_to_latlon(r: float, c: float) -> Tuple[float, float]:
    lat = BOUNDS["north"] - (r + 0.5) / N * (BOUNDS["north"] - BOUNDS["south"])
    lon = BOUNDS["west"] + (c + 0.5) / N * (BOUNDS["east"] - BOUNDS["west"])
    return lat, lon


# ---- terrain -------------------------------------------------------------------
def _synthetic_dem() -> Tuple[np.ndarray, np.ndarray]:
    """Return (elevation[m], river_mask). Deterministic: no random numbers, only sines."""
    yy, xx = np.mgrid[0:N, 0:N]
    y = yy / (N - 1)
    x = xx / (N - 1)
    centre = 0.42 + 0.09 * np.sin(2 * math.pi * y * 1.4 + 0.6) + 0.03 * np.sin(2 * math.pi * y * 3.1)
    dist_km = np.abs(x - centre) * N * CELL_M / 1000.0
    # floodplain rises gently away from the river, the east side climbs to higher ground
    plain = RIVER_BED_M + 1.6 * dist_km ** 0.78
    east_rise = 14.0 * np.clip((x - 0.66) / 0.34, 0, 1) ** 1.6
    west_rise = 6.0 * np.clip((0.18 - x) / 0.18, 0, 1) ** 1.4
    undulation = 0.9 * np.sin(2 * math.pi * (x * 5.2 + y * 3.7)) + 0.6 * np.sin(2 * math.pi * (x * 11.0 - y * 7.0))
    dem = plain + east_rise + west_rise + undulation * np.clip(dist_km / 4.0, 0, 1)
    # embankment (bund) on the east bank with two gaps; keeps part of the town dry until it is overtopped
    bund = (np.abs(x - (centre + 0.075)) < 0.012) & ~(((y > 0.30) & (y < 0.36)) | ((y > 0.72) & (y < 0.77)))
    dem = np.where(bund, dem + 3.2, dem)
    river = dist_km < 0.35
    dem = np.where(river, RIVER_BED_M + 0.25 * dist_km, dem)
    return dem.astype(np.float32), river


def load_dem() -> Tuple[np.ndarray, np.ndarray, str]:
    npy = DATA / "dem" / "pilot_dem.npy"
    if npy.exists():
        dem = np.load(npy).astype(np.float32)
        if dem.shape == (N, N):
            river = dem <= dem.min() + 0.6
            return dem, river, "real DEM (pilot_dem.npy)"
    return (*_synthetic_dem(), "synthetic floodplain DEM (replace with Copernicus/SRTM crop: see docs)")


DEM, RIVER, DEM_SOURCE = load_dem()
if DEM_SOURCE.startswith("real"):
    # a real crop sits at its own height: take the river bed from the data (or pilot_dem.json) instead of the synthetic 55 m
    RIVER_BED_M = float(np.median(DEM[RIVER]))
    try:
        import json as _json
        RIVER_BED_M = float(_json.loads((DATA / "dem" / "pilot_dem.json").read_text())["river_bed_m"])
    except Exception:
        pass

# ---- simulation ------------------------------------------------------------------
_NB4 = [(-1, 0), (1, 0), (0, -1), (0, 1)]


@dataclass
class SimResult:
    rise_m: float
    rate_m_per_h: float
    water_level: float
    depth: np.ndarray          # metres, 0 where dry
    arrival_h: np.ndarray      # hours until water arrives, inf where never
    flooded_cells: int


def simulate(rise_m: float, rate_m_per_h: float = 0.35) -> SimResult:
    """Dijkstra flood-fill. rise_m: river rise above bed (m). rate: how fast the river climbs (m/h)."""
    rise_m = float(max(0.0, min(rise_m, 25.0)))
    rate = float(max(0.02, min(rate_m_per_h, 3.0)))
    W = RIVER_BED_M + rise_m
    arrival = np.full((N, N), np.inf, dtype=np.float64)
    heap: List[Tuple[float, int, int]] = []
    rs, cs = np.nonzero(RIVER)
    for r, c in zip(rs, cs):
        arrival[r, c] = 0.0
        heapq.heappush(heap, (0.0, int(r), int(c)))
    while heap:
        t, r, c = heapq.heappop(heap)
        if t > arrival[r, c]:
            continue
        for dr, dc in _NB4:
            nr, nc = r + dr, c + dc
            if not (0 <= nr < N and 0 <= nc < N):
                continue
            e = float(DEM[nr, nc])
            if e >= W:
                continue
            head = max(0.05, W - e)                         # more head -> faster flow
            speed = min(1.5, 0.12 + 0.55 * head)            # m/s across the floodplain
            travel_h = CELL_M / speed / 3600.0
            rise_t = max(0.0, (e - RIVER_BED_M)) / rate     # river has not reached this height before this
            nt = max(t + travel_h, rise_t)
            if nt < arrival[nr, nc]:
                arrival[nr, nc] = nt
                heapq.heappush(heap, (nt, nr, nc))
    flooded = np.isfinite(arrival)
    depth = np.where(flooded, np.maximum(0.0, W - DEM), 0.0)
    return SimResult(rise_m, rate, W, depth.astype(np.float32), arrival, int(flooded.sum()))


def grid_payload(sim: SimResult, with_dem: bool = True) -> Dict:
    arr = np.where(np.isfinite(sim.arrival_h), np.round(sim.arrival_h, 2), -1.0)
    out = {
        "n": N, "cell_m": CELL_M, "bounds": BOUNDS, "dem_source": DEM_SOURCE, "river_bed_m": RIVER_BED_M,
        "rise_m": sim.rise_m, "rate_m_per_h": sim.rate_m_per_h, "water_level_m": round(sim.water_level, 2),
        "depth": np.round(sim.depth, 2).ravel().tolist(), "arrival_h": arr.ravel().tolist(),
        "flooded_cells": sim.flooded_cells, "flooded_km2": round(sim.flooded_cells * CELL_M * CELL_M / 1e6, 2),
        "max_depth_m": round(float(sim.depth.max()), 2),
    }
    if with_dem:
        out["elevation"] = np.round(DEM, 1).ravel().tolist()
        out["river"] = RIVER.astype(int).ravel().tolist()
    return out


def impact_at(sim: SimResult, lat: float, lon: float) -> Dict:
    cell = latlon_to_cell(lat, lon)
    if cell is None:
        return {"in_model": False}
    r, c = cell
    a = float(sim.arrival_h[r, c])
    return {"in_model": True, "row": r, "col": c, "elevation_m": round(float(DEM[r, c]), 1),
            "floods": bool(np.isfinite(a)), "arrival_h": None if not np.isfinite(a) else round(a, 2),
            "depth_m": round(float(sim.depth[r, c]), 2),
            "margin_m": round(float(sim.water_level - DEM[r, c]), 2)}


def tiles(sim: SimResult, tile: int = 8, thresh: float = 0.15) -> List[Dict]:
    """Aggregate cells into map tiles (like satellite image tiles): flooded when >= thresh of the cells are wet."""
    out = []
    for r0 in range(0, N, tile):
        for c0 in range(0, N, tile):
            block = sim.depth[r0:r0 + tile, c0:c0 + tile]
            frac = float((block > 0.05).mean())
            out.append({"id": f"t{r0 // tile}_{c0 // tile}", "row": r0 // tile, "col": c0 // tile,
                        "flooded_fraction": round(frac, 3), "flooded": frac >= thresh,
                        "max_depth_m": round(float(block.max()), 2),
                        "source": "dem-simulation"})
    return out


# ---- evacuation planner ------------------------------------------------------------
PREP_MIN_BASE = 25


def household_needs(h: Dict) -> Dict:
    """Turn a household profile into preparation time, travel speed and required shelter facilities."""
    size = max(1, int(h.get("size", 1)))
    elderly = int(h.get("elderly", 0))
    disabled = int(h.get("disabled", 0))
    children = int(h.get("children", 0))
    livestock = int(h.get("livestock", 0))
    vehicle = bool(h.get("vehicle", False))
    prep = PREP_MIN_BASE + 4 * size + 20 * min(elderly + disabled, 3) + 8 * min(children, 4) + (45 if livestock else 0)
    slow = elderly > 0 or disabled > 0
    if vehicle:
        speed_kmh = 22.0 if not livestock else 14.0        # trailer / animals slow the convoy
    else:
        speed_kmh = 2.5 if slow else 4.0
    need = {"women_children": children > 0, "medical": elderly + disabled > 0, "accessible": disabled > 0, "livestock": livestock > 0}
    return {"size": size, "prep_min": int(prep), "speed_kmh": speed_kmh, "needs": need, "vehicle": vehicle,
            "slow": slow, "livestock": livestock, "elderly": elderly, "disabled": disabled, "children": children}


def route_time_dependent(sim: SimResult, start: Tuple[int, int], goal: Tuple[int, int], depart_h: float, speed_kmh: float,
                         vehicle: bool) -> Optional[Dict]:
    """Time-dependent Dijkstra. A cell is blocked once flood water has arrived there (arrival <= current time).
    Walking needs depth < 0.3 m to wade; vehicles are stopped by 0.15 m. Moving through wet cells costs extra time."""
    spd = speed_kmh * 1000.0 / 3600.0                      # m/s
    step = CELL_M / spd / 3600.0                           # hours per straight cell
    limit = 0.15 if vehicle else 0.30
    dist = {start: depart_h}
    prev: Dict[Tuple[int, int], Tuple[int, int]] = {}
    heap = [(depart_h, start)]
    while heap:
        t, cur = heapq.heappop(heap)
        if t > dist.get(cur, 1e9):
            continue
        if cur == goal:
            break
        r, c = cur
        for dr, dc in _NB4:
            nr, nc = r + dr, c + dc
            if not (0 <= nr < N and 0 <= nc < N):
                continue
            nt = t + step
            a = sim.arrival_h[nr, nc]
            if np.isfinite(a) and a <= nt and sim.depth[nr, nc] > limit:
                continue                                    # already under water by the time we get there
            if RIVER[nr, nc]:
                continue                                    # no crossing the river channel (no bridge in the model)
            slope = abs(float(DEM[nr, nc] - DEM[r, c])) / CELL_M
            nt += step * min(0.8, slope * 25)               # climbing is slower
            if nt < dist.get((nr, nc), 1e9):
                dist[(nr, nc)] = nt
                prev[(nr, nc)] = cur
                heapq.heappush(heap, (nt, (nr, nc)))
    if goal not in dist:
        return None
    path = [goal]
    while path[-1] != start:
        path.append(prev[path[-1]])
    path.reverse()
    return {"path": path, "eta_h": round(dist[goal] - depart_h, 3), "arrive_abs_h": round(dist[goal], 3),
            "distance_km": round((len(path) - 1) * CELL_M / 1000.0, 2)}


def plan_evacuation(sim: SimResult, home_lat: float, home_lon: float, household: Dict, shelters: List[Dict]) -> Dict:
    """Personal plan: when to leave, safest route, suitable shelter, checklist. Pure rules (no LLM needed)."""
    hn = household_needs(household)
    imp = impact_at(sim, home_lat, home_lon)
    if not imp["in_model"]:
        return {"ok": False, "reason": "outside_model",
                "message": "This location is outside the pilot-district elevation model. Use the general Preparedness guide."}
    home_cell = (imp["row"], imp["col"])
    SAFETY_BUFFER_H = 0.5
    impact_h = imp["arrival_h"] if imp["floods"] else None

    candidates = []
    for s in shelters:
        sc = latlon_to_cell(s["lat"], s["lon"])
        if sc is None or s.get("condition") in ("closed", "full"):
            continue
        free = int(s["capacity"]) - int(s["occupancy"])
        if free < hn["size"]:
            continue
        s_imp = impact_at(sim, s["lat"], s["lon"])
        if s_imp.get("floods"):
            continue                                        # shelter itself would be flooded
        miss = [k for k, v in hn["needs"].items() if v and not s.get(k)]
        if "accessible" in miss or ("medical" in miss and hn["disabled"]):
            continue                                        # hard requirements
        rt = route_time_dependent(sim, home_cell, sc, 0.0, hn["speed_kmh"], hn["vehicle"])
        if not rt:
            continue
        score = rt["eta_h"] + 0.6 * len(miss) + (0.0 if s.get("verified") else 0.75) + (0.5 if s.get("condition") == "limited" else 0.0)
        candidates.append({"shelter": s, "route": rt, "missing": miss, "score": score, "free": free})
    candidates.sort(key=lambda c: c["score"])
    if not candidates:
        return {"ok": False, "reason": "no_shelter", "impact": imp, "household": hn,
                "message": "No suitable open shelter could be reached safely with the current model. Contact Rescue 1122."}

    best = candidates[0]
    eta_h = best["route"]["eta_h"]
    prep_h = hn["prep_min"] / 60.0
    if impact_h is None:
        leave_by_h = None
        status = "dry"
    else:
        leave_by_h = round(impact_h - prep_h - eta_h - SAFETY_BUFFER_H, 2)
        status = "leave_now" if leave_by_h <= 0 else "leave_later"
    # re-run the route starting at the real departure time so water arrival on the way is respected
    move_at = 0.0 if status == "dry" else max(0.0, leave_by_h) + prep_h     # start walking/driving after preparing
    sc = latlon_to_cell(best["shelter"]["lat"], best["shelter"]["lon"])
    timed = route_time_dependent(sim, home_cell, sc, move_at, hn["speed_kmh"], hn["vehicle"])
    route = timed or best["route"]
    pts = [cell_to_latlon(r, c) for r, c in route["path"][::2] + [route["path"][-1]]]
    alt = [{"shelter_id": c["shelter"]["id"], "name": c["shelter"]["name"], "eta_min": round(c["route"]["eta_h"] * 60),
            "missing": c["missing"]} for c in candidates[1:3]]

    def hm(h: float) -> str:
        m = int(round(h * 60))
        return f"{m // 60} h {m % 60:02d} min" if m >= 60 else f"{m} min"

    ev = []
    if status == "dry":
        ev.append("Your location stays dry in this scenario, but keep your emergency bag ready and re-check when the river level changes.")
    elif status == "leave_now":
        ev.append(f"Water is expected at your home in about {hm(impact_h)}. Leave NOW: you need about {hm(prep_h + eta_h)} to prepare and reach the shelter.")
    else:
        ev.append(f"Water is expected at your home in about {hm(impact_h)}. Start leaving in {hm(leave_by_h)} at the latest.")
    checklist = [
        "Identity cards (CNIC / B-form), phone, charger and power bank", "Drinking water for 3 days and dry food",
        "Medicines and prescriptions for every family member", "Cash, important papers in a waterproof bag",
        "Switch off gas, electricity and the main water valve", "Tell a neighbour or Home-Watch volunteer where you are going",
    ]
    if hn["children"]:
        checklist.append("Children: milk or baby food, spare clothes, a written note with your phone number on each child")
    if hn["elderly"] or hn["disabled"]:
        checklist.append("Mobility aids, spare batteries, a wheelchair-friendly route (a helper should walk with them)")
    if hn["livestock"]:
        checklist.append(f"Livestock ({hn['livestock']} animals): move them to high ground first, leave water and feed, tag them")
    if hn["vehicle"]:
        checklist.append("Fuel the vehicle now; avoid water deeper than 15 cm")
    checklist_ur = [
        "شناختی کارڈ / ب فارم، موبائل، چارجر اور پاور بینک", "تین دن کا پینے کا پانی اور خشک خوراک",
        "ہر فرد کی ادویات اور نسخے", "نقدی اور اہم کاغذات واٹر پروف تھیلے میں",
        "گیس، بجلی اور پانی کا مرکزی والو بند کر دیں", "کسی پڑوسی یا ہوم واچ رضاکار کو بتا دیں کہ آپ کہاں جا رہے ہیں",
    ]
    if hn["children"]:
        checklist_ur.append("بچے: دودھ یا بچوں کی خوراک، اضافی کپڑے، ہر بچے پر فون نمبر لکھ کر رکھیں")
    if hn["elderly"] or hn["disabled"]:
        checklist_ur.append("چلنے میں مدد کے آلات، اضافی بیٹریاں، اور کوئی مددگار ساتھ چلے")
    if hn["livestock"]:
        checklist_ur.append(f"مویشی ({hn['livestock']}): پہلے اونچی جگہ پہنچائیں، پانی اور چارہ چھوڑیں")
    if hn["vehicle"]:
        checklist_ur.append("گاڑی میں ایندھن بھر لیں؛ 15 سینٹی میٹر سے گہرے پانی سے بچیں")

    s = best["shelter"]
    return {
        "ok": True, "status": status, "impact": imp, "household": hn,
        "timeline": {"impact_h": impact_h, "prep_min": hn["prep_min"], "travel_min": round(eta_h * 60), "buffer_min": int(SAFETY_BUFFER_H * 60),
                     "leave_by_h": leave_by_h},
        "shelter": {k: s.get(k) for k in ("id", "name", "lat", "lon", "capacity", "occupancy", "verified", "condition", "food_ok", "water_ok",
                                           "medical", "women_children", "accessible", "livestock")},
        "missing_facilities": best["missing"], "distance_km": route["distance_km"],
        "route": [{"lat": round(a, 5), "lon": round(b, 5)} for a, b in pts], "alternatives": alt,
        "summary_en": " ".join(ev) + f" Go to {s['name']} ({route['distance_km']} km).",
        "summary_ur": ("آپ کے گھر کے مقام پر پانی نہیں پہنچے گا، پھر بھی ہنگامی بیگ تیار رکھیں۔" if status == "dry" else
                       (f"آپ کے گھر تک پانی تقریباً {hm(impact_h).replace('min', 'منٹ').replace('h', 'گھنٹے')} میں پہنچ سکتا ہے۔ "
                        + ("فوراً روانہ ہوں۔" if status == "leave_now" else f"زیادہ سے زیادہ {hm(leave_by_h).replace('min', 'منٹ').replace('h', 'گھنٹے')} میں روانہ ہوں۔")))
                      + f" پناہ گاہ: {s['name']} ({route['distance_km']} کلومیٹر)۔",
        "checklist_en": checklist, "checklist_ur": checklist_ur,
        "model": {"dem": DEM_SOURCE, "rise_m": sim.rise_m, "rate_m_per_h": sim.rate_m_per_h},
    }


def safe_high_ground(count: int = 8) -> List[Tuple[float, float]]:
    """Cells that stay dry in a 7 m flood, spread across the district - used to seed demo shelters (deterministic)."""
    sim = simulate(7.0, 0.5)
    ok = np.argwhere((~np.isfinite(sim.arrival_h)) & ~RIVER)
    if len(ok) == 0:
        return []
    order = np.random.default_rng(11).permutation(len(ok))
    picks: List[Tuple[int, int]] = []
    for i in order:
        r, c = int(ok[i][0]), int(ok[i][1])
        if all(abs(r - pr) + abs(c - pc) > 14 for pr, pc in picks):
            picks.append((r, c))
        if len(picks) >= count:
            break
    return [cell_to_latlon(r, c) for r, c in picks]
