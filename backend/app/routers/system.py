"""Health check, backup status and the list of real data services in use."""
from __future__ import annotations

import os
import socket
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends

from app.core import diag
from app.core.auth import STAFF, get_actor, need
from app.core.config import MODELS
from app.services.image_model import CLIP_PKL
from app.services.risk_model import MODEL_SUMMARY
from app.db import backup as ops_backup
from app.db import database as ops_db
from app.routers import accounts
from app.services import image_loader
from app.services.image_model import IMG

router = APIRouter()

REPLICA_ID = os.getenv("RAILWAY_REPLICA_ID") or socket.gethostname()   # which server copy answered (hostname off Railway)


@router.get("/api/ping")
async def ping():
    """Does no work. async, so it never waits for a thread-pool slot behind slow requests."""
    return {"ok": True, "replica": REPLICA_ID}


@router.get("/api/config-check")
def config_check(actor=Depends(get_actor)):
    """Staff: every missing or wrong setting, with the exact fix. Values of secrets are never shown."""
    need(actor, *STAFF)
    return diag.problems()


@router.get("/api/health")
def health():
    import importlib.util
    torch_ok = importlib.util.find_spec("torch") is not None and (not CLIP_PKL.exists() or importlib.util.find_spec("open_clip") is not None)   # no import: instant
    return {
        "status": "ok",
        "replica": REPLICA_ID,
        "config_errors": sum(1 for p in diag.problems() if p["level"] == "error"),
        "config_warnings": sum(1 for p in diag.problems() if p["level"] == "warn"),
        "risk_model": MODEL_SUMMARY.get("best_model"),
        "risk_model_r2": MODEL_SUMMARY.get("test_r2"),
        "cities": len(accounts.all_cities(include_private=False)),
        "image_model_ready": torch_ok,
        "image_model_loaded": IMG["kind"] is not None,
        "image_model_file": "flood_model.pkl (CLIP)" if CLIP_PKL.exists() else f"{(image_loader.find_image_model_file(MODELS) or Path('flood_image_model.pkl')).name} (CNN)",
        "database": ops_db.DIALECT,
        "time": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/api/ops/backup")
def backup_status():
    return ops_backup.status()


@router.get("/api/sources")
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
        {"name": "Resend e-mail", "kind": "alerts", "key": "RESEND_API_KEY + RESEND_FROM", "on": ok("RESEND_API_KEY", "RESEND_FROM"), "use": "e-mail alerts"},
        {"name": "Anthropic Claude (optional AI text)", "kind": "ai", "key": "ANTHROPIC_API_KEY", "on": ok("ANTHROPIC_API_KEY"), "use": "warning drafts"},
    ]
    return {"items": items}

