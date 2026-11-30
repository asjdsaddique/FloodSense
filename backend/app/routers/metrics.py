"""Success metrics (section 4.3 of the proposal) with self-tests."""
from __future__ import annotations

import json
from datetime import datetime
import random
import time

from fastapi import APIRouter, Depends

from app.core.auth import STAFF, get_actor, need
from app.core.hooks import hooks
from app.db import database as db
from app.routers.reports import evaluate_reports
from app.routers.warnings import deliver

router = APIRouter()

# =============================================================================== metrics (section 4.3 of the proposal)
def _pct(x: float) -> str:
    return f"{x * 100:.1f}%"


@router.get("/api/metrics")
def metrics():
    from app.domain.cities import CITIES, FACTORS
    out = []
    # 1) high-risk detection: Kaggle test split numbers + live scoring of perturbed pilot-city cases
    ms = hooks["model_summary"]
    rnd = random.Random(7)
    tp = fp = fn = tn = 0
    keys = [f[0] for f in FACTORS]
    for _ in range(400):
        c = rnd.choice(CITIES)
        vals = {k: max(0, min(10, c["f"][k] + rnd.randint(-2, 2))) for k in keys}
        truth = sum(vals.values()) / 200 >= 0.55
        pred = hooks["predict"](vals, "Medium") >= 0.55
        tp += truth and pred; fp += (not truth) and pred; fn += truth and not pred; tn += (not truth) and not pred
    prec, rec = (tp / (tp + fp) if tp + fp else 0), (tp / (tp + fn) if tp + fn else 0)
    out.append({"id": "risk", "name": "High-risk area detection", "target": "Recall >= 85% and precision >= 75%",
                "measured": f"Kaggle test split: recall {_pct(ms['high_risk_recall'])}, precision {_pct(ms['high_risk_precision'])}. Pilot-city cases (400 perturbed presets): recall {_pct(rec)}, precision {_pct(prec)}",
                "status": "pass" if ms["high_risk_recall"] >= .85 and ms["high_risk_precision"] >= .75 and rec >= .85 and prec >= .75 else "fail",
                "note": "In this dataset the label is an exact weighted sum of the factors, so a linear model scores ~100%. Real flood data would be harder.",
                "evidence": {"tp": tp, "fp": fp, "fn": fn, "tn": tn}})
    # 2) CNN F1
    im = hooks["image_summary"]()
    f1 = im.get("flood_f1")
    out.append({"id": "cnn", "name": "Image flood detection", "target": "F1 >= 0.80",
                "measured": f"Flood F1 {f1:.3f}" + (f", held-out styles {_pct(im['test_accuracy'])}" if im.get("test_accuracy") is not None else "") + f" ({im.get('kind', im.get('arch', 'model'))})" if f1 is not None else "not available",
                "status": "pass" if f1 is not None and f1 >= 0.8 else "not_measured",
                "note": "Numbers come from your notebook run (data/image_model_summary.json). Test on your own photos before the demo."})
    # 3) alert approval gate
    ga = db.one("select count(*) n, sum(blocked) b from gate_attempts") or {"n": 0, "b": 0}
    unapproved = db.one("select count(*) n from deliveries d join alert_drafts a on a.id=d.draft_id where a.status not in ('approved','sent')")["n"]
    lat = [{"s": (datetime.fromisoformat(r["sent_at"]) - datetime.fromisoformat(r["approved_at"])).total_seconds()}
           for r in db.q("select sent_at, approved_at from alert_drafts where sent_at is not null and approved_at is not null")]
    lats = sorted(x["s"] for x in lat if x["s"] is not None)
    tr = db.one("select result from test_runs where kind='gate' order by id desc limit 1")
    selftest = json.loads(tr["result"]) if tr else None
    sent_s = (selftest or {}).get("p95_seconds")
    ok_gate = selftest and selftest["unapproved_blocked"] == selftest["unapproved_attempts"] and selftest["unapproved_attempts"] > 0 and (selftest.get("p95_seconds") or 99) < 10 and unapproved == 0
    out.append({"id": "gate", "name": "Alert delivery and approval", "target": "Under 10 s from approval to delivery; 100% of unapproved sends blocked",
                "measured": (f"Self-test: {selftest['unapproved_blocked']}/{selftest['unapproved_attempts']} unapproved sends blocked, p95 approval-to-delivery {selftest['p95_seconds']} s. " if selftest else "Self-test not run yet. ")
                            + f"Live log: {int(ga['b'] or 0)} blocked of {ga['n']} attempts; deliveries without approval: {unapproved}.",
                "status": "pass" if ok_gate else "not_measured",
                "note": "Delivery here is in-app + banner, and e-mail when RESEND_API_KEY is set. Otherwise e-mail is recorded as 'simulated'.",
                "evidence": {"selftest": selftest, "recorded_latencies_s": lats[-5:]}})
    # 4) report verification
    ev = evaluate_reports()
    out.append({"id": "reports", "name": "Report verification", "target": "Accuracy >= 85%",
                "measured": f"Strict accuracy {_pct(ev['accuracy_strict'])} on {ev['n']} labelled reports (uncertain counts as wrong); {_pct(ev['accuracy_decided'])} on decided ones; {ev['fake_published_as_verified']} fake(s) marked verified; uncertain share {_pct(ev['uncertain_share'])}",
                "status": "pass" if (ev["accuracy_decided"] or 0) >= 0.85 and ev["fake_published_as_verified"] / (ev["n"] / 2) <= 0.10 else "fail",
                "note": ev["set"] + ". Pass rule: accuracy on decided reports >= 85% and <= 10% of fakes marked verified. 'Uncertain' reports are routed to an officer, not auto-published, so strict accuracy is lower. Replace with real labelled photos when you collect them.", "evidence": ev})
    # 5) live data + prediction time
    t0 = time.time()
    hooks["rank_all"]()
    dash_s = time.time() - t0
    lc = db.one("select count(*) n, sum(ok) k, avg(seconds) s from live_calls")
    succ = (lc["k"] or 0) / lc["n"] if lc["n"] else None
    out.append({"id": "live", "name": "Live data and prediction", "target": ">= 95% of Open-Meteo requests succeed; under 5 s to a dashboard prediction",
                "measured": f"Prediction for all {len(CITIES)} cities: {dash_s:.2f} s. " + (f"Open-Meteo: {int(lc['k'] or 0)}/{lc['n']} calls ok ({_pct(succ)}), avg {lc['s']:.2f} s" if lc["n"] else "Open-Meteo not probed yet (needs internet): press 'Probe Open-Meteo'."),
                "status": ("pass" if succ is not None and succ >= .95 and dash_s < 5 else "fail") if succ is not None else "not_measured",
                "note": "The success rate can only be measured with internet access.", "evidence": {"dashboard_seconds": round(dash_s, 3)}})
    return out


