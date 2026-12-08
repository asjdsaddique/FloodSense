"""FloodSense API: builds the FastAPI app, registers middleware and routers, and starts the background jobs.

Folder map (backend/app):
  core/        settings, paths, .env loader, sign-in + role checks, hooks
  middleware/  CORS, gzip, security headers, cache headers
  routers/     the HTTP endpoints, one file per feature
  services/    the real work: risk model, image model, live weather, digital twin, warning agent
  db/          SQLite operations database and its Supabase backup
  domain/      fixed data: the 20 factors and the 14 pilot cities
"""
from __future__ import annotations

import os
import threading
import time
import warnings

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.core.config import ASSETS
from app.core.hooks import hooks
from app.db import backup as ops_backup
from app.db import database as ops_db
from app.middleware import register_middleware
from app.routers import (accounts, admin, broadcast, forecast, history, image, iot, live, metrics, predict, records, reports,
                         session, shelter_requests, shelters, system, twin, warnings as warning_routes)
from app.services.image_model import classify_pil, image_summary
from app.services.live_weather import live_logged
from app.services.ranking import rank_all
from app.services.risk_model import MODEL_SUMMARY, run_model

warnings.filterwarnings("ignore")

app = FastAPI(title="FloodSense API", version="1.0.0")
register_middleware(app)
app.mount("/assets", StaticFiles(directory=ASSETS), name="assets")

# The operations routers call these through `hooks`, so they never import the model code directly.
hooks.update(rank_all=rank_all, predict=lambda vals, ml: run_model(vals, ml), live=live_logged, classify=classify_pil,
             model_summary=MODEL_SUMMARY, image_summary=image_summary)

# Same order as before: model endpoints first, then operations, accounts and sensors.
for r in (system, predict, history, live, records, image, forecast,
          session, warning_routes, twin, shelter_requests, shelters, reports, metrics, admin, accounts, iot, broadcast):
    app.include_router(r.router)

# ---- start-up
print("ops backup:", ops_backup.restore_if_missing())   # free persistence: restore the operations DB before it is opened
ops_db.seed()
ops_db.ensure_demo_passwords()      # demo accounts (u-...) share one password, see /api/auth/demo-accounts
ops_db.ensure_admin_from_env()      # ADMIN_EMAIL + ADMIN_PASSWORD create the first real admin
iot.seed_demo()
ops_backup.start_background()


def _warm() -> None:
    """Pre-compute the slow answers right after start and refresh them in the background, so no visitor waits for them."""
    while True:
        try:
            rank_all(); records.records(); predict.meta()
            live.live_feed()                              # fills the Open-Meteo cache for every preset city
        except Exception:
            pass
        time.sleep(480)


def _preload_image_model() -> None:
    """Download (if FLOOD_MODEL_URL is set) and load the photo model right after start, so the first visitor does not wait."""
    import importlib.util
    from app.services.image_model import CLIP_PKL, ENABLED, ensure_image_model
    if not ENABLED:
        return
    if importlib.util.find_spec("torch") is None or not (CLIP_PKL.exists() or os.environ.get("FLOOD_MODEL_URL")):
        return
    try:
        ensure_image_model()
    except Exception as e:                                # the page then shows a clear message instead
        print("image model preload skipped:", e)


from app.core import diag as _diag
_diag.log_startup()                                       # prints every missing / wrong setting with the fix, in the server log
threading.Thread(target=_warm, daemon=True).start()
threading.Thread(target=_preload_image_model, daemon=True).start()


@app.on_event("shutdown")
def _final_backup() -> None:                              # a host may stop the service at any time
    ops_backup.push(force=True)
