"""Agent team (F2): Monitor -> Assess -> Warning (draft EN + UR) -> Verify (rules) -> Submit to the approval gate.

Built as a LangGraph StateGraph. If langgraph is not installed the same nodes run in sequence, so the app still works.
Alert text always comes from structured fields and fixed templates. An LLM (optional, ANTHROPIC_API_KEY) may only
rephrase the English text; the Verify agent rejects any rewrite that drops the city, the level, the percentage or the
safety instruction, and falls back to the template. NOTHING is sent by an agent: it only creates a `pending` draft.
"""
from __future__ import annotations

import json
import os
import re
import urllib.request
from typing import Callable, Dict, List, Optional, TypedDict

try:  # LangGraph is the orchestrator in production
    from langgraph.graph import END, StateGraph
    HAVE_LANGGRAPH = True
except Exception:  # pragma: no cover
    HAVE_LANGGRAPH = False

LEVEL_ORDER = {"Low": 0, "Moderate": 1, "High": 2, "Severe": 3}
URDU_LEVEL = {"Low": "کم", "Moderate": "درمیانہ", "High": "زیادہ", "Severe": "شدید"}
URDU_RE = re.compile(r"[\u0600-\u06FF]")


class AgentState(TypedDict, total=False):
    city: Dict            # {id, name}
    risk: Dict            # {probability, level}
    live: Optional[Dict]  # {rain_mm_24h, river_trend} when available
    impact_h: Optional[float]
    min_level: str
    use_llm: bool
    # outputs
    warranted: bool
    severity: str
    draft: Dict
    checks: List[Dict]
    passed: bool
    trace: List[Dict]


# ---- nodes -------------------------------------------------------------------
def _t(state: AgentState, agent: str, action: str, detail: Dict) -> None:
    state.setdefault("trace", []).append({"agent": agent, "action": action, "detail": detail})


def monitor(state: AgentState) -> AgentState:
    r = state["risk"]
    live = state.get("live") or {}
    _t(state, "Monitor", "read_risk", {"city": state["city"]["name"], "probability": round(r["probability"], 3), "level": r["level"],
                                        "live_rain_mm": live.get("rain_mm_24h")})
    return state


def assess(state: AgentState) -> AgentState:
    level = state["risk"]["level"]
    sev = level
    live = state.get("live") or {}
    # heavy forecast rain escalates one step (never de-escalates)
    if (live.get("rain_mm_24h") or 0) >= 60 and level in ("Moderate", "High"):
        sev = "High" if level == "Moderate" else "Severe"
    state["severity"] = sev
    state["warranted"] = LEVEL_ORDER[sev] >= LEVEL_ORDER[state.get("min_level", "High")]
    _t(state, "Monitor", "assess", {"severity": sev, "warranted": state["warranted"], "min_level": state.get("min_level", "High")})
    return state


def _hm_en(h: float) -> str:
    m = max(1, int(round(h * 60)))
    return f"{m // 60} h {m % 60} min" if m >= 60 else f"{m} min"


def _hm_ur(h: float) -> str:
    m = max(1, int(round(h * 60)))
    return f"{m // 60} گھنٹے {m % 60} منٹ" if m >= 60 else f"{m} منٹ"


ACTION_EN = {
    "Moderate": "Stay alert, follow PMD and NDMA updates and keep your emergency kit ready.",
    "High": "Prepare to evacuate: pack documents, medicines and water, and know your nearest shelter.",
    "Severe": "Move to a safe shelter now and follow instructions from the authorities. Rescue 1122.",
}
ACTION_UR = {
    "Moderate": "چوکنا رہیں، پی ایم ڈی اور این ڈی ایم اے کے اعلانات پر نظر رکھیں اور ہنگامی کٹ تیار رکھیں۔",
    "High": "انخلا کے لیے تیار رہیں: دستاویزات، ادویات اور پانی ساتھ رکھیں اور قریبی پناہ گاہ کا پتا رکھیں۔",
    "Severe": "فوراً محفوظ پناہ گاہ کی طرف منتقل ہوں اور حکام کی ہدایات پر عمل کریں۔ ریسکیو 1122۔",
}


def warning(state: AgentState) -> AgentState:
    sev, city = state["severity"], state["city"]["name"]
    pct = int(round(state["risk"]["probability"] * 100))
    impact = state.get("impact_h")
    en_body = f"Flood risk in {city} is {sev.upper()} ({pct}%). "
    ur_body = f"{city} میں سیلاب کا خطرہ {URDU_LEVEL[sev]} ہے ({pct}٪)۔ "
    if impact is not None:
        en_body += f"Water could reach low-lying areas in about {_hm_en(impact)}. "
        ur_body += f"نشیبی علاقوں میں تقریباً {_hm_ur(impact)} میں پانی پہنچ سکتا ہے۔ "
    en_body += ACTION_EN[sev]
    ur_body += ACTION_UR[sev]
    draft = {
        "city_id": state["city"]["id"], "city_name": city, "severity": sev, "probability": round(state["risk"]["probability"], 4),
        "title_en": f"{sev} flood risk: {city}", "title_ur": f"{city}: سیلاب کا خطرہ {URDU_LEVEL[sev]}",
        "body_en": en_body, "body_ur": ur_body, "wording": "template",
    }
    if state.get("use_llm") and os.environ.get("ANTHROPIC_API_KEY"):
        polished = _llm_polish(en_body)
        if polished:
            draft["body_en_template"] = en_body
            draft["body_en"] = polished
            draft["wording"] = "llm+template"
    state["draft"] = draft
    _t(state, "Warning", "draft_bilingual", {"wording": draft["wording"], "chars_en": len(draft["body_en"]), "chars_ur": len(draft["body_ur"])})
    return state


