"""One place that sends e-mail: the Resend HTTPS API (RESEND_API_KEY + RESEND_FROM on your verified domain)."""
from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from html import escape
from typing import Optional, Tuple

FOOT = "FloodSense alert. Official NDMA/PMD warnings take priority."
UA = "FloodSense/1.0 (+https://flood-sense-sigma.vercel.app)"   # Resend sits behind Cloudflare, which answers 403 to the default "Python-urllib" agent


SUPPORT = lambda: _env("SUPPORT_EMAIL") or "alerts@viro.pk"        # shown in every mail as the help address; replies go here too
PKT = timezone(timedelta(hours=5))                                 # Pakistan time (no daylight saving)


def _env(k: str) -> str:
    return os.environ.get(k, "").strip().strip("\"'").strip()


def provider() -> Optional[str]:
    return "resend" if _env("RESEND_API_KEY") else None


def _http(req: urllib.request.Request) -> Tuple[bool, str]:
    req.add_header("User-Agent", UA)
    try:
        urllib.request.urlopen(req, timeout=12).read()
        return True, "resend ok"
    except urllib.error.HTTPError as e:
        raw = body = ""
        try:
            raw = e.read().decode("utf8", "ignore").strip()
            j = json.loads(raw)
            body = str(j.get("message") or j.get("error") or j.get("name") or j)[:200]
        except Exception:                                                  # noqa: BLE001
            body = raw[:200]                                               # not JSON (for example a firewall page): show it as it is
        hint = ""
        if e.code == 403:
            hint = (" (Resend refused the send. Check: 1) the domain of RESEND_FROM shows Verified in Resend > Domains, "
                    "2) RESEND_FROM is exactly like FloodSense Alerts <alerts@your-verified-domain>, "
                    "3) the API key was created with 'Sending access' for that domain, 4) you are not using onboarding@resend.dev to send to other people)")
        elif e.code == 401:
            hint = " (the Resend API key is wrong: create a new key and copy it whole, it starts with re_)"
        elif e.code == 429:
            hint = " (Resend daily limit reached; it is shared with your other site)"
        return False, f"resend HTTP {e.code}: {body or 'empty reply'}{hint}"
    except Exception as e:                                                 # noqa: BLE001
        return False, f"resend error: {type(e).__name__}: {e}"


def send(to: str, subject: str, text: str, html: Optional[str] = None, text_alt: Optional[str] = None) -> Tuple[bool, str]:
    """Returns (ok, detail). detail is a readable reason when ok is False; the reason is also written to the server log."""
    ok, why = _send(to, subject, text, html, text_alt)
    if not ok:
        logging.getLogger("floodsense").warning("e-mail to ***@%s FAILED: %s", to.split("@")[-1], why)
    return ok, why


def _send(to: str, subject: str, text: str, html: Optional[str] = None, text_alt: Optional[str] = None) -> Tuple[bool, str]:
    if not provider():
        return False, "no mail provider: set RESEND_API_KEY and RESEND_FROM (your verified domain) on Railway"
    html = html or f"<p style='font:16px Arial'>{text}</p><p style='color:#64748b;font-size:12px'>{FOOT}</p>"
    req = urllib.request.Request("https://api.resend.com/emails", method="POST",
                                 data=json.dumps({"from": _env("RESEND_FROM") or "FloodSense <onboarding@resend.dev>", "to": [to], "subject": subject, "html": html, "reply_to": SUPPORT(), **({"text": text_alt} if text_alt else {})}).encode(),
                                 headers={"Authorization": "Bearer " + _env("RESEND_API_KEY"), "Content-Type": "application/json"})
    return _http(req)


