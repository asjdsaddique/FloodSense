"""Citizen flood reports, verification (verified / uncertain / rejected) and flood-extent tiles."""
from __future__ import annotations

import hashlib
import io
import json
import random
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field

from app.core.auth import STAFF, get_actor, need
from app.core.hooks import hooks
from app.db import database as db
from app.services.geo import haversine_m

router = APIRouter()

# =============================================================================== F5: reports + extent
def verify_core(f: Dict, fresh_h: float = 24.0, stale_h: float = 72.0) -> Dict:
    """Pure function, used for live reports AND for the labelled evaluation set.
    f: cnn_p (0..1 or None), age_h, in_coverage, duplicate, nearby (other reports within 3 km / 12 h), risk_level (nearest city) or None."""
    ev: List[Dict] = []
    hard: List[str] = []
    age = f["age_h"]
    cnn = f.get("cnn_p")
    if age < -0.25:
        hard.append("Photo time is in the future")
    if age > stale_h:
        hard.append(f"Photo is older than {int(stale_h)} h")
    if not f["in_coverage"]:
        hard.append("Location is outside the monitored districts")
    if f.get("duplicate"):
        hard.append("The same photo was already submitted")
    if cnn is not None and cnn < 0.15:
        hard.append("The image check sees no flooding in this photo")
    s_time = 1.0 if age <= fresh_h else max(0.3, 1.0 - 0.7 * (age - fresh_h) / (stale_h - fresh_h))
    lvl = f.get("risk_level")
    s_loc = {"Severe": 1.0, "High": 1.0, "Moderate": 0.8, "Low": 0.35, None: 0.5}[lvl]
    s_corr = min(1.0, f["nearby"] / 2.0)
    w = {"img": 0.45, "time": 0.15, "loc": 0.20, "corr": 0.20}
    comps = {"time": s_time, "loc": s_loc, "corr": s_corr}
    if cnn is None:
        w.pop("img")
    else:
        comps["img"] = cnn
    tot = sum(w.values())
    score = sum(w[k] * comps[k] for k in w) / tot
    ev.append({"rule": "Image shows flooding", "value": None if cnn is None else round(cnn, 2), "ok": None if cnn is None else cnn >= 0.5,
               "detail": "image model not available: image signal skipped" if cnn is None else f"flood probability {cnn:.0%}"})
    ev.append({"rule": "Taken recently", "value": round(age, 1), "ok": 0 <= age <= fresh_h, "detail": f"{age:.1f} h old (fresh <= {int(fresh_h)} h, rejected > {int(stale_h)} h)"})
    ev.append({"rule": "Location is plausible", "value": lvl, "ok": lvl in ("Moderate", "High", "Severe") if lvl else None,
               "detail": f"nearest monitored city risk: {lvl}" if lvl else "no monitored city nearby"})
    ev.append({"rule": "Other reports nearby", "value": f["nearby"], "ok": f["nearby"] >= 2, "detail": f"{f['nearby']} other report(s) within 3 km in 12 h"})
    ev.append({"rule": "Not a re-used photo", "value": None, "ok": not f.get("duplicate"), "detail": "photo fingerprint is new" if not f.get("duplicate") else "duplicate fingerprint"})
    if hard or score < 0.35:
        verdict = "rejected"
    elif score >= 0.70 and f["nearby"] >= (1 if cnn is not None else 2):
        verdict = "verified"           # a single uncorroborated photo is never auto-verified
    else:
        verdict = "uncertain"
    return {"verdict": verdict, "score": round(score, 3), "hard_failures": hard, "evidence": ev}


def _ahash(img) -> str:
    g = img.convert("L").resize((8, 8))
    px = list(g.getdata())
    avg = sum(px) / 64
    return "".join("1" if p > avg else "0" for p in px)


def _hamming(a: str, b: str) -> int:
    return sum(x != y for x, y in zip(a, b))


def _nearest_city(lat: float, lon: float):
    best = None
    for r in hooks["rank_all"]():
        d = haversine_m(lat, lon, r["lat"], r["lon"]) / 1000
        if best is None or d < best[0]:
            best = (d, r)
    return best


