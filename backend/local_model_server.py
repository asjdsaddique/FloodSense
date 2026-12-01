"""Run the flood PHOTO model on your own laptop (used for demos).

The website (Vercel) first looks for this server at http://localhost:8001. If it is running, photo checks go to your laptop
(fast, no memory limits). If it is not running, the website falls back to the cloud server and shows a clear warning when
the cloud cannot analyse photos on the free plan.

    cd backend
    pip install -r requirements.txt -r requirements-image.txt       # once
    python local_model_server.py                                    # uses models/flood_model.pkl
    python local_model_server.py --model "C:/path/to/flood_model.pkl" --port 8001

Nothing else (database, login, weather) runs here. Those stay on Railway / Supabase.
"""
from __future__ import annotations

import argparse
import os
import threading

ap = argparse.ArgumentParser(description="FloodSense local photo-model server")
ap.add_argument("--model", help="path to flood_model.pkl (default: models/flood_model.pkl)")
ap.add_argument("--port", type=int, default=int(os.environ.get("LOCAL_MODEL_PORT", "8001")))
ap.add_argument("--host", default="127.0.0.1", help="127.0.0.1 = only this laptop (safe). 0.0.0.0 = other devices on your Wi-Fi too")
args, _ = ap.parse_known_args()

os.environ["IMAGE_ENABLED"] = "1"                       # always on here, whatever backend/.env says
os.environ.setdefault("IMAGE_TTA", "0")                 # 1 view per photo = fastest. Set IMAGE_TTA=1 for the slower, slightly steadier mode

from fastapi import FastAPI, File, HTTPException, UploadFile            # noqa: E402
from fastapi.middleware.cors import CORSMiddleware                      # noqa: E402
from starlette.concurrency import run_in_threadpool                     # noqa: E402

from app.services import image_model as im                              # noqa: E402

if args.model:
    from pathlib import Path
    im.CLIP_PKL = Path(args.model).expanduser().resolve()               # type: ignore[misc]
    if not im.CLIP_PKL.exists():
        raise SystemExit(f"Model file not found: {im.CLIP_PKL}")

app = FastAPI(title="FloodSense local photo model", docs_url=None, redoc_url=None)
ORIGINS = [o.strip() for o in os.environ.get("LOCAL_MODEL_ORIGINS", "*").split(",") if o.strip()]
_cors = dict(allow_origins=ORIGINS, allow_methods=["GET", "POST", "OPTIONS"], allow_headers=["*"], max_age=600)
try:
    app.add_middleware(CORSMiddleware, allow_private_network=True, **_cors)      # newer Starlette answers Chrome's localhost permission check
except TypeError:
    app.add_middleware(CORSMiddleware, **_cors)                                   # older Starlette: the middleware below adds the header


@app.middleware("http")
async def private_network(request, call_next):
    """Chrome asks permission for a public website (https://...vercel.app) to talk to localhost. This header says yes."""
    resp = await call_next(request)
    resp.headers["Access-Control-Allow-Private-Network"] = "true"
    return resp


STATE = {"loading": False, "error": None}


def _load() -> None:
    STATE["loading"] = True
    try:
        im.ensure_image_model()
        print("\n  Model loaded. Ready for photos.\n")
    except HTTPException as e:
        STATE["error"] = str(e.detail)
        print("\n  Could not load the model:", e.detail, "\n")
    except Exception as e:                                               # noqa: BLE001
        STATE["error"] = f"{type(e).__name__}: {e}"
        print("\n  Could not load the model:", STATE["error"], "\n")
    STATE["loading"] = False


threading.Thread(target=_load, daemon=True).start()                     # load now, so the first photo is quick


@app.get("/health")
def health():
    return {"ok": True, "service": "floodsense-local-model", "model_loaded": im.IMG["kind"] is not None,
            "kind": im.IMG["kind"], "loading": STATE["loading"], "error": STATE["error"]}


@app.post("/predict-image")
async def predict_image(file: UploadFile = File(...)):
    raw = await file.read()
    return await run_in_threadpool(im.predict_upload, raw, file.filename)


if __name__ == "__main__":
    import uvicorn
    print("\n  FloodSense local photo model")
    print(f"  Model file : {im.CLIP_PKL}")
    print(f"  Listening  : http://localhost:{args.port}   (health: http://localhost:{args.port}/health)")
    print("  Now open your website and use Image check. Press Ctrl+C to stop.\n")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