# ---------------------------------------------------------------- the alert e-mail design
# Table layout with inline CSS (the only thing Gmail, Outlook and phone mail apps all render the same way).
_SEV = {  # label, accent colour, soft background, what to do
    "info":     ("INFO",     "#0284c7", "#e0f2fe", ["Keep the FloodSense app open for updates.", "Charge your phone and keep your documents together."]),
    "moderate": ("WATCH",    "#d97706", "#fef3c7", ["Stay alert and follow local news.", "Keep your phone charged and avoid low-lying roads."]),
    "warning":  ("WARNING",  "#ea580c", "#ffedd5", ["Avoid low-lying areas, underpasses and river banks.", "Pack documents, medicines and water in one bag.", "Know your nearest shelter in FloodSense."]),
    "high":     ("WARNING",  "#ea580c", "#ffedd5", ["Avoid low-lying areas, underpasses and river banks.", "Pack documents, medicines and water in one bag.", "Know your nearest shelter in FloodSense."]),
    "danger":   ("DANGER",   "#dc2626", "#fee2e2", ["Move to higher ground or your nearest shelter now.", "Never walk or drive through flood water.", "In an emergency call Rescue 1122 or your local emergency number."]),
    "severe":   ("DANGER",   "#dc2626", "#fee2e2", ["Move to higher ground or your nearest shelter now.", "Never walk or drive through flood water.", "In an emergency call Rescue 1122 or your local emergency number."]),
}


def _site() -> str:
    return (_env("SITE_URL") or _env("NEXT_PUBLIC_SITE_URL")).rstrip("/")


def _when(iso: Optional[str] = None) -> str:
    try:
        t = datetime.fromisoformat(iso.replace("Z", "+00:00")) if iso else datetime.now(timezone.utc)
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
    except Exception:                                                      # noqa: BLE001
        t = datetime.now(timezone.utc)
    return t.astimezone(PKT).strftime("%A %d %B %Y, %H:%M") + " PKT"


def alert_email(title: str, body: str, severity: str = "warning", city: Optional[str] = None, when: Optional[str] = None,
                title_ur: Optional[str] = None, body_ur: Optional[str] = None, chance: Optional[float] = None,
                link: Optional[str] = None, button: str = "Open FloodSense", heading: Optional[str] = None,
                tips_override: Optional[list] = None) -> Tuple[str, str]:
    """Returns (html, plain_text) for one alert."""
    label, color, soft, tips = _SEV.get((severity or "warning").lower(), _SEV["warning"])
    label = heading or label
    tips = tips_override or tips
    e = lambda x: escape(str(x or ""))                                     # noqa: E731
    site = _site()
    url = link or (site + "/inbox" if site else "")
    stamp = _when(when)
    where = f"{e(city)} &middot; " if city else ""
    chip = (f'<span style="display:inline-block;margin-left:8px;padding:3px 10px;border-radius:999px;background:{soft};color:{color};font-size:12px;font-weight:700">'
            f'Flood risk {round(float(chance))}%</span>') if chance else ""
    ur = ""
    if body_ur:
        ur = (f'<tr><td style="padding:0 32px 8px"><div dir="rtl" style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px;padding:16px 18px;text-align:right;'
              f'font-family:\'Noto Nastaliq Urdu\',\'Noto Naskh Arabic\',Tahoma,Arial,sans-serif;color:#0f172a">'
              + (f'<div style="font-size:18px;font-weight:700;margin-bottom:6px">{e(title_ur)}</div>' if title_ur else "")
              + f'<div style="font-size:16px;line-height:2">{e(body_ur)}</div></div></td></tr>')
    tips_html = "".join(f'<tr><td style="padding:4px 0;font-size:14px;line-height:1.5;color:#334155"><span style="color:{color};font-weight:700">&#10003;</span>&nbsp; {e(t)}</td></tr>' for t in tips)
    button = (f'<tr><td style="padding:8px 32px 24px"><a href="{e(url)}" style="display:inline-block;background:{color};color:#ffffff;text-decoration:none;font-weight:700;'
              f'font-size:15px;padding:13px 26px;border-radius:12px">{e(button)}</a></td></tr>') if url else ""
    help_ = SUPPORT()
    html = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light only"><title>{e(title)}</title></head>
