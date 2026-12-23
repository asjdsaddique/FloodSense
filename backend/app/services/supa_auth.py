"""E-mail + password accounts kept in Supabase Auth (salted bcrypt). Switched on with SUPABASE_PASSWORD_AUTH=1.
Nothing here logs passwords or tokens."""
import json
import logging
import os
import urllib.error
import urllib.request

log = logging.getLogger("floodsense")


def _cfg():
    return os.environ.get("SUPABASE_URL", "").rstrip("/"), os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")


def enabled() -> bool:
    return os.environ.get("SUPABASE_PASSWORD_AUTH", "0") == "1" and all(_cfg())


def _call(method: str, path: str, body=None):
    base, key = _cfg()
    req = urllib.request.Request(f"{base}/auth/v1{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, {}
    except Exception as e:                                   # noqa: BLE001  network trouble
        log.warning("supabase auth: %s", type(e).__name__)
        return 0, {}


def password_ok(email: str, password: str) -> bool:
    status, data = _call("POST", "/token?grant_type=password", {"email": email, "password": password})
    return status == 200 and bool(data.get("access_token"))


def _user_id(email: str):
    """generate_link returns the user (creating it if missing) and sends no e-mail."""
    status, data = _call("POST", "/admin/generate_link", {"type": "magiclink", "email": email})
    return data.get("id") if status == 200 else None


def _update(email: str, changes: dict) -> bool:
    uid = _user_id(email)
    return bool(uid) and _call("PUT", f"/admin/users/{uid}", changes)[0] == 200


def set_password(email: str, password: str) -> bool:
    status, _ = _call("POST", "/admin/users", {"email": email, "password": password, "email_confirm": True})
    if status in (200, 201):
        return True
    return status in (400, 409, 422) and _update(email, {"password": password, "email_confirm": True})


def change_email(old: str, new: str) -> bool:
    return _update(old, {"email": new, "email_confirm": True})


def delete_user(email: str) -> bool:
    uid = _user_id(email)
    return bool(uid) and _call("DELETE", f"/admin/users/{uid}")[0] in (200, 204)
