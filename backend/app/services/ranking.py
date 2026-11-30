"""Risk ranking of every area (cached for 60 seconds, cleared when areas change)."""
from __future__ import annotations

from typing import Any, Dict, List


from app.routers import accounts
from app.services.risk_model import level_for, run_model

RANK_MEMO: Dict[str, Any] = {"t": 0.0, "v": -1, "data": None}


def rank_all() -> List[dict]:
    import time as _t
    if RANK_MEMO["data"] is not None and _t.time() - RANK_MEMO["t"] < 60 and RANK_MEMO["v"] == accounts.CITY_VERSION[0]:
        return RANK_MEMO["data"]
    data = rank_all_uncached()
    RANK_MEMO.update(t=_t.time(), v=accounts.CITY_VERSION[0], data=data)
    return data


def rank_all_uncached() -> List[dict]:
    out = []
    for c in accounts.all_cities(include_private=False):
        p = run_model(c["f"], c.get("level", "Medium"))
        lv = level_for(p)
        out.append({"id": c["id"], "name": c["name"], "province": c["province"], "lat": c["lat"], "lon": c["lon"], "probability": p, "level": lv["level"], "color": lv["color"]})
    out.sort(key=lambda r: -r["probability"])
    return out