<body style="margin:0;padding:0;background:#eef2f7;-webkit-text-size-adjust:100%">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;color:transparent">{e(label)}: {e(body)[:110]}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#eef2f7"><tr><td align="center" style="padding:24px 12px">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:600px;background:#ffffff;border-radius:20px;overflow:hidden;border:1px solid #dbe3ee;font-family:Inter,'Segoe UI',Roboto,Arial,sans-serif">
  <tr><td style="background:#0a1530;background-image:linear-gradient(135deg,#0a1530,#0369a1);padding:22px 32px">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>
      <td style="font-size:22px;font-weight:800;color:#ffffff;letter-spacing:.2px">&#128167; FloodSense</td>
      <td align="right" style="font-size:12px;color:#bae6fd">Flood warning &amp; response</td></tr></table></td></tr>
  <tr><td style="background:{color};padding:10px 32px;color:#ffffff;font-size:13px;font-weight:800;letter-spacing:1.2px">{label} &nbsp;&middot;&nbsp; <span style="font-weight:600;letter-spacing:.2px">{where}{e(stamp)}</span></td></tr>
  <tr><td style="padding:28px 32px 6px"><h1 style="margin:0;font-size:24px;line-height:1.25;color:#0f172a">{e(title)}</h1>{('<div style="margin-top:10px">'+chip+'</div>') if chip else ''}</td></tr>
  <tr><td style="padding:14px 32px 20px;font-size:16px;line-height:1.65;color:#1e293b">{e(body)}</td></tr>
  {ur}
  <tr><td style="padding:12px 32px 4px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:{soft};border-radius:12px"><tr><td style="padding:14px 18px">
    <div style="font-size:12px;font-weight:800;letter-spacing:1px;color:{color};margin-bottom:6px">WHAT TO DO</div>
    <table role="presentation" cellpadding="0" cellspacing="0">{tips_html}</table></td></tr></table></td></tr>
  {button}
  <tr><td style="padding:0 32px 22px"><div style="border-top:1px solid #e2e8f0;padding-top:16px;font-size:14px;line-height:1.6;color:#475569">
    <strong style="color:#0f172a">Need help?</strong> Reply to this e-mail or write to <a href="mailto:{e(help_)}" style="color:{color};font-weight:700;text-decoration:none">{e(help_)}</a>.</div></td></tr>
  <tr><td style="background:#f8fafc;padding:16px 32px;font-size:12px;line-height:1.6;color:#64748b;border-top:1px solid #e2e8f0">
    Sent {e(stamp)}. Official NDMA / PMD warnings always take priority over FloodSense alerts.<br>
    You get this e-mail because flood alerts are on for your account{(' (' + e(city) + ')') if city else ''}. You can turn them off any time in <a href="{e(site + '/account') if site else '#'}" style="color:#64748b">Account</a>.</td></tr>
</table></td></tr></table></body></html>"""
    lines = [f"[{label}] {title}", f"{city + ' - ' if city else ''}{stamp}", "", body]
    if body_ur:
        lines += ["", (title_ur or ""), body_ur]
    lines += ["", "What to do:"] + [f"- {t}" for t in tips]
    if url:
        lines += ["", f"{button}: {url}"]
    lines += ["", f"Need help? Reply to this e-mail or write to {help_}.", "Official NDMA / PMD warnings take priority over FloodSense alerts."]
    return html, "\n".join(lines)


def send_alert(to: str, subject: str, title: str, body: str, severity: str = "warning", city: Optional[str] = None, when: Optional[str] = None,
               title_ur: Optional[str] = None, body_ur: Optional[str] = None, chance: Optional[float] = None, link: Optional[str] = None,
               button: str = "Open FloodSense", heading: Optional[str] = None, tips_override: Optional[list] = None) -> Tuple[bool, str]:
    html, text = alert_email(title, body, severity, city, when, title_ur, body_ur, chance, link, button, heading, tips_override)
    return send(to, subject, text, html, text)
