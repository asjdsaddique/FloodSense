"""Training records, metrics and plots of both models."""
from __future__ import annotations

import json
from typing import Any, Dict, List

import numpy as np
import pandas as pd
from fastapi import APIRouter

from app.core.config import ASSETS, DATA
from app.services.risk_model import MODEL_SUMMARY

router = APIRouter()


# --------------------------------------------------------------------------- records
def read_csv_rows(name: str, **kw) -> List[dict]:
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


RECORDS_MEMO: Dict[str, Any] = {}


@router.get("/api/records")
def records():
    if "v" not in RECORDS_MEMO:
        RECORDS_MEMO["v"] = build_records()      # files only change when you retrain: computed once per start
    return RECORDS_MEMO["v"]


def build_records():
    img_sum = json.loads((DATA / "image_model_summary.json").read_text())
    is_clip = img_sum.get("kind") == "clip_residual_probe"
    comp = read_csv_rows("model_comparison.csv")
    imp = read_csv_rows("feature_importance.csv")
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
        "threshold_sweep": read_csv_rows("threshold_sweep.csv"),
        "optuna": optuna,
        "image_summary": img_sum,
        "image_history": [] if is_clip or not (DATA / "image_training_history.csv").exists() else read_csv_rows("image_training_history.csv"),
        "image_cluster_results": read_csv_rows("image_cluster_results.csv") if (DATA / "image_cluster_results.csv").exists() else [],
        "image_source_results": read_csv_rows("image_source_results.csv") if (DATA / "image_source_results.csv").exists() else [],
        "image_confusion": {"labels": ["Non_Flood", "Flood"], "matrix": cm.values.tolist()},
        "image_report": (DATA / "image_classification_report.txt").read_text(),
        "plots": plots,
    }

