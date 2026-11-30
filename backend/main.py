"""FloodSense API  -  FastAPI backend for the Flood Risk GUI.

Serves:
  * tabular risk model  (risk_model.pkl, scikit-learn Pipeline: scaler + one-hot + Ridge)
  * image flood model   (your CNN: models/flood_image_model.pkl, any common save format, needs torch)
  * past training records (CSV / JSON / plots from the Flood Prediction export)
  * a small local prediction history (data/history.json)
"""
from __future__ import annotations

import envload  # noqa: F401  (loads backend/.env before anything reads settings)

import io
import os
import json
import pickle
import threading
import urllib.error
import urllib.request
import warnings
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd
from fastapi import Depends, FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from cities import CITIES, FACTORS, TIPS

warnings.filterwarnings("ignore")

BASE = Path(__file__).parent
MODELS = BASE / "models"
DATA = BASE / "data"
ASSETS = BASE / "assets"
HISTORY_FILE = DATA / "history.json"
FACTOR_KEYS = [f[0] for f in FACTORS]
HIGH_RISK_THRESHOLD = 0.55

app = FastAPI(title="FloodSense API", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in os.environ.get("CORS_ORIGINS", "*").split(",")],
    allow_methods=["*"],
    allow_headers=["*"],
)
from starlette.middleware.gzip import GZipMiddleware
app.add_middleware(GZipMiddleware, minimum_size=800)

# How long a browser / the phone may reuse each public GET without asking again. Personal answers are "private".
_CACHE_RULES = [("/api/meta", "public, max-age=600"), ("/api/records", "public, max-age=600"), ("/api/rank", "public, max-age=60"), ("/api/cities", "private, max-age=30"),
                ("/api/shelters", "private, max-age=15"), ("/api/forecast7", "public, max-age=300"), ("/api/live-feed", "public, max-age=300"), ("/api/robustness", "public, max-age=600"), ("/api/live", "public, max-age=120"), ("/api/iot/devices", "public, max-age=10")]


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    resp.headers.setdefault("Permissions-Policy", "camera=(self), geolocation=(self), microphone=()")
    return resp


@app.middleware("http")
async def cache_headers(request: Request, call_next):
    resp = await call_next(request)
    if request.method == "GET" and resp.status_code == 200 and "cache-control" not in resp.headers:
        for prefix, rule in _CACHE_RULES:
            if request.url.path.startswith(prefix):
                resp.headers["Cache-Control"] = rule
                break
    return resp


app.mount("/assets", StaticFiles(directory=ASSETS), name="assets")

# --------------------------------------------------------------------------- risk model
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


class PredictIn(BaseModel):
    factors: Dict[str, float]
    monsoon_level: str = Field("Medium", pattern="^(Low|Medium|High)$")
    city_id: Optional[str] = None
    city_name: Optional[str] = None
    save: bool = True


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


# --------------------------------------------------------------------------- history (saved per signed-in user)
_lock = threading.Lock()


def _actor(request: Request):
    return ops.get_actor(request)          # ops is imported at the bottom of this file; resolved at request time


def read_history() -> List[dict]:
    if not HISTORY_FILE.exists():
        return []
    try:
        return json.loads(HISTORY_FILE.read_text())
    except Exception:
        return []


def write_history(items: List[dict]) -> None:
    HISTORY_FILE.write_text(json.dumps(items[-500:], indent=1))


