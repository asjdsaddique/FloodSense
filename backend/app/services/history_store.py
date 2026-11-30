"""Saved predictions (one JSON file, filtered per signed-in user by the router)."""
from __future__ import annotations

import json
import threading
from typing import List

from app.core.config import HISTORY_FILE

HISTORY_LOCK = threading.Lock()


def read_history() -> List[dict]:
    if not HISTORY_FILE.exists():
        return []
    try:
        return json.loads(HISTORY_FILE.read_text())
    except Exception:
        return []


def write_history(items: List[dict]) -> None:
    HISTORY_FILE.write_text(json.dumps(items[-500:], indent=1))

