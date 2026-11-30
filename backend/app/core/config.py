"""Paths and constants shared by the whole API."""
from pathlib import Path

BASE = Path(__file__).resolve().parents[2]      # the backend/ folder
MODELS = BASE / "models"                        # risk_model.pkl, flood_model.pkl, flood_image_model.pkl
DATA = BASE / "data"                            # model reports, history, local database
ASSETS = BASE / "assets"                        # training plots served at /assets
HISTORY_FILE = DATA / "history.json"
HIGH_RISK_THRESHOLD = 0.55
