"""Optional Firebase Cloud Messaging (free phone push): send a notification to a list of device tokens."""
from __future__ import annotations

import json
import os
import urllib.request
from typing import Any, Dict, List


from app.db import database as db


# =============================================================================== Firebase Cloud Messaging (optional push channel)
# Set FIREBASE_PROJECT_ID and FIREBASE_SERVICE_ACCOUNT_JSON (raw JSON or base64 of it) to turn it on. Without them, push rows are
# recorded as "simulated". OneSignal (website side) and FCM are alternatives: configure one of them.
_fcm_cache: Dict[str, Any] = {"creds": None}


def fcm_configured() -> bool:
    return bool(os.environ.get("FIREBASE_PROJECT_ID") and os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON"))


def _fcm_token() -> str:
    import base64
    from google.auth.transport.requests import Request as GReq
    from google.oauth2 import service_account
    c = _fcm_cache["creds"]
    if c is None:
        raw = os.environ["FIREBASE_SERVICE_ACCOUNT_JSON"].strip()
        info = json.loads(raw if raw.startswith("{") else base64.b64decode(raw).decode())
        c = service_account.Credentials.from_service_account_info(info, scopes=["https://www.googleapis.com/auth/firebase.messaging"])
        _fcm_cache["creds"] = c
    if not c.valid:
        c.refresh(GReq())
    return c.token


def fcm_send(tokens: List[str], title: str, body: str, url: str = "/inbox", severity: str = "") -> Dict[str, Any]:
    """Send one data message per device through FCM HTTP v1. Dead tokens (UNREGISTERED / 404) are deleted. Replaceable in tests."""
    if not fcm_configured():
        return {"configured": False, "sent": 0, "failed": 0, "removed": 0}
    sent = failed = removed = 0
    try:
        access = _fcm_token()
    except Exception as e:
        return {"configured": True, "sent": 0, "failed": len(tokens), "removed": 0, "error": f"auth: {type(e).__name__}"}
    endpoint = f"https://fcm.googleapis.com/v1/projects/{os.environ['FIREBASE_PROJECT_ID']}/messages:send"
    for t in tokens:
        msg = {"message": {"token": t, "data": {"title": title, "body": body, "url": url, "severity": severity},
                           "webpush": {"headers": {"Urgency": "high", "TTL": "3600"}, "fcm_options": {"link": url}}}}
        try:
            req = urllib.request.Request(endpoint, data=json.dumps(msg).encode(), method="POST",
                                         headers={"Authorization": f"Bearer {access}", "Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=8).read()
            sent += 1
        except urllib.error.HTTPError as e:
            txt = e.read().decode(errors="ignore")
            if e.code == 404 or "UNREGISTERED" in txt:
                db.run("delete from push_tokens where token=?", (t,))
                removed += 1
            else:
                failed += 1
        except Exception:
            failed += 1
    return {"configured": True, "sent": sent, "failed": failed, "removed": removed}