@router.post("/api/reports")
async def submit_report(file: UploadFile = File(...), lat: float = Form(...), lon: float = Form(...), description: str = Form(""),
                        taken_at: Optional[str] = Form(None), actor=Depends(get_actor)):
    a = need(actor)
    from PIL import Image
    raw = await file.read()
    if len(raw) > 12 * 1024 * 1024:
        raise HTTPException(413, "Photo too large (max 12 MB)")
    try:
        img = Image.open(io.BytesIO(raw)).convert("RGB")
    except Exception:
        raise HTTPException(400, "That file is not a readable image")
    recent = db.one("select count(*) n from reports where user_id=? and created_at > ?", (a["id"], (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()))
    if recent["n"] >= 6:
        raise HTTPException(429, "Report limit reached (6 per hour). Try again later.")
    try:
        t_taken = datetime.fromisoformat(taken_at.replace("Z", "+00:00")) if taken_at else datetime.now(timezone.utc)
        if t_taken.tzinfo is None:
            t_taken = t_taken.replace(tzinfo=timezone.utc)
    except Exception:
        raise HTTPException(422, "taken_at must be an ISO date-time")
    age_h = (datetime.now(timezone.utc) - t_taken).total_seconds() / 3600
    h = _ahash(img)
    dup = any(_hamming(h, r["image_hash"]) <= 3 for r in db.q("select image_hash from reports where image_hash is not null"))
    cnn_p, cnn_v = None, None
    try:
        if hooks.get("classify"):
            res = hooks["classify"](img)
            if res:
                cnn_p, cnn_v = float(res["probabilities"]["Flood"]), res["verdict"]
    except Exception:
        pass
    near = _nearest_city(lat, lon)
    in_cov = near is not None and near[0] <= 60
    level = next((r["level"] for r in hooks["rank_all"]() if near and r["id"] == near[1]["id"]), None) if in_cov else None
    since = (datetime.now(timezone.utc) - timedelta(hours=12)).isoformat()
    nearby = sum(1 for r in db.q("select lat,lon from reports where created_at > ? and verdict != 'rejected'", (since,)) if haversine_m(lat, lon, r["lat"], r["lon"]) <= 3000)
    f = {"cnn_p": cnn_p, "age_h": age_h, "in_coverage": in_cov, "duplicate": dup, "nearby": nearby, "risk_level": level}
    res = verify_core(f, float(db.get_setting("report_fresh_hours")), float(db.get_setting("report_stale_hours")))
    rid = "r-" + hashlib.sha1(f"{a['id']}{time.time()}".encode()).hexdigest()[:8]
    small = img.copy()
    small.thumbnail((1280, 1280))
    buf = io.BytesIO()
    small.save(buf, "JPEG", quality=80)
    db.run("insert into report_photos(report_id,mime,data,created_at) values(?,?,?,?)", (rid, "image/jpeg", buf.getvalue(), db.now()))
    db.run("insert into reports(id,user_id,lat,lon,taken_at,description,image_hash,image_name,cnn_p_flood,cnn_verdict,score,verdict,evidence,created_at) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
           (rid, a["id"], lat, lon, t_taken.isoformat(), description[:300], h, file.filename, cnn_p, cnn_v, res["score"], res["verdict"], json.dumps(res, ensure_ascii=False), db.now()))
    db.log(a, f"report_{res['verdict']}", "report", rid, {"score": res["score"], "hard": res["hard_failures"]})
    db.mirror("reports", {"id": rid, "lat": lat, "lon": lon, "verdict": res["verdict"], "score": res["score"]}, True)
    return {"id": rid, **res, "cnn": {"p_flood": cnn_p, "verdict": cnn_v}, "features": f}


@router.get("/api/reports")
def list_reports(actor=Depends(get_actor)):
    staff = actor and actor["role"] in STAFF
    rows = db.q("select r.id,r.lat,r.lon,r.taken_at,r.description,r.cnn_p_flood,r.cnn_verdict,r.score,r.verdict,r.evidence,r.overridden_by,r.created_at,r.user_id,"
                "u.name reporter,u.role reporter_role,u.email reporter_email, (select count(*) from report_photos p where p.report_id=r.id) has_photo "
                "from reports r join users u on u.id=r.user_id order by r.created_at desc limit 300")
    out = []
    for r in rows:
        if not staff and r["verdict"] == "rejected" and not (actor and r["user_id"] == actor["id"]):
            continue
        r["evidence"] = json.loads(r["evidence"] or "{}")
        r["has_photo"] = bool(r["has_photo"])
        if not staff:
            for k in ("reporter_email", "user_id"):
                r.pop(k, None)
            r["reporter"], r["reporter_role"] = "Citizen", None
        out.append(r)
    return out


@router.get("/api/reports/photos")
def photo_reports(actor=Depends(get_actor)):
    """Staff only: every report that has a stored photo, with who sent it, plus how many reports exist in total."""
    need(actor, *STAFF)
    rows = db.q("select r.id,r.lat,r.lon,r.description,r.cnn_p_flood,r.cnn_verdict,r.verdict,r.score,r.created_at,"
                "u.name reporter,u.role reporter_role,u.email reporter_email from reports r join users u on u.id=r.user_id "
                "where exists (select 1 from report_photos p where p.report_id=r.id) order by r.created_at desc limit 300")
    total = db.one("select count(*) n from reports")["n"]
    return {"photos": rows, "total_reports": total}


@router.get("/api/reports/{rid}/photo")
def report_photo(rid: str, actor=Depends(get_actor)):
    """The photo a citizen sent. Only officers, analysts and admins can open it."""
    need(actor, *STAFF)
    row = db.one("select mime,data from report_photos where report_id=?", (rid,))
    if not row:
        raise HTTPException(404, "No photo stored for this report")
    return Response(content=bytes(row["data"]), media_type=row["mime"], headers={"Cache-Control": "private, max-age=300"})


class PhotoCheckIn(BaseModel):
    p_flood: float = Field(..., ge=0, le=1)
    verdict: str = Field(..., pattern="^(flood|non_flood|uncertain)$")


@router.post("/api/reports/{rid}/photo-check")
def save_photo_check(rid: str, body: PhotoCheckIn, actor=Depends(get_actor)):
    """Staff run the flood image model (on the project laptop or in the cloud) and save the reading here."""
    a = need(actor, *STAFF)
    if not db.one("select 1 x from reports where id=?", (rid,)):
        raise HTTPException(404, "Report not found")
    db.run("update reports set cnn_p_flood=?, cnn_verdict=? where id=?", (body.p_flood, body.verdict, rid))
    db.log(a, "report_photo_checked", "report", rid, {"p_flood": round(body.p_flood, 3), "verdict": body.verdict})
    return {"id": rid, "p_flood": body.p_flood, "verdict": body.verdict}


class OverrideIn(BaseModel):
    verdict: str = Field(..., pattern="^(verified|uncertain|rejected)$")
    note: Optional[str] = Field(None, max_length=200)


@router.post("/api/reports/{rid}/override")
def override_report(rid: str, body: OverrideIn, actor=Depends(get_actor)):
    a = need(actor, "officer", "admin")
    db.run("update reports set verdict=?, overridden_by=? where id=?", (body.verdict, a["name"], rid))
    db.log(a, "report_override", "report", rid, {"verdict": body.verdict, "note": body.note})
    return {"ok": True}


@router.delete("/api/reports/{rid}")
def del_report(rid: str, actor=Depends(get_actor)):
    a = need(actor, "admin")
    db.run("delete from reports where id=?", (rid,))
    db.log(a, "report_removed", "report", rid)
    return {"ok": True}


def labelled_set(n: int = 80, seed: int = 2026) -> List[Dict]:
    """SIMULATED, labelled sample reports (half real, half fake), including hard and ambiguous cases. Used only for the
    report-verification metric; clearly labelled as simulated in the UI."""
    rnd = random.Random(seed)
    clip = lambda x: max(0.0, min(1.0, x))
    cases = []
    for i in range(n):
        real = i % 2 == 0
        if real:
            hard_real = rnd.random() < 0.18          # blurry / dark / few neighbours
            f = {"cnn_p": clip(rnd.gauss(0.55 if hard_real else 0.86, 0.2 if hard_real else 0.11)), "age_h": rnd.uniform(0, 30 if hard_real else 20),
                 "in_coverage": True, "duplicate": False, "nearby": max(0, int(rnd.gauss(0.4 if hard_real else 2.6, 1.2))),
                 "risk_level": rnd.choice(["Severe", "High", "High", "Moderate", "Moderate", "Low"] if hard_real else ["Severe", "High", "High", "Moderate"])}
        else:
            kind = rnd.choice(["old", "old_dup", "nonflood", "wrong_place", "convincing", "convincing", "stock"])
            f = {"cnn_p": clip(rnd.gauss(0.8, 0.12)), "age_h": rnd.uniform(0, 20), "in_coverage": True, "duplicate": False,
                 "nearby": max(0, int(rnd.gauss(0.5, 0.9))), "risk_level": rnd.choice(["Low", "Moderate", "High"])}
            if kind == "old":
                f["age_h"] = rnd.uniform(60, 500)
            elif kind == "old_dup":
                f["duplicate"] = True
            elif kind == "nonflood":
                f["cnn_p"] = clip(rnd.gauss(0.2, 0.15))
            elif kind == "wrong_place":
                f["in_coverage"], f["risk_level"] = False, None
            elif kind == "stock":
                f["cnn_p"] = clip(rnd.gauss(0.95, 0.04))
                f["nearby"] = 0
                f["risk_level"] = "Low"
            # "convincing": a good-looking photo with no neighbours at a calm place
        cases.append({"label": "real" if real else "fake", **f})
    return cases


def evaluate_reports() -> Dict:
    cases = labelled_set()
    cm = {r: {"verified": 0, "uncertain": 0, "rejected": 0} for r in ("real", "fake")}
    for c in cases:
        cm[c["label"]][verify_core(c)["verdict"]] += 1
    n = len(cases)
    correct = cm["real"]["verified"] + cm["fake"]["rejected"]
    decided = sum(cm[l][v] for l in cm for v in ("verified", "rejected"))
    return {"n": n, "confusion": cm, "accuracy_strict": round(correct / n, 3),
            "accuracy_decided": round(correct / decided, 3) if decided else None, "uncertain_share": round(1 - decided / n, 3),
            "fake_published_as_verified": cm["fake"]["verified"], "set": "simulated labelled sample set (seeded, 40 real / 40 fake incl. hard cases)"}


@router.get("/api/reports/evaluation")
def reports_eval():
    return evaluate_reports()


@router.get("/api/extent")
def extent():
    """Where flooding has been seen: citizen photos that were verified, or that staff checked with the image model and found flooded."""
    rows = db.q("select id,lat,lon,verdict,cnn_p_flood,cnn_verdict,created_at,description from reports "
                "where verdict='verified' or cnn_p_flood >= 0.5 order by created_at desc limit 500")
    return {"points": rows, "count": len(rows)}