def _llm_polish(text: str) -> Optional[str]:
    """Optional: ask an LLM only to improve readability. The Verify agent decides if the result is acceptable."""
    try:
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=json.dumps({"model": os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-6"), "max_tokens": 300,
                             "messages": [{"role": "user", "content":
                                           "Rewrite this flood alert in plain, calm English for the public. Keep every number, the city name, "
                                           "the risk level word and the safety instruction. Max 3 sentences. Output only the alert text.\n\n" + text}]}).encode(),
            headers={"content-type": "application/json", "x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"})
        with urllib.request.urlopen(req, timeout=12) as r:
            return json.loads(r.read())["content"][0]["text"].strip()
    except Exception:
        return None


def verify(state: AgentState) -> AgentState:
    d = state["draft"]
    checks: List[Dict] = []

    def chk(name: str, ok: bool, why: str = "") -> None:
        checks.append({"rule": name, "ok": bool(ok), "detail": why})

    pct = str(int(round(d["probability"] * 100)))
    chk("English names the city", d["city_name"].lower() in d["body_en"].lower())
    chk("English names the risk level", d["severity"].lower() in d["body_en"].lower())
    chk("English states the percentage", pct in d["body_en"])
    chk("Urdu text is Urdu script", len(URDU_RE.findall(d["body_ur"])) > 20)
    chk("Urdu states the percentage", pct in d["body_ur"])
    chk("No unfilled placeholders", "{" not in d["body_en"] + d["body_ur"] and "}" not in d["body_en"] + d["body_ur"])
    chk("Short enough for SMS/email preview (<= 480 chars)", len(d["body_en"]) <= 480 and len(d["body_ur"]) <= 480)
    chk("Contains a safety action", any(w in d["body_en"].lower() for w in ("evacuate", "shelter", "emergency kit", "alert")))
    chk("Does not claim to replace official warnings", "guaranteed" not in d["body_en"].lower() and "will flood" not in d["body_en"].lower())
    if not all(c["ok"] for c in checks) and d.get("wording") == "llm+template":   # LLM text rejected -> template wins
        d["body_en"], d["wording"] = d.pop("body_en_template"), "template (llm rejected)"
        checks = []
        state["draft"] = d
        return verify(state)
    state["checks"], state["passed"] = checks, all(c["ok"] for c in checks)
    _t(state, "Verify", "rule_check", {"passed": state["passed"], "failed": [c["rule"] for c in checks if not c["ok"]]})
    return state


def submit(state: AgentState) -> AgentState:
    _t(state, "Planner", "queue_for_approval", {"status": "pending", "note": "Held at the approval gate. Nothing is sent until an officer approves."})
    return state


# ---- graph -------------------------------------------------------------------
def _build():
    g = StateGraph(AgentState)
    for n, f in (("monitor", monitor), ("assess", assess), ("warning", warning), ("verify", verify), ("submit", submit)):
        g.add_node(n, f)
    g.set_entry_point("monitor")
    g.add_edge("monitor", "assess")
    g.add_conditional_edges("assess", lambda s: "warning" if s.get("warranted") else "stop", {"warning": "warning", "stop": END})
    g.add_edge("warning", "verify")
    g.add_conditional_edges("verify", lambda s: "submit" if s.get("passed") else "stop", {"submit": "submit", "stop": END})
    g.add_edge("submit", END)
    return g.compile()


_GRAPH = _build() if HAVE_LANGGRAPH else None


def run_agents(city: Dict, risk: Dict, live: Optional[Dict] = None, impact_h: Optional[float] = None,
               min_level: str = "High", use_llm: bool = False) -> AgentState:
    state: AgentState = {"city": city, "risk": risk, "live": live, "impact_h": impact_h, "min_level": min_level, "use_llm": use_llm, "trace": []}
    if _GRAPH is not None:
        out = _GRAPH.invoke(state)
    else:  # sequential fallback with the same routing
        out = monitor(state)
        out = assess(out)
        if out.get("warranted"):
            out = verify(warning(out))
            if out.get("passed"):
                out = submit(out)
    out["engine"] = "langgraph" if HAVE_LANGGRAPH else "sequential"
    return out