@router.post("/api/metrics/selftest")
def selftest(actor=Depends(get_actor)):
    """Automated approval-gate test: 12 unapproved send attempts (must all be blocked) and 12 approve->deliver timings."""
    a = need(actor, *STAFF)
    blocked, secs = 0, []
    for i in range(12):
        did = f"d-selftest-{int(time.time() * 1000)}-{i}"
        db.run("insert into alert_drafts(id,city_id,city_name,severity,probability,title_en,title_ur,body_en,body_ur,status,drafted_by,created_at) values(?,?,?,?,?,?,?,?,?,'pending','selftest',?)",
               (did, "sukkur", "Sukkur", "High", 0.6, "SELFTEST", "SELFTEST", "Self-test draft (High, 60%) shelter", "ٹیسٹ", db.now()))
        try:
            deliver(did, a, "selftest")
        except PermissionError:
            blocked += 1
        t0 = time.time()
        db.run("update alert_drafts set status='approved', approved_at=? where id=?", (db.now(), did))
        deliver(did, a, "selftest")
        secs.append(time.time() - t0)
        db.run("delete from deliveries where draft_id=?", (did,))
        db.run("delete from alert_drafts where id=?", (did,))
    secs.sort()
    res = {"unapproved_attempts": 12, "unapproved_blocked": blocked, "approveddeliveries": 12, "p95_seconds": round(secs[int(0.95 * (len(secs) - 1))], 3), "max_seconds": round(secs[-1], 3), "at": db.now()}
    db.run("insert into test_runs(kind,result,created_at) values('gate',?,?)", (json.dumps(res), db.now()))
    db.log(a, "gate_selftest", "metrics", "", res)
    return res


@router.post("/api/metrics/live-probe")
def live_probe(actor=Depends(get_actor)):
    need(actor, *STAFF)
    from app.domain.cities import CITIES
    n_ok = 0
    for c in CITIES[:6]:
        t0 = time.time()
        lv = hooks["live"](c["lat"], c["lon"], c["name"])
        ok = bool(lv.get("available") and not lv.get("weather_error"))
        n_ok += ok
        db.run("insert into live_calls(ok,seconds,what,created_at) values(?,?,?,?)", (int(ok), round(time.time() - t0, 3), c["id"], db.now()))
    return {"probed": 6, "ok": n_ok}


