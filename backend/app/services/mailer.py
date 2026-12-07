"""One place that sends e-mail. Three providers, tried in this order:

  1. Brevo HTTPS API   BREVO_API_KEY (+ BREVO_FROM)   free, no domain (verify one sender address). Works on EVERY Railway plan.
  2. Resend HTTPS API  RESEND_API_KEY (+ RESEND_FROM) needs your own verified domain to reach other people.
  3. SMTP              SMTP_HOST ...                   Gmail / Brevo SMTP. Railway blocks SMTP on Free, Trial and Hobby plans (Pro only).
"""
from __future__ import annotations

import json
import logging
import os
import re
import urllib.error
import urllib.request
from email.utils import parseaddr
from typing import Optional, Tuple

ON_RAILWAY = bool(os.environ.get("RAILWAY_ENVIRONMENT"))
FOOT = "FloodSense alert. Official NDMA/PMD warnings take priority."


def _env(k: str) -> str:
    return os.environ.get(k, "").strip().strip("\"'").strip()


def provider() -> Optional[str]:
    if _env("BREVO_API_KEY"):
        return "brevo"
    if _env("RESEND_API_KEY"):
        return "resend"
    if _env("SMTP_HOST"):
        return "smtp"
    return None


UA = "FloodSense/1.0 (+https://flood-sense-sigma.vercel.app)"   # mail APIs sit behind Cloudflare, which answers 403 to the default "Python-urllib" agent


def _http(req: urllib.request.Request, name: str) -> Tuple[bool, str]:
    req.add_header("User-Agent", UA)
    try:
        urllib.request.urlopen(req, timeout=12).read()
        return True, f"{name} ok"
    except urllib.error.HTTPError as e:
        raw = ""
        body = ""
        try:
            raw = e.read().decode("utf8", "ignore").strip()
            j = json.loads(raw)
            body = str(j.get("message") or j.get("error") or j.get("name") or j)[:200]
        except Exception:                                                  # noqa: BLE001
            body = raw[:200]                                               # not JSON (for example a firewall page): show it as it is
        hint = ""
        if name == "resend" and e.code == 403:
            hint = (" (Resend refused the send. Check: 1) the domain of RESEND_FROM shows Verified in Resend > Domains, "
                    "2) RESEND_FROM is exactly like FloodSense Alerts <alerts@your-verified-domain>, "
                    "3) the API key was created with 'Sending access' for that domain, 4) you are not using onboarding@resend.dev to send to other people)")
        if name == "resend" and e.code == 401:
            hint = " (the Resend API key is wrong: create a new key and copy it whole, it starts with re_)"
        if name == "resend" and e.code == 429:
            hint = " (Resend daily limit reached; it is shared with your other site)"
        if name == "brevo" and e.code in (401, 403):
            hint = " (copy the API key again: Brevo > SMTP & API > API Keys; it starts with xkeysib-)"
        if name == "brevo" and e.code == 400 and "sender" in body.lower():
            hint = " (verify the sender address in Brevo > Senders and use exactly that address in BREVO_FROM)"
        return False, f"{name} HTTP {e.code}: {body or 'empty reply'}{hint}"
    except Exception as e:                                                 # noqa: BLE001
        return False, f"{name} error: {type(e).__name__}: {e}"


def _sender(*keys: str) -> Tuple[str, str]:
    for k in keys:
        v = _env(k)
        if v:
            n, a = parseaddr(v)
            if a:
                return (n or "FloodSense Alerts"), a
    return "FloodSense Alerts", _env("ADMIN_EMAIL") or "alerts@example.com"


def send(to: str, subject: str, text: str, html: Optional[str] = None) -> Tuple[bool, str]:
    """Returns (ok, detail). detail is a readable reason when ok is False; the reason is also written to the server log."""
    ok, why = _send(to, subject, text, html)
    if not ok:
        logging.getLogger("floodsense").warning("e-mail to %s FAILED: %s", to.split("@")[-1] and ("***@" + to.split("@")[-1]), why)
    return ok, why


def _send(to: str, subject: str, text: str, html: Optional[str] = None) -> Tuple[bool, str]:
    kind = provider()
    if not kind:
        return False, "no mail provider: set BREVO_API_KEY (works on Railway Free/Hobby) or RESEND_API_KEY or SMTP_HOST"
    html = html or f"<p style='font:16px Arial'>{text}</p><p style='color:#64748b;font-size:12px'>{FOOT}</p>"
    if kind == "brevo":
        name, addr = _sender("BREVO_FROM", "SMTP_FROM")
        req = urllib.request.Request("https://api.brevo.com/v3/smtp/email", method="POST",
                                     data=json.dumps({"sender": {"name": name, "email": addr}, "to": [{"email": to}], "subject": subject,
                                                      "htmlContent": html, "textContent": f"{text}\n\n{FOOT}"}).encode(),
                                     headers={"api-key": _env("BREVO_API_KEY"), "accept": "application/json", "content-type": "application/json"})
        return _http(req, "brevo")
    if kind == "resend":
        req = urllib.request.Request("https://api.resend.com/emails", method="POST",
                                     data=json.dumps({"from": _env("RESEND_FROM") or "FloodSense <onboarding@resend.dev>", "to": [to], "subject": subject, "html": html}).encode(),
                                     headers={"Authorization": "Bearer " + _env("RESEND_API_KEY"), "Content-Type": "application/json"})
        return _http(req, "resend")
    import smtplib
    from email.message import EmailMessage
    host, port = _env("SMTP_HOST"), int(_env("SMTP_PORT") or "587")
    user, pw = _env("SMTP_USER"), _env("SMTP_PASS").replace(" ", "")
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = subject, _env("SMTP_FROM") or user or "alerts@localhost", to
    m.set_content(f"{text}\n\n{FOOT}")
    m.add_alternative(html, subtype="html")
    try:
        srv = smtplib.SMTP_SSL(host, port, timeout=8) if port == 465 else smtplib.SMTP(host, port, timeout=8)
        with srv:
            if port != 465 and _env("SMTP_STARTTLS") != "0":
                srv.starttls()
            if user and pw:
                srv.login(user, pw)
            srv.send_message(m)
        return True, "smtp ok"
    except Exception as e:                                                 # noqa: BLE001
        why = f"smtp {type(e).__name__}: {str(e)[:120]}"
        if ON_RAILWAY and isinstance(e, (TimeoutError, OSError)) and not isinstance(e, smtplib.SMTPException):
            why += ". Railway blocks SMTP on Free/Trial/Hobby plans: use BREVO_API_KEY (HTTPS) instead"
        return False, why
