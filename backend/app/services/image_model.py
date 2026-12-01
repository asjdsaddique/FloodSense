"""Flood-image model: loads the CLIP model (flood_model.pkl) or your own CNN (flood_image_model.pkl) once and classifies photos."""
from __future__ import annotations

import json
import os
import threading

from fastapi import HTTPException

from app.core.config import DATA, MODELS

# --------------------------------------------------------------------------- image model
# Two supported model files in models/:
#   flood_model.pkl        CLIP + residual probe (notebook v4, preferred, best on real-world photos)
#   flood_image_model.pkl  YOUR CNN (any common PyTorch save format, loaded by image_loader.py; used when the CLIP file is missing)
CLIP_PKL = MODELS / "flood_model.pkl"
IMG = {"kind": None, "model": None, "tf": None, "classes": None, "clip": None}
IMG_LOCK = threading.Lock()

# IMAGE_ENABLED=0 keeps the PyTorch model OFF on this machine (use it on small hosts such as the Railway trial/free plan).
# The Image page then tells visitors to use the model that runs on the owner's laptop (see backend/local_model_server.py).
ENABLED = os.environ.get("IMAGE_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")
UNAVAILABLE = ("Photo analysis is not running on this cloud server because the free plan has too little memory for the AI model. "
               "It runs on the project owner's laptop during demos. Please try again later, or ask the owner to start it.")


def status() -> dict:
    """Cheap check (loads nothing): can this server analyse a photo right now?"""
    import importlib.util
    if not ENABLED:
        return {"available": False, "reason": "disabled", "message": UNAVAILABLE}
    if IMG["kind"] is not None:
        return {"available": True, "reason": "loaded", "kind": IMG["kind"]}
    if importlib.util.find_spec("torch") is None:
        return {"available": False, "reason": "not_installed", "message": UNAVAILABLE}
    if not (CLIP_PKL.exists() or os.environ.get("FLOOD_MODEL_URL") or _cnn_file()):
        return {"available": False, "reason": "no_model_file", "message": UNAVAILABLE}
    return {"available": True, "reason": "ready_to_load"}


def _cnn_file():
    from app.services import image_loader
    return image_loader.find_image_model_file(MODELS)


def load_clip():
    from app.services.clip_predictor import FloodPredictor
    IMG["clip"] = FloodPredictor(str(CLIP_PKL))
    IMG["kind"] = "clip"


def load_cnn():
    """YOUR CNN (models/flood_image_model.pkl, or .pt/.pth). image_loader.py accepts a full pickled model, a state_dict,
    a dict bundle with any key names, or TorchScript, and fills in anything the file does not say."""
    from app.services import image_loader
    path = image_loader.find_image_model_file(MODELS)
    if path is None:
        raise HTTPException(503, "No image model found. Copy your CNN file to backend/models/flood_image_model.pkl and restart the backend.")
    m = image_loader.load_image_model(path)
    IMG.update(model=m, kind="cnn", classes=m.classes, tf=None)


def maybe_download_model():
    """Hosted deployments: set FLOOD_MODEL_URL to a direct link of flood_model.pkl (it is too big for Git)."""
    url = os.environ.get("FLOOD_MODEL_URL")
    if url and not CLIP_PKL.exists():
        import shutil
        import urllib.request
        print("downloading image model from FLOOD_MODEL_URL ...")
        CLIP_PKL.parent.mkdir(parents=True, exist_ok=True)
        tmp = CLIP_PKL.with_suffix(".part")
        req = urllib.request.Request(url, headers={"User-Agent": "FloodSense/1.0"})
        with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
            shutil.copyfileobj(r, f, 1 << 20)
        tmp.rename(CLIP_PKL)
        print("image model ready")


def ensure_image_model():
    if not ENABLED:
        raise HTTPException(503, UNAVAILABLE)
    with IMG_LOCK:
        if IMG["kind"] is not None:
            return
        try:
            maybe_download_model()
            if CLIP_PKL.exists():
                load_clip()
            else:
                load_cnn()
        except HTTPException:
            raise
        except ModuleNotFoundError as e:
            need = "open_clip_torch torch torchvision" if CLIP_PKL.exists() else "torch torchvision"
            print(f"image model: missing Python package '{e.name}' (pip install {need})")
            raise HTTPException(503, UNAVAILABLE + f" [server note: missing package '{e.name}']")
        except Exception as e:
            IMG["error"] = f"{type(e).__name__}: {e}"
            raise HTTPException(500, f"Could not load image model: {type(e).__name__}: {e}")


def classify_pil(img):
    """Shared by /api/predict-image, report verification and tile classification. Returns None if the model cannot load."""
    try:
        ensure_image_model()
    except HTTPException:
        return None
    if IMG["kind"] == "clip":
        r = IMG["clip"].predict(img)
        p = float(r["p_flood"])
        verdict = {"flood": "flood", "non_flood": "non_flood", "uncertain": "uncertain"}[r["label"]]
        return {"model": "clip", "verdict": verdict, "probabilities": {"Non_Flood": 1 - p, "Flood": p}, "raw": r}
    r = IMG["model"].predict(img)
    p = float(r["p_flood"])
    return {"model": "cnn", "verdict": cnn_verdict(p), "probabilities": r["probabilities"]}


def cnn_verdict(p: float) -> str:
    conf = max(p, 1 - p)
    return "uncertain" if conf < 0.8 else ("flood" if p >= 0.5 else "non_flood")


def image_summary() -> dict:
    p = DATA / "image_model_summary.json"
    return json.loads(p.read_text()) if p.exists() else {}


LABEL = {"flood": "Flood", "non_flood": "Non_Flood", "uncertain": "Uncertain"}


def predict_upload(raw: bytes, filename: str | None = None) -> dict:
    """One photo (raw bytes) -> verdict dict. Used by the API route and by backend/local_model_server.py."""
    import io
    from PIL import Image
    ensure_image_model()
    if len(raw) > 15 * 1024 * 1024:
        raise HTTPException(413, "Image too large (max 15 MB)")
    try:
        img = Image.open(io.BytesIO(raw)).convert("RGB")
    except Exception:
        raise HTTPException(400, "That file is not a readable image")
    if IMG["kind"] == "clip":
        r = IMG["clip"].predict(img)
        p = float(r["p_flood"])
        verdict = r["label"]
        return {"model": "clip", "verdict": verdict, "label": LABEL[verdict], "is_flood": p >= 0.5, "confidence": max(p, 1 - p),
                "probabilities": {"Non_Flood": 1 - p, "Flood": p}, "p_zero_shot": float(r["p_zero_shot"]),
                "models_disagree": bool(r["models_disagree"]), "filename": filename}
    r = IMG["model"].predict(img)
    p = float(r["p_flood"])
    verdict = cnn_verdict(p)
    return {"model": "cnn", "verdict": verdict, "label": LABEL[verdict], "is_flood": p >= 0.5, "confidence": max(p, 1 - p),
            "probabilities": {"Non_Flood": 1 - p, "Flood": p}, "filename": filename}
