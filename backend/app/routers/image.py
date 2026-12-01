"""Upload a photo and ask the image model: flood or not."""
from __future__ import annotations

from fastapi import APIRouter, File, HTTPException, UploadFile
from starlette.concurrency import run_in_threadpool

from app.core.config import MODELS
from app.services.image_model import CLIP_PKL, IMG, ensure_image_model, predict_upload, status

router = APIRouter()


@router.post("/api/predict-image")
async def predict_image(file: UploadFile = File(...)):
    raw = await file.read()
    return await run_in_threadpool(predict_upload, raw, file.filename)     # keeps the server responsive while the model works


@router.get("/api/image-status")
def image_status():
    """Tells the Image page, before any upload, whether this server can analyse photos."""
    return status()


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
