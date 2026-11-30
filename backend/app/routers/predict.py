"""Flood-risk prediction: single, CSV batch, many areas, ranking and model info."""
from __future__ import annotations

import io
from datetime import datetime, timezone
from typing import Dict, List, Optional

import numpy as np
import pandas as pd
from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field

from app.core.auth import get_actor
from app.core.config import HIGH_RISK_THRESHOLD
from app.domain.cities import CITIES, FACTORS
from app.services.history_store import HISTORY_LOCK, read_history, write_history
from app.services.risk_model import FACTOR_KEYS, MODEL_SUMMARY, RAW_COEF, RISK_MODEL, explain, level_for, run_model, validate_factors
from app.routers import accounts

router = APIRouter()


@router.get("/api/meta")
def meta():
    return {
        "factors": [
            {"key": k, "label": l, "group": g, "hint": h, "weight": round(RAW_COEF[k] * 200, 4)}
            for k, l, g, h in FACTORS
        ],
        "monsoon_levels": ["Low", "Medium", "High"],
        "threshold": HIGH_RISK_THRESHOLD,
        "model": {
            "name": MODEL_SUMMARY["best_model"],
            "test_r2": MODEL_SUMMARY["test_r2"],
            "test_mae": MODEL_SUMMARY["test_mae"],
            "formula": MODEL_SUMMARY["target_formula"],
        },
        "levels": [
            {"level": "Low", "range": "below 45%", "color": "#10b981"},
            {"level": "Moderate", "range": "45% to 55%", "color": "#f59e0b"},
            {"level": "High", "range": "55% to 65%", "color": "#f97316"},
            {"level": "Severe", "range": "65% and above", "color": "#ef4444"},
        ],
    }


class PredictIn(BaseModel):
    factors: Dict[str, float]
    monsoon_level: str = Field("Medium", pattern="^(Low|Medium|High)$")
    city_id: Optional[str] = None
    city_name: Optional[str] = None
    save: bool = True



@router.post("/api/predict")
def predict(body: PredictIn, actor=Depends(get_actor)):
    if body.save and not actor:
        raise HTTPException(401, "Please sign in to save predictions.")
    values = validate_factors(body.factors)
    p = run_model(values, body.monsoon_level)
    lv = level_for(p)
    ex = explain(values, p)
    result = {
        "probability": p,
        "percent": round(p * 100, 2),
        "high_risk": p >= HIGH_RISK_THRESHOLD,
        "threshold": HIGH_RISK_THRESHOLD,
        **lv,
        **ex,
        "model": MODEL_SUMMARY["best_model"],
    }
    if body.save:
        entry = {
            "id": datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f"),
            "time": datetime.now(timezone.utc).isoformat(),
            "user_id": actor["id"],
            "city_id": body.city_id,
            "city": body.city_name or "Custom input",
            "monsoon_level": body.monsoon_level,
            "probability": p,
            "level": lv["level"],
            "color": lv["color"],
            "factors": values,
        }
        with HISTORY_LOCK:
            items = read_history()
            items.append(entry)
            write_history(items)
        result["history_id"] = entry["id"]
    return result


@router.get("/api/template.csv")
def template_csv():
    c = CITIES[0]
    cols = ["city"] + FACTOR_KEYS + ["monsoon_level"]
    rows = [[c["name"]] + [c["f"][k] for k in FACTOR_KEYS] + [c["level"]],
            ["Example 2"] + [5] * len(FACTOR_KEYS) + ["Medium"]]
    buf = io.StringIO()
    pd.DataFrame(rows, columns=cols).to_csv(buf, index=False)
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": "attachment; filename=floodsense_template.csv"})


@router.post("/api/predict-batch")
async def predict_batch(file: UploadFile = File(...)):
    raw = await file.read()
    try:
        df = pd.read_csv(io.BytesIO(raw))
    except Exception:
        raise HTTPException(400, "Could not read that file as CSV")
    if len(df) == 0:
        raise HTTPException(422, "The CSV has no rows")
    if len(df) > 5000:
        raise HTTPException(413, "Too many rows (max 5000)")
    norm = {str(c).lower().replace(" ", "").replace("_", ""): c for c in df.columns}
    colmap = {k: norm.get(k.lower()) for k in FACTOR_KEYS}
    missing = [k for k, c in colmap.items() if c is None]
    if missing:
        raise HTTPException(422, "Missing columns: " + ", ".join(missing) + ". Download the template for the exact names.")
    name_col = next((norm[x] for x in ("city", "name", "area", "location") if x in norm), None)
    lvl_col = norm.get("monsoonlevel")

    good, errors = [], []
    for i, row in df.iterrows():
        try:
            vals = {k: float(row[colmap[k]]) for k in FACTOR_KEYS}
            bad = [k for k, v in vals.items() if not (0 <= v <= 16)]
            if bad:
                raise ValueError("out of range 0-16: " + ", ".join(bad[:3]))
        except Exception as e:
            errors.append({"row": int(i) + 2, "error": str(e) if isinstance(e, ValueError) else "non-numeric value"})
            continue
        lvl = str(row[lvl_col]).strip().title() if lvl_col else "Medium"
        lvl = lvl if lvl in ("Low", "Medium", "High") else "Medium"
        good.append((int(i) + 2, str(row[name_col]) if name_col else f"Row {int(i) + 2}", vals, lvl))

    out = []
    if good:
        frame = pd.DataFrame([{**v, "MonsoonLevel": l} for _, _, v, l in good])
        preds = np.clip(RISK_MODEL.predict(frame), 0, 1)
        for (rown, name, vals, lvl), p in zip(good, preds):
            lv = level_for(float(p))
            out.append({"row": rown, "name": name, "monsoon_level": lvl, "probability": float(p),
                        "high_risk": bool(p >= HIGH_RISK_THRESHOLD), **lv})
    counts = {k: 0 for k in ("Low", "Moderate", "High", "Severe")}
    for r in out:
        counts[r["level"]] += 1
    return {"count": len(out), "rows": out, "errors": errors, "summary": counts}


class ManyItem(BaseModel):
    id: str
    name: str
    province: str = ""
    lat: float = 0
    lon: float = 0
    factors: Dict[str, float]
    monsoon_level: str = "Medium"


class ManyIn(BaseModel):
    items: List[ManyItem]


@router.post("/api/predict-many")
def predict_many(body: ManyIn):
    """Rank any list of areas (used when the areas come from the Supabase database)."""
    if len(body.items) > 500:
        raise HTTPException(413, "Too many items (max 500)")
    out = []
    for it in body.items:
        vals = validate_factors(it.factors)
        p = run_model(vals, it.monsoon_level if it.monsoon_level in ("Low", "Medium", "High") else "Medium")
        out.append({"id": it.id, "name": it.name, "province": it.province, "lat": it.lat, "lon": it.lon,
                    "probability": p, "high_risk": p >= HIGH_RISK_THRESHOLD, **level_for(p)})
    out.sort(key=lambda r: r["probability"], reverse=True)
    return out


@router.get("/api/rank")
def rank():
    out = []
    for c in accounts.all_cities(include_private=False):
        p = run_model(c["f"], c["level"])
        lv = level_for(p)
        out.append(
            {
                "id": c["id"], "name": c["name"], "province": c["province"],
                "lat": c["lat"], "lon": c["lon"],
                "probability": p, "high_risk": p >= HIGH_RISK_THRESHOLD, **lv,
            }
        )
    out.sort(key=lambda r: r["probability"], reverse=True)
    return out

