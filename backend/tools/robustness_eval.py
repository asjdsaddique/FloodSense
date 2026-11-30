"""Honest stress test of the risk model. The Kaggle target is an exact formula, so a perfect score there says little about real floods.
This script re-scores the model when the INPUTS are noisy (as real survey data is) and the TRUE label has its own noise.
Usage: python tools/robustness_eval.py   -> prints a table and writes data/robustness.json"""
import json, pickle, sys
from pathlib import Path
import numpy as np, pandas as pd

ROOT = Path(__file__).resolve().parents[1]
S = json.loads((ROOT / "data" / "model_summary.json").read_text())
cols = S["input_columns"]; thr = float(S["high_risk_threshold"]) if S.get("high_risk_threshold") else 0.55
model = pickle.load(open(ROOT / "models" / "risk_model.pkl", "rb"))
model = model["model"] if isinstance(model, dict) and "model" in model else model
rng = np.random.default_rng(7)
num = [c for c in cols if c != "MonsoonLevel"]
X = pd.DataFrame(rng.integers(0, 11, size=(4000, len(num))), columns=num)
level = rng.choice(["Low", "Medium", "High"], 4000)
truth = X.sum(axis=1) / 200.0
rows = []
for in_noise, label_noise in [(0, 0), (1, 0), (2, 0), (1, 0.03), (2, 0.05)]:
    Xn = (X + rng.normal(0, in_noise, X.shape)).clip(0, 10) if in_noise else X
    y = (truth + rng.normal(0, label_noise, len(truth)) >= thr).astype(int)
    p = (np.asarray(model.predict(Xn.assign(MonsoonLevel=level))) >= thr).astype(int)
    tp = int(((p == 1) & (y == 1)).sum()); fp = int(((p == 1) & (y == 0)).sum()); fn = int(((p == 0) & (y == 1)).sum())
    pr = tp / max(tp + fp, 1); rc = tp / max(tp + fn, 1); f1 = 2 * pr * rc / max(pr + rc, 1e-9)
    rows.append({"input_noise_sd": in_noise, "label_noise_sd": label_noise, "precision": round(pr, 3), "recall": round(rc, 3), "f1": round(f1, 3)})
    print(rows[-1])
(ROOT / "data" / "robustness.json").write_text(json.dumps({"threshold": thr, "n": 4000, "rows": rows}, indent=1))
