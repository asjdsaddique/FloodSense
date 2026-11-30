"""The tabular flood-risk model (scikit-learn Ridge): load it, predict, explain, validate input."""
from __future__ import annotations

import json
import pickle
from typing import Dict, List

import pandas as pd
from fastapi import HTTPException

from app.core.config import DATA, MODELS
from app.domain.cities import FACTORS, TIPS

FACTOR_KEYS = [f[0] for f in FACTORS]

with open(MODELS / "risk_model.pkl", "rb") as fh:
    RISK_MODEL = pickle.load(fh)

_prep = RISK_MODEL.named_steps["prep"]
_ridge = RISK_MODEL.named_steps["model"]
_scaler = _prep.named_transformers_["num"].named_steps["scaler"]
NUM_COLS: List[str] = list(_prep.transformers_[0][2])
# per-raw-unit weight of each factor (Ridge coef on standardised input / scale)
RAW_COEF = dict(zip(NUM_COLS, (_ridge.coef_[: len(NUM_COLS)] / _scaler.scale_).tolist()))
RAW_MEAN = dict(zip(NUM_COLS, _scaler.mean_.tolist()))
MODEL_SUMMARY = json.loads((DATA / "model_summary.json").read_text())


def level_for(p: float) -> Dict[str, str]:
    if p < 0.45:
        return {"level": "Low", "color": "#10b981"}
    if p < 0.55:
        return {"level": "Moderate", "color": "#f59e0b"}
    if p < 0.65:
        return {"level": "High", "color": "#f97316"}
    return {"level": "Severe", "color": "#ef4444"}


def run_model(values: Dict[str, float], monsoon_level: str) -> float:
    row = {k: float(values[k]) for k in NUM_COLS}
    row["MonsoonLevel"] = monsoon_level
    p = float(RISK_MODEL.predict(pd.DataFrame([row]))[0])
    return float(min(1.0, max(0.0, p)))


def explain(values: Dict[str, float], p: float) -> Dict:
    drivers = []
    for k in NUM_COLS:
        delta = RAW_COEF[k] * (float(values[k]) - RAW_MEAN[k]) * 100.0  # percentage points
        drivers.append({"key": k, "value": float(values[k]), "impact_pp": round(delta, 3)})
    label = {f[0]: f[1] for f in FACTORS}
    for d in drivers:
        d["label"] = label[d["key"]]
    drivers.sort(key=lambda d: abs(d["impact_pp"]), reverse=True)
    pushing_up = [d for d in drivers if d["impact_pp"] > 0][:3]
    advice = [{"factor": d["label"], "tip": TIPS[d["key"]]} for d in pushing_up]
    return {"drivers": drivers, "advice": advice}


def validate_factors(factors: Dict[str, float]) -> Dict[str, float]:
    missing = [k for k in FACTOR_KEYS if k not in factors]
    if missing:
        raise HTTPException(422, f"Missing factors: {', '.join(missing)}")
    out = {}
    for k in FACTOR_KEYS:
        v = float(factors[k])
        if not (0 <= v <= 16):
            raise HTTPException(422, f"{k} must be between 0 and 16 (got {v})")
        out[k] = v
    return out

