"""Plain-language reasons for failures: printed in the server log (Railway > Deploy Logs) and returned to admins.

Every line says WHAT is wrong and HOW to fix it, e.g.
  ERROR [floodsense] push: ONESIGNAL_REST_API_KEY is missing -> add it on Railway (OneSignal > Settings > Keys & IDs)
No secret value is ever printed, only variable names.
"""
from __future__ import annotations

import logging
import os
import re
import sys
from typing import Dict, List

log = logging.getLogger("floodsense")


def setup_logging() -> None:
    if log.handlers:
        return
    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(logging.Formatter("%(levelname)s [floodsense] %(message)s"))
    log.addHandler(h)
    log.setLevel(logging.INFO)
    log.propagate = False


def _v(k: str) -> str:
    return os.environ.get(k, "").strip().strip("\"'").strip()


def _p(level: str, area: str, problem: str, fix: str) -> Dict[str, str]:
    return {"level": level, "area": area, "problem": problem, "fix": fix}


def problems() -> List[Dict[str, str]]:
    """Checks the environment variables and returns what is missing or wrong. Never includes values."""
    out: List[Dict[str, str]] = []
    rail = bool(os.environ.get("RAILWAY_ENVIRONMENT"))
    if not _v("DATABASE_URL"):
        out.append(_p("warn", "database", "DATABASE_URL is missing: using a local SQLite file, accounts and alerts are lost on every redeploy.", "Railway > Variables > DATABASE_URL = Supabase Session pooler string."))
    if not (_v("ADMIN_EMAIL") and _v("ADMIN_PASSWORD")):
        out.append(_p("warn", "admin", "ADMIN_EMAIL / ADMIN_PASSWORD missing: no admin account is created.", "Add both on Railway."))
    for k in ("DEMO_AUTH", "DEMO_LOGINS", "SEED_DEMO"):
        if _v(k) == "1" and rail:
            out.append(_p("error", "security", f"{k}=1 on a live deploy: demo logins are open to everyone.", f"Set {k}=0 on Railway."))
    cors = _v("CORS_ORIGINS")
    if not cors:
        out.append(_p("error", "cors", "CORS_ORIGINS is missing: the website cannot call this API (browser shows 'blocked by CORS').", "Railway > Variables > CORS_ORIGINS = https://your-site.vercel.app"))
    elif cors == "*":
        out.append(_p("warn", "cors", "CORS_ORIGINS is '*' (any website may call the API).", "Set it to your Vercel address."))
    for k in ("CORS_ORIGINS", "SITE_URL"):
        for u in [x.strip() for x in _v(k).split(",") if x.strip() and x.strip() != "*"]:
            if not u.startswith("http"):
                out.append(_p("error", "url", f"{k} entry '{u}' has no https:// at the start.", "Write the full address, e.g. https://flood-sense-sigma.vercel.app"))
            elif u.endswith("/"):
                out.append(_p("warn", "url", f"{k} entry ends with '/': it will not match the browser's origin.", "Remove the last slash."))
    if not _v("SITE_URL"):
        out.append(_p("warn", "push", "SITE_URL is missing: tapping a push notification will not open the site.", "Railway > Variables > SITE_URL = your Vercel address."))
    # Google sign-in
    su, sk = _v("SUPABASE_URL"), _v("SUPABASE_SERVICE_ROLE_KEY")
    if not su or not sk:
        out.append(_p("warn", "google", "SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY missing: 'Continue with Google' will answer 503.", "Add both on Railway (Supabase > Project Settings > API)."))
    elif not su.startswith("https://") or su.endswith("/"):
        out.append(_p("error", "google", "SUPABASE_URL must start with https:// and have no slash at the end.", "Example: https://abcd1234.supabase.co"))
    # Push
    aid, akey = _v("ONESIGNAL_APP_ID"), _v("ONESIGNAL_REST_API_KEY")
    if not aid or not akey:
        out.append(_p("warn", "push", f"{'ONESIGNAL_APP_ID' if not aid else 'ONESIGNAL_REST_API_KEY'} is missing: push notifications are off (popup and e-mail still work).", "Railway > Variables, from OneSignal > Settings > Keys & IDs."))
    else:
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", aid):
            out.append(_p("error", "push", "ONESIGNAL_APP_ID is not an App ID (should look like 202d4f61-1ca9-42df-9d36-bb17d8123abc).", "Copy the App ID, not the REST key."))
        if " " in akey or not akey.startswith("os_"):
            out.append(_p("warn", "push", "ONESIGNAL_REST_API_KEY does not look like a new App API Key (os_v2_app_...). Old keys still work, but 'Access denied' usually means a wrong or other-app key.", "OneSignal > Settings > Keys & IDs > copy the App API Key of the same app."))
    # E-mail
    from app.services import mailer
    kind = mailer.provider()
    if not kind:
        out.append(_p("warn", "email", "No e-mail provider: e-mail alerts are off.", "Railway > Variables: BREVO_API_KEY + BREVO_FROM (free, no domain)."))
    elif kind == "smtp" and rail:
        out.append(_p("error", "email", "SMTP is blocked by Railway on Free/Trial/Hobby plans: e-mail will fail with timeouts.", "Use BREVO_API_KEY + BREVO_FROM (HTTPS) instead and remove SMTP_*."))
    elif kind == "brevo" and not _v("BREVO_FROM"):
        out.append(_p("error", "email", "BREVO_FROM is missing: Brevo refuses mail without a verified sender.", "BREVO_FROM = FloodSense Alerts <address you verified in Brevo > Senders>."))
    elif kind == "resend" and not _v("RESEND_FROM"):
        out.append(_p("warn", "email", "RESEND_FROM is missing: Resend only delivers to your own sign-up address without a verified domain.", "Verify a domain in Resend or use Brevo."))
    # Photo model: the cloud must NOT load PyTorch on a small plan; the model runs on the owner's laptop (local_model_server.py)
    off = os.environ.get("IMAGE_ENABLED", "1").strip().lower() in ("0", "false", "no", "off")
    if rail and (os.environ.get("RAILWAY_DOCKERFILE_PATH") or _v("FLOOD_MODEL_URL")) and not off:
        out.append(_p("error", "image-model", "RAILWAY_DOCKERFILE_PATH / FLOOD_MODEL_URL are set: loading PyTorch + the model runs this service out of memory (restart loop, 502, CORS errors).", "Delete both (and IMAGE_TTA) and set IMAGE_ENABLED=0. Run the model on your laptop: python local_model_server.py"))
    elif rail and not off:
        out.append(_p("info", "image-model", "IMAGE_ENABLED is not 0: the cloud will try to load the photo model if PyTorch is installed.", "On the Railway trial/free plan set IMAGE_ENABLED=0 and run the model on your laptop (docs/LOCAL_MODEL.md)."))
    return out


def log_startup() -> None:
    setup_logging()
    ps = problems()
    log.info("config check: %d problem(s) found" if ps else "config check: all good", *([len(ps)] if ps else []))
    for p in ps:
        (log.error if p["level"] == "error" else log.warning)("%s: %s -> %s", p["area"], p["problem"], p["fix"])