# --------------------------------------------------------------------------- endpoints
@app.get("/api/health")
def health():
    import importlib.util
    torch_ok = importlib.util.find_spec("torch") is not None and (not CLIP_PKL.exists() or importlib.util.find_spec("open_clip") is not None)   # no import: instant
    return {
        "status": "ok",
        "risk_model": MODEL_SUMMARY.get("best_model"),
        "risk_model_r2": MODEL_SUMMARY.get("test_r2"),
        "cities": len(accounts.all_cities(include_private=False)),
        "image_model_ready": torch_ok,
        "image_model_file": "flood_model.pkl (CLIP)" if CLIP_PKL.exists() else f"{(__import__('image_loader').find_image_model_file(MODELS) or Path('flood_image_model.pkl')).name} (CNN)",
        "time": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/meta")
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


@app.post("/api/predict")
def predict(body: PredictIn, actor=Depends(_actor)):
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
        with _lock:
            items = read_history()
            items.append(entry)
            write_history(items)
        result["history_id"] = entry["id"]
    return result


@app.get("/api/template.csv")
def template_csv():
    c = CITIES[0]
    cols = ["city"] + FACTOR_KEYS + ["monsoon_level"]
    rows = [[c["name"]] + [c["f"][k] for k in FACTOR_KEYS] + [c["level"]],
            ["Example 2"] + [5] * len(FACTOR_KEYS) + ["Medium"]]
    buf = io.StringIO()
    pd.DataFrame(rows, columns=cols).to_csv(buf, index=False)
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": "attachment; filename=floodsense_template.csv"})


@app.post("/api/predict-batch")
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


@app.post("/api/predict-many")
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


@app.get("/api/rank")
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


@app.get("/api/history")
def history(actor=Depends(_actor)):
    if not actor:
        return []
    return [h for h in reversed(read_history()) if h.get("user_id") == actor["id"]]


@app.delete("/api/history")
def clear_history(actor=Depends(_actor)):
    if not actor:
        raise HTTPException(401, "Please sign in.")
    with _lock:
        write_history([h for h in read_history() if h.get("user_id") != actor["id"]])
    return {"cleared": True}


@app.delete("/api/history/{item_id}")
def delete_history_item(item_id: str, actor=Depends(_actor)):
    if not actor:
        raise HTTPException(401, "Please sign in.")
    with _lock:
        items = [i for i in read_history() if not (i["id"] == item_id and i.get("user_id") == actor["id"])]
        write_history(items)
    return {"deleted": item_id}


# ---- live weather (Open-Meteo; needs internet, fails gracefully)
_json_cache: Dict[str, tuple] = {}


def _get_json(url: str, timeout: float = 6.0, ttl: float = 600.0):
    """Open-Meteo answers are reused for `ttl` seconds, so repeated page loads do not wait on the internet.
    If Open-Meteo is slow or down, the last good answer (up to 6 hours old) is used instead of an error."""
    import time as _t
    hit = _json_cache.get(url)
    if hit and _t.time() - hit[0] < ttl:
        return hit[1]
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "FloodSense/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode())
    except Exception:
        if hit and _t.time() - hit[0] < 6 * 3600:
            return hit[1]
        raise
    _json_cache[url] = (_t.time(), data)
    return data


def _live_for(lat: float, lon: float, name: str):
    out = {"city": name, "available": False}
    from concurrent.futures import ThreadPoolExecutor
    _u_r = ("https://flood-api.open-meteo.com/v1/flood"
            f"?latitude={lat}&longitude={lon}&daily=river_discharge&past_days=3&forecast_days=7")
    _pool = ThreadPoolExecutor(max_workers=1)
    _rf = _pool.submit(_get_json, _u_r)                      # river call runs at the same time as the weather call
    try:
        w = _get_json(
            "https://api.open-meteo.com/v1/forecast"
            f"?latitude={lat}&longitude={lon}"
            "&daily=precipitation_sum,precipitation_probability_max,temperature_2m_max"
            "&past_days=3&forecast_days=7&timezone=auto"
        )
        d = w["daily"]
        out["weather"] = [
            {"date": d["time"][i], "rain_mm": d["precipitation_sum"][i],
             "rain_prob": d["precipitation_probability_max"][i], "temp_max": d["temperature_2m_max"][i]}
            for i in range(len(d["time"]))
        ]
        out["available"] = True
    except Exception as e:  # network, DNS, API shape...
        out["weather_error"] = type(e).__name__
    try:
        r = _rf.result(timeout=8)
        d = r["daily"]
        out["river"] = [{"date": d["time"][i], "discharge": d["river_discharge"][i]} for i in range(len(d["time"]))]
        out["available"] = True
    except Exception as e:
        out["river_error"] = type(e).__name__
    _pool.shutdown(wait=False)
    return out



# ---- free "auto sensors": rain and river flow for every city from Open-Meteo (no key, no hardware)
def _feed_status(rain_today: float, ratio: Optional[float]) -> str:
    if rain_today >= 50 or (ratio is not None and ratio >= 1.8):
        return "danger"
    if rain_today >= 20 or (ratio is not None and ratio >= 1.3):
        return "warning"
    return "normal"


@app.get("/api/robustness")
def robustness():
    """Stress test (tools/robustness_eval.py): precision/recall when inputs and labels are noisy, as in real data."""
    p = DATA / "robustness.json"
    if not p.exists():
        raise HTTPException(404, "Run tools/robustness_eval.py first")
    return json.loads(p.read_text())


@app.get("/api/live-feed")
def live_feed():
    """One batched Open-Meteo call per kind for all preset cities. Returns today's rain, 3-day rain and river-flow change.
    Free and keyless. If the internet is down the answer says available=false and the app keeps its last copy."""
    cs = list(CITIES)
    la = ",".join(str(c["lat"]) for c in cs)
    lo = ",".join(str(c["lon"]) for c in cs)
    out = {"available": False, "items": [], "source": "Open-Meteo (free, no key)"}
    try:
        w = _get_json(f"https://api.open-meteo.com/v1/forecast?latitude={la}&longitude={lo}&current=precipitation,temperature_2m"
                      "&daily=precipitation_sum&past_days=2&forecast_days=3&timezone=auto", ttl=600)
        w = w if isinstance(w, list) else [w]
    except Exception:
        return out
    try:
        r = _get_json(f"https://flood-api.open-meteo.com/v1/flood?latitude={la}&longitude={lo}&daily=river_discharge&past_days=3&forecast_days=3", ttl=1800)
        r = r if isinstance(r, list) else [r]
    except Exception:
        r = [None] * len(cs)
    for i, c in enumerate(cs):
        try:
            d = w[i]["daily"]["precipitation_sum"]          # index 2 is today (2 past days first)
            today = float(d[2] or 0)
            rain3 = round(sum(float(x or 0) for x in d[2:5]), 1)
            cur = w[i].get("current", {})
            ratio = None; flow = None
            if r[i]:
                q = [x for x in r[i]["daily"]["river_discharge"]]
                flow = q[3]
                base = [x for x in q[:3] if x]
                if flow and base:
                    ratio = round(flow / (sum(base) / len(base)), 2)
            out["items"].append({"city_id": c["id"], "name": c["name"], "lat": c["lat"], "lon": c["lon"], "rain_now": cur.get("precipitation"), "temp": cur.get("temperature_2m"),
                                 "rain_today": round(today, 1), "rain_3d": rain3, "river_flow": flow, "river_ratio": ratio, "status": _feed_status(today, ratio)})
        except Exception:
            continue
    out["available"] = bool(out["items"])
    return out


@app.get("/api/live/{city_id}")
def live(city_id: str):
    city = accounts.find_city(city_id)
    if not city:
        raise HTTPException(404, "Unknown city")
    return _live_logged(city["lat"], city["lon"], city["name"])


@app.get("/api/live-coords")
def live_coords(lat: float, lon: float, name: str = "Location"):
    """Same as /api/live but by coordinates (works for areas added in the database)."""
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise HTTPException(422, "Bad coordinates")
    return _live_logged(round(lat, 4), round(lon, 4), name[:60])


class OutItem(BaseModel):
    id: str
    name: str
    lat: float
    lon: float


class OutIn(BaseModel):
    items: List[OutItem]


_outlook_cache: Dict[tuple, tuple] = {}


@app.post("/api/outlook")
def outlook(body: OutIn):
    """7-day rain outlook for many areas in ONE Open-Meteo request (cached for 30 minutes)."""
    items = body.items[:60]
    if not items:
        return {"available": False, "rows": [], "error": "no areas"}
    key = tuple((round(i.lat, 3), round(i.lon, 3)) for i in items)
    hit = _outlook_cache.get(key)
    now = datetime.now(timezone.utc).timestamp()
    if hit and now - hit[0] < 1800:
        data = hit[1]
    else:
        try:
            data = _get_json(
                "https://api.open-meteo.com/v1/forecast"
                f"?latitude={','.join(str(k[0]) for k in key)}&longitude={','.join(str(k[1]) for k in key)}"
                "&daily=precipitation_sum,precipitation_probability_max,temperature_2m_max&forecast_days=7&timezone=auto",
                timeout=12,
            )
            if isinstance(data, dict):
                data = [data]
            _outlook_cache[key] = (now, data)
        except Exception as e:
            return {"available": False, "rows": [], "error": type(e).__name__}
    rows = []
    for it, w in zip(items, data):
        d = w["daily"]
        days = [{"date": d["time"][i], "rain_mm": d["precipitation_sum"][i] or 0,
                 "rain_prob": d["precipitation_probability_max"][i], "temp_max": d["temperature_2m_max"][i]}
                for i in range(len(d["time"]))]
        rows.append({"id": it.id, "name": it.name, "days": days, "total_mm": round(sum(x["rain_mm"] for x in days), 1)})
    return {"available": True, "rows": rows}


# --------------------------------------------------------------------------- records
def _csv(name: str, **kw) -> List[dict]:
    df = pd.read_csv(DATA / name, **kw)
    df = df.replace({np.nan: None})
    return df.to_dict(orient="records")


PLOT_CAPTIONS = {
    "fig_01": "Target distribution: FloodProbability",
    "fig_02": "Distribution of the 20 factor scores",
    "fig_03": "Correlation heatmap",
    "fig_04": "Correlation of each factor with FloodProbability",
    "fig_05": "Selected factors vs FloodProbability",
    "fig_06": "Pair plot of key factors",
    "fig_07": "FloodProbability by MonsoonLevel",
    "fig_08": "PCA cumulative explained variance",
    "fig_09": "Optuna progress (XGBoost and Random Forest)",
    "fig_10": "Optuna hyper-parameter importance",
    "fig_11": "Model comparison (R2 and MAE)",
    "fig_12": "Actual vs predicted, residuals",
    "fig_13": "Permutation importance",
    "fig_14": "Confusion matrix at the 0.55 threshold",
    "img_fig_01": "Sample flood / non-flood images",
    "img_fig_02": "CNN training curves",
    "img_fig_03": "CNN confusion matrix (test set)",
    "img_fig_04": "CNN predictions on test images",
    "clusters": "Visual style clusters (CLIP features)",
}


_records_memo: Dict[str, Any] = {}


@app.get("/api/records")
def records():
    if "v" not in _records_memo:
        _records_memo["v"] = _records_build()      # files only change when you retrain: computed once per start
    return _records_memo["v"]


def _records_build():
    img_sum = json.loads((DATA / "image_model_summary.json").read_text())
    is_clip = img_sum.get("kind") == "clip_residual_probe"
    comp = _csv("model_comparison.csv")
    imp = _csv("feature_importance.csv")
    imp = [{"feature": r["Unnamed: 0"] if "Unnamed: 0" in r else list(r.values())[0],
            "importance": r["permutation_importance"]} for r in imp]
    trials = pd.read_csv(DATA / "optuna_trials.csv")
    optuna = {}
    for model, g in trials.groupby("Model"):
        g = g.sort_values("trial")
        best = g["cv_r2"].cummax()
        optuna[model] = [
            {"trial": int(t), "cv_r2": float(s), "best_so_far": float(b)}
            for t, s, b in zip(g["trial"], g["cv_r2"], best)
        ]
    plots = [
        {"id": p.stem, "url": f"/assets/{p.parent.name}/{p.name}", "caption": PLOT_CAPTIONS.get(p.stem, p.stem),
         "group": "image" if p.parent.name == "plots_images" else "tabular"}
        for p in sorted(list((ASSETS / "plots").glob("*.png")) + list((ASSETS / "plots_images").glob("*.png")))
        if not (is_clip and p.stem.startswith("img_fig_"))
    ]
    cm = pd.read_csv(DATA / "image_confusion_matrix.csv", index_col=0)
    return {
        "model_summary": MODEL_SUMMARY,
        "comparison": comp,
        "importance": imp,
        "threshold_sweep": _csv("threshold_sweep.csv"),
        "optuna": optuna,
        "image_summary": img_sum,
        "image_history": [] if is_clip or not (DATA / "image_training_history.csv").exists() else _csv("image_training_history.csv"),
        "image_cluster_results": _csv("image_cluster_results.csv") if (DATA / "image_cluster_results.csv").exists() else [],
        "image_source_results": _csv("image_source_results.csv") if (DATA / "image_source_results.csv").exists() else [],
        "image_confusion": {"labels": ["Non_Flood", "Flood"], "matrix": cm.values.tolist()},
        "image_report": (DATA / "image_classification_report.txt").read_text(),
        "plots": plots,
    }


# --------------------------------------------------------------------------- image model
# Two supported model files in models/:
#   flood_model.pkl        CLIP + residual probe (notebook v4, preferred, best on real-world photos)
#   flood_image_model.pkl  YOUR CNN (any common PyTorch save format, loaded by image_loader.py; used when the CLIP file is missing)
CLIP_PKL = MODELS / "flood_model.pkl"
_img = {"kind": None, "model": None, "tf": None, "classes": None, "clip": None}
_img_lock = threading.Lock()


def _load_clip():
    from flood_predictor import FloodPredictor  # file written by the notebook, kept next to main.py
    _img["clip"] = FloodPredictor(str(CLIP_PKL))
    _img["kind"] = "clip"


def _load_cnn():
    """YOUR CNN (models/flood_image_model.pkl, or .pt/.pth). image_loader.py accepts a full pickled model, a state_dict,
    a dict bundle with any key names, or TorchScript, and fills in anything the file does not say."""
    import image_loader
    path = image_loader.find_image_model_file(MODELS)
    if path is None:
        raise HTTPException(503, "No image model found. Copy your CNN file to backend/models/flood_image_model.pkl and restart the backend.")
    m = image_loader.load_image_model(path)
    _img.update(model=m, kind="cnn", classes=m.classes, tf=None)


def _maybe_download_model():
    """Hosted deployments: set FLOOD_MODEL_URL to a direct link of flood_model.pkl (it is too big for Git)."""
    url = os.environ.get("FLOOD_MODEL_URL")
    if url and not CLIP_PKL.exists():
        import urllib.request
        tmp = CLIP_PKL.with_suffix(".part")
        urllib.request.urlretrieve(url, tmp)
        tmp.rename(CLIP_PKL)


def _ensure_image_model():
    with _img_lock:
        if _img["kind"] is not None:
            return
        try:
            _maybe_download_model()
            if CLIP_PKL.exists():
                _load_clip()
            else:
                _load_cnn()
        except HTTPException:
            raise
        except ModuleNotFoundError as e:
            need = "open_clip_torch torch torchvision" if CLIP_PKL.exists() else "torch torchvision"
            raise HTTPException(503, f"Missing Python package '{e.name}'. Run: pip install {need}")
        except Exception as e:
            _img["error"] = f"{type(e).__name__}: {e}"
            raise HTTPException(500, f"Could not load image model: {type(e).__name__}: {e}")


def classify_pil(img):
    """Shared by /api/predict-image, report verification and tile classification. Returns None if the model cannot load."""
    try:
        _ensure_image_model()
    except HTTPException:
        return None
    if _img["kind"] == "clip":
        r = _img["clip"].predict(img)
        p = float(r["p_flood"])
        verdict = {"flood": "flood", "non_flood": "non_flood", "uncertain": "uncertain"}[r["label"]]
        return {"model": "clip", "verdict": verdict, "probabilities": {"Non_Flood": 1 - p, "Flood": p}, "raw": r}
    r = _img["model"].predict(img)
    p = float(r["p_flood"])
    return {"model": "cnn", "verdict": _cnn_verdict(p), "probabilities": r["probabilities"]}


def _cnn_verdict(p: float) -> str:
    conf = max(p, 1 - p)
    return "uncertain" if conf < 0.8 else ("flood" if p >= 0.5 else "non_flood")


@app.post("/api/predict-image")
async def predict_image(file: UploadFile = File(...)):
    _ensure_image_model()
    from PIL import Image

    raw = await file.read()
    if len(raw) > 15 * 1024 * 1024:
        raise HTTPException(413, "Image too large (max 15 MB)")
    try:
        img = Image.open(io.BytesIO(raw)).convert("RGB")
    except Exception:
        raise HTTPException(400, "That file is not a readable image")

    if _img["kind"] == "clip":
        r = _img["clip"].predict(img)
        p = float(r["p_flood"])
        verdict = {"flood": "flood", "non_flood": "non_flood", "uncertain": "uncertain"}[r["label"]]
        return {
            "model": "clip",
            "verdict": verdict,
            "label": {"flood": "Flood", "non_flood": "Non_Flood", "uncertain": "Uncertain"}[verdict],
            "is_flood": p >= 0.5,
            "confidence": max(p, 1 - p),
            "probabilities": {"Non_Flood": 1 - p, "Flood": p},
            "p_zero_shot": float(r["p_zero_shot"]),
            "models_disagree": bool(r["models_disagree"]),
            "filename": file.filename,
        }

    r = _img["model"].predict(img)
    p = float(r["p_flood"])
    verdict = _cnn_verdict(p)
    return {
        "model": "cnn",
        "verdict": verdict,
        "label": {"flood": "Flood", "non_flood": "Non_Flood", "uncertain": "Uncertain"}[verdict],
        "is_flood": p >= 0.5,
        "confidence": max(p, 1 - p),
        "probabilities": {"Non_Flood": 1 - p, "Flood": p},
        "filename": file.filename,
    }


@app.get("/api/image-model")
def image_model_info():
    """Which CNN file is loaded and how it was understood (class order, input size, warnings). Handy when you swap the .pkl."""
    import image_loader
    if CLIP_PKL.exists():
        return {"kind": "clip", "file": CLIP_PKL.name}
    f = image_loader.find_image_model_file(MODELS)
    try:
        _ensure_image_model()
    except HTTPException as e:
        return {"kind": None, "file": f.name if f else None, "ready": False, "error": e.detail}
    return {"kind": "cnn", "ready": True} | _img["model"].describe()


# --------------------------------------------------------------------------- 7-day predicted risk (F1)
@app.get("/api/forecast7/{city_id}")
def forecast7(city_id: str, demo: bool = False):
    """Rain-adjusted risk for the next 7 days. Each day the MonsoonIntensity score is raised by the forecast rain
    (+1 point per 20 mm, max +3) and the Ridge model is re-run. demo=true uses a labelled synthetic rain series (no internet needed)."""
    city = accounts.find_city(city_id)
    if not city:
        raise HTTPException(404, "Unknown city")
    base = run_model(city["f"], city.get("level", "Medium"))
    rain, source = None, "baseline only (live rain unavailable)"
    if demo:
        import math as _m
        today = datetime.now(timezone.utc).date()
        rain = [{"date": str(today + __import__("datetime").timedelta(days=i)), "rain_mm": round(max(0.0, 38 * _m.sin((i + 1) / 7 * _m.pi) ** 2 + (12 if i == 4 else 0)), 1)} for i in range(7)]
        source = "DEMO rain series (synthetic, not a forecast)"
    else:
        lv = _live_logged(city["lat"], city["lon"], city["name"])
        w = [x for x in (lv.get("weather") or [])]
        today = datetime.now(timezone.utc).date().isoformat()
        fut = [x for x in w if x["date"] >= today][:7]
        if fut and all(x["rain_mm"] is not None for x in fut):
            rain, source = [{"date": x["date"], "rain_mm": x["rain_mm"]} for x in fut], "Open-Meteo forecast"
    days = []
    for i in range(7):
        r = rain[i] if rain and i < len(rain) else None
        vals = dict(city["f"])
        if r:
            vals["MonsoonIntensity"] = min(16.0, vals["MonsoonIntensity"] + min(3.0, r["rain_mm"] / 20.0))
        p = run_model(vals, city.get("level", "Medium"))
        days.append({"date": r["date"] if r else None, "rain_mm": r["rain_mm"] if r else None, "probability": round(p, 4), "level": level_for(p)["level"], "color": level_for(p)["color"]})
    return {"city": city["name"], "baseline": round(base, 4), "source": source, "live": bool(rain) and not demo, "days": days}


# --------------------------------------------------------------------------- operations (agents, approval, twin, shelters, reports)
import ops  # noqa: E402
import ops_db  # noqa: E402
import accounts  # noqa: E402


_rank_memo: Dict[str, Any] = {"t": 0.0, "v": -1, "data": None}


def _rank_all() -> List[dict]:
    import time as _t
    if _rank_memo["data"] is not None and _t.time() - _rank_memo["t"] < 60 and _rank_memo["v"] == accounts.CITY_VERSION[0]:
        return _rank_memo["data"]
    data = _rank_all_uncached()
    _rank_memo.update(t=_t.time(), v=accounts.CITY_VERSION[0], data=data)
    return data


def _rank_all_uncached() -> List[dict]:
    out = []
    for c in accounts.all_cities(include_private=False):
        p = run_model(c["f"], c.get("level", "Medium"))
        lv = level_for(p)
        out.append({"id": c["id"], "name": c["name"], "province": c["province"], "lat": c["lat"], "lon": c["lon"], "probability": p, "level": lv["level"], "color": lv["color"]})
    out.sort(key=lambda r: -r["probability"])
    return out


def _live_logged(lat: float, lon: float, name: str):
    import time as _t
    t0 = _t.time()
    r = _live_for(lat, lon, name)
    try:
        ops_db.run("insert into live_calls(ok,seconds,what,created_at) values(?,?,?,?)",
                   (int(bool(r.get("available")) and "weather_error" not in r), round(_t.time() - t0, 3), name, ops_db.now()))
    except Exception:
        pass
    return r


def _image_summary() -> dict:
    p = DATA / "image_model_summary.json"
    return json.loads(p.read_text()) if p.exists() else {}


ops.hooks.update(rank_all=_rank_all, predict=lambda vals, ml: run_model(vals, ml), live=_live_logged, classify=classify_pil,
                 model_summary=MODEL_SUMMARY, image_summary=_image_summary)
app.include_router(ops.router)
app.include_router(accounts.router)
import ops_backup  # noqa: E402

print("ops backup:", ops_backup.restore_if_missing())   # free persistence: restore the operations DB before it is opened
ops_db.seed()
ops_db.ensure_demo_passwords()      # demo accounts (u-...) share one password, see /api/auth/demo-accounts
ops_db.ensure_admin_from_env()      # ADMIN_EMAIL + ADMIN_PASSWORD create the first real admin
import iot  # noqa: E402
app.include_router(iot.router)
iot.seed_demo()
ops_backup.start_background()


def _warm():
    """Pre-compute the slow answers right after start and refresh them in the background, so no visitor waits for them."""
    import time as _t
    first = True
    while True:
        try:
            _rank_all(); records(); meta()
            live_feed()                                   # fills the Open-Meteo cache for every preset city
        except Exception:
            pass
        if first:
            first = False
        _t.sleep(480)


threading.Thread(target=_warm, daemon=True).start()


@app.on_event("shutdown")
def _final_backup() -> None:                              # Render sends SIGTERM before it sleeps the service
    ops_backup.push(force=True)


@app.get("/api/ops/backup")
def backup_status():
    return ops_backup.status()


@app.get("/api/sources")
def data_sources():
    """Which real data services this API uses, and whether each one is switched on. Never returns a secret."""
    e = os.environ.get
    ok = lambda *names: all(bool(e(n)) for n in names)
    items = [
        {"name": "Open-Meteo weather + 7-day rain forecast", "kind": "data", "key": "none (free)", "on": True, "use": "live rain, temperature, rain outlook"},
        {"name": "Open-Meteo Flood API (GloFAS river discharge)", "kind": "data", "key": "none (free)", "on": True, "use": "river flow and rise"},
        {"name": "Open-Meteo Geocoding", "kind": "data", "key": "none (free)", "on": True, "use": "search any place"},
        {"name": "OpenStreetMap map tiles", "kind": "map", "key": "none (free)", "on": True, "use": "all maps"},
        {"name": "Supabase (database backup / storage)", "kind": "storage", "key": "SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY", "on": ok("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY"), "use": "backup of accounts and alerts"},
        {"name": "Resend e-mail", "kind": "alerts", "key": "RESEND_API_KEY", "on": ok("RESEND_API_KEY"), "use": "e-mail alerts"},
        {"name": "SMTP e-mail (Brevo / Gmail)", "kind": "alerts", "key": "SMTP_HOST + SMTP_USER + SMTP_PASS", "on": ok("SMTP_HOST", "SMTP_USER", "SMTP_PASS"), "use": "free e-mail alerts"},
        {"name": "Firebase push (FCM)", "kind": "alerts", "key": "FIREBASE_PROJECT_ID + FIREBASE_SERVICE_ACCOUNT_JSON", "on": ok("FIREBASE_PROJECT_ID", "FIREBASE_SERVICE_ACCOUNT_JSON"), "use": "phone push alerts"},
        {"name": "Anthropic Claude (optional AI text)", "kind": "ai", "key": "ANTHROPIC_API_KEY", "on": ok("ANTHROPIC_API_KEY"), "use": "warning drafts"},
    ]
    return {"items": items}
