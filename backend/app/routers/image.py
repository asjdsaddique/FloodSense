"""Upload a photo and ask the image model: flood or not."""
from __future__ import annotations

import io

from fastapi import APIRouter, File, HTTPException, UploadFile

from app.core.config import MODELS
from app.services.image_model import CLIP_PKL, IMG, cnn_verdict, ensure_image_model

router = APIRouter()


@router.post("/api/predict-image")
async def predict_image(file: UploadFile = File(...)):
    ensure_image_model()
    from PIL import Image

    raw = await file.read()
    if len(raw) > 15 * 1024 * 1024:
        raise HTTPException(413, "Image too large (max 15 MB)")
    try:
        img = Image.open(io.BytesIO(raw)).convert("RGB")
    except Exception:
        raise HTTPException(400, "That file is not a readable image")

    if IMG["kind"] == "clip":
        r = IMG["clip"].predict(img)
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

    r = IMG["model"].predict(img)
    p = float(r["p_flood"])
    verdict = cnn_verdict(p)
    return {
        "model": "cnn",
        "verdict": verdict,
        "label": {"flood": "Flood", "non_flood": "Non_Flood", "uncertain": "Uncertain"}[verdict],
        "is_flood": p >= 0.5,
        "confidence": max(p, 1 - p),
        "probabilities": {"Non_Flood": 1 - p, "Flood": p},
        "filename": file.filename,
    }


@router.get("/api/image-model")
def image_model_info():
    """Which CNN file is loaded and how it was understood (class order, input size, warnings). Handy when you swap the .pkl."""
    from app.services import image_loader
    if CLIP_PKL.exists():
        return {"kind": "clip", "file": CLIP_PKL.name}
    f = image_loader.find_image_model_file(MODELS)
    try:
        ensure_image_model()
    except HTTPException as e:
        return {"kind": None, "file": f.name if f else None, "ready": False, "error": e.detail}
    return {"kind": "cnn", "ready": True} | IMG["model"].describe()
