"""SQLite fallback only (not used when DATABASE_URL points to PostgreSQL). Free persistence for hosts with a wiped disk: copy the operations SQLite file to a PRIVATE Supabase Storage bucket
and restore it on the next start. Needs SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY. Set OPS_BACKUP=0 to disable.
The file is small (well under 1 MB for a demo), so the free 1 GB Storage quota is plenty."""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional, Tuple

from app.db import database as db

BUCKET = os.environ.get("OPS_BACKUP_BUCKET", "ops-backup")
OBJECT = "ops.db"
_state = {"last_pushed_writes": -1, "last_error": None, "last_push": None, "restored": False}


def enabled() -> bool:
    return (not db.IS_PG) and bool(os.environ.get("SUPABASE_URL") and os.environ.get("SUPABASE_SERVICE_ROLE_KEY")) and os.environ.get("OPS_BACKUP", "1") != "0"


def _call(method: str, path: str, data: Optional[bytes] = None, headers: Optional[dict] = None) -> Tuple[int, bytes]:
    key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    h = {"apikey": key, "Authorization": f"Bearer {key}", **(headers or {})}
    req = urllib.request.Request(os.environ["SUPABASE_URL"].rstrip("/") + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def ensure_bucket() -> None:
    _call("POST", "/storage/v1/bucket", json.dumps({"id": BUCKET, "name": BUCKET, "public": False}).encode(), {"Content-Type": "application/json"})  # 4xx if it exists: fine


def restore_if_missing() -> str:
    """Call BEFORE the database is opened. Returns what happened (for logs and tests)."""
    if not enabled():
        return "disabled"
    p = Path(db.DB_PATH)
    if p.exists() and p.stat().st_size > 8192:
        return "local-db-present"
    try:
        for path in (f"/storage/v1/object/authenticated/{BUCKET}/{OBJECT}", f"/storage/v1/object/{BUCKET}/{OBJECT}"):
            st, body = _call("GET", path)
            if st == 200 and body[:15] == b"SQLite format 3":
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(body)
                _state["restored"] = True
                return f"restored {len(body)} bytes"
        return "no-backup-found"
    except Exception as e:  # never block start-up
        _state["last_error"] = f"restore: {type(e).__name__}"
        return "restore-error"


def _snapshot() -> bytes:
    """Consistent copy of the live database (SQLite online backup API)."""
    with tempfile.TemporaryDirectory() as d:
        dst = Path(d) / "snap.db"
        out = sqlite3.connect(str(dst))
        with db._lock:
            db.conn().backup(out)
        out.close()
        return dst.read_bytes()


def push(force: bool = False) -> bool:
    if not enabled():
        return False
    if not force and db.WRITES == _state["last_pushed_writes"]:
        return False
    try:
        ensure_bucket()
        st, body = _call("POST", f"/storage/v1/object/{BUCKET}/{OBJECT}", _snapshot(), {"Content-Type": "application/octet-stream", "x-upsert": "true"})
        if st in (200, 201):
            _state.update(last_pushed_writes=db.WRITES, last_push=db.now(), last_error=None)
            return True
        _state["last_error"] = f"push HTTP {st}"
    except Exception as e:
        _state["last_error"] = f"push: {type(e).__name__}"
    return False


def start_background(interval: int = 60) -> None:
    if not enabled():
        return
    def loop() -> None:
        while True:
            time.sleep(interval)
            push()
    threading.Thread(target=loop, daemon=True, name="ops-backup").start()


def status() -> dict:
    return {"enabled": enabled(), "bucket": BUCKET, **_state}
