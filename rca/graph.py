"""
diagnose_alarm graph (docs/platform/langgraph_framework.md §3.2).

grounded (P1):
  load_alarm -> route_usecase -+-> fetch_chart --+
                               +-> load_kb ------+-> assemble (G1/G2, evidence, hash) -> cache? -> llm_explain
                               +-> load_context -+                                                  |
                                                         finalize <- (pass | attempts used) <- validate (G3) <-+
                                                                         (fail, retry) -> llm_explain
  unknown alarm name -> facts_only;  no chart -> finalize as NO EVIDENCE (no AI)

legacy (P0): load_alarm -> route_usecase -> fetch_chart -> legacy_explain -> finalize_legacy
  (today's BedrockVisionRCA prompt and output, for side-by-side comparison)
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from datetime import datetime, timezone
from typing import Optional

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from . import evidence as EV
from . import rules as RULES
from .charts import ChartFetcher
from .config import PROMPT_VERSION, Settings
from .db import ReadOnlyDB
from .llm import SYSTEM_PROMPT, BedrockLLM, build_prompt
from .state import CaseState
from .store import CardStore, evidence_hash
from .validate import validate

logger = logging.getLogger("rca.graph")

SAFETY = ["Follow lock out / tag out (LOTO) before working on the machine.",
          "Wear safety glasses and gloves; keep clear of moving parts."]

# Chart bytes stay out of the checkpoint (they can be MBs); keyed by sha256.
_CHART_BYTES: dict[str, bytes] = {}


def case_id_for(request: dict) -> str:
    if request.get("inferenceid") is not None:
        return f"inf-{int(request['inferenceid'])}"
    a = request.get("alarm") or {}
    if a.get("inferenceid"):
        return f"inf-{int(float(a['inferenceid']))}"
    key = json.dumps({k: a.get(k) for k in ("equipment_id", "alarmname", "anomalystarttimestamp", "anomalygraph")},
                     sort_keys=True, default=str)
    return "snap-" + hashlib.sha256(key.encode()).hexdigest()[:16]


def _timed(name):
    def deco(fn):
        def wrapper(state):
            t0 = time.time()
            try:
                out = fn(state) or {}
            except Exception as e:
                logger.exception("node %s failed", name)
                out = {"errors": [f"{name}: {type(e).__name__}: {str(e)[:300]}"]}
            out.setdefault("timings", [])
            out["timings"] = out["timings"] + [{"node": name, "seconds": round(time.time() - t0, 2)}]
            return out
        wrapper.__name__ = name
        return wrapper
    return deco


def build_graph(mode: str = "grounded", settings: Optional[Settings] = None, llm=None,
                db: Optional[ReadOnlyDB] = None, charts: Optional[ChartFetcher] = None,
                store: Optional[CardStore] = None, allow_draft_kb: bool = False,
                offline: bool = False, checkpointer=None, export_legacy: bool = True):
    """Compile the diagnose_alarm graph. offline=True skips DB context (snapshot rows, tests)."""
    s = settings or Settings()
    db = None if offline else (db or ReadOnlyDB(s))
    charts = charts or ChartFetcher(s)
    store = store or CardStore(s)
    _llm = {"obj": llm}

    def get_llm():
        if _llm["obj"] is None:
            _llm["obj"] = BedrockLLM(s)
        return _llm["obj"]

    # ── shared nodes ────────────────────────────────────────────────────────
    @_timed("load_alarm")
    def load_alarm(state: CaseState):
        alarm = EV.load_alarm(state["request"], db)
        alarm["equipment_id"] = (alarm.get("equipment_id") or alarm.get("equipmentid") or "").strip()
        alarm.setdefault("line_name", alarm.get("line"))
        return {"alarm": alarm, "attempts": 0}

    @_timed("route_usecase")
    def route_usecase(state: CaseState):
        if not state.get("alarm"):
            return {"usecase": {"code": None, "routed_by": "none"}}
        uc = EV.route(state["alarm"])
        return {"usecase": uc, "gates": {"route": bool(uc.get("code"))}}

    @_timed("fetch_chart")
    def fetch_chart(state: CaseState):
        c = charts.fetch(state["alarm"].get("anomalygraph"))
        if c.get("found"):
            _CHART_BYTES[c["sha256"]] = c.pop("bytes")
        return {"chart": c}

    # ── grounded nodes ──────────────────────────────────────────────────────
    @_timed("load_kb")
    def load_kb(state: CaseState):
        return {"kb": EV.load_kb(state["usecase"]["code"], state["alarm"], s, allow_draft_kb)}

    @_timed("load_context")
    def load_context(state: CaseState):
        return {"context": EV.load_context(state["alarm"], s, db)}

    @_timed("assemble")
    def assemble(state: CaseState):
        chart, kb, ctx = state.get("chart") or {}, state.get("kb") or {}, state.get("context") or {}
        ev = EV.build_evidence(state["alarm"], state["usecase"], chart, kb, ctx, settings=s)
        g1 = bool(chart.get("found"))
        g2 = bool(kb.get("causes")) and bool(kb.get("checking_steps"))
        hint = "NO EVIDENCE" if not g1 else ("KB-BACKED" if g2 else "CHART ONLY")
        model_id = getattr(_llm["obj"], "model_id", None) or s.model_id
        gates = dict(state.get("gates") or {}, g1_chart=g1, g2_kb=g2, badge_hint=hint,
                     g1_reason=None if g1 else chart.get("reason"))
        return {"evidence": ev, "gates": gates,
                "evidence_hash": evidence_hash(state["alarm"], chart, ev, model_id, "grounded")}

    @_timed("cache_check")
    def cache_check(state: CaseState):
        if not s.use_cache:
            return {"cached": False}
        old = store.get(state["case_id"])
        if old and old.get("evidence_hash") == state.get("evidence_hash"):
            return {"cached": True, "card": old, "badge": old.get("badge")}
        return {"cached": False}

    @_timed("llm_explain")
    def llm_explain(state: CaseState):
        fb = (state.get("validation") or {}).get("errors") if state.get("attempts") else None
        prompt = build_prompt(state["alarm"], state["usecase"], state["evidence"], state["gates"]["badge_hint"], fb)
        img = _CHART_BYTES.get((state.get("chart") or {}).get("sha256") or "")
        attempts = int(state.get("attempts") or 0) + 1   # counted even when the call fails, so retries end
        try:
            r = get_llm().complete(SYSTEM_PROMPT, prompt, img)
        except Exception as e:
            meta = {"error": f"{type(e).__name__}: {str(e)[:300]}"}
            return {"llm_raw": "", "attempts": attempts, "errors": [f"llm_explain: {meta['error']}"],
                    "llm": {"meta": meta, "calls": (state.get("llm") or {}).get("calls", []) + [meta]}}
        meta = {k: v for k, v in r.items() if k != "text"}
        return {"llm_raw": r["text"], "attempts": attempts,
                "llm": {"meta": meta, "calls": (state.get("llm") or {}).get("calls", []) + [meta]}}

    @_timed("validate")
    def validate_answer(state: CaseState):
        v = validate(state.get("llm_raw") or "", state["evidence"], state.get("kb") or {}, state["gates"]["badge_hint"])
        v["attempts"] = state.get("attempts")
        return {"validation": v}

    @_timed("finalize")
    def finalize(state: CaseState):
        card = _grounded_card(state, s)
        store.put(card)
        if export_legacy:
            card["legacy_file"] = str(store.export_legacy(card))
            store.put(card)
        return {"card": card, "badge": card["badge"]}

    @_timed("facts_only")
    def facts_only(state: CaseState):
        a = state.get("alarm") or {}
        card = {"case_id": state["case_id"], "badge": "FACTS ONLY", "created_utc": _now(), "alarm": a,
                "usecase": state.get("usecase"), "errors": state.get("errors") or [],
                "note": f"Alarm name '{a.get('alarmname')}' is not in kb/kb_manifest.yaml alarm_names: add the use case to the KB.",
                "rca": {"for_management_summary": f"{a.get('alarmname')} on {a.get('equipment_name') or a.get('equipment_id')}: "
                                                  "no knowledge base for this alarm type yet.",
                        "severity": "MEDIUM", "priority_score": 3, "confidence": "FACTS ONLY",
                        "what_to_do_now": [], "safety_reminders": SAFETY}}
        store.put(card)
        return {"card": card, "badge": "FACTS ONLY"}

    # ── legacy (P0) ─────────────────────────────────────────────────────────
    @_timed("legacy_explain")
    def legacy_explain(state: CaseState):
        from io import BytesIO

        from PIL import Image

        import machine_rca_pipeline as P

        cfg = P.Config()
        cfg.BEDROCK_MODEL_ID = s.model_id
        cfg.BEDROCK_PROFILE = s.bedrock_profile
        rca = P.BedrockVisionRCA(cfg)
        a, chart = state["alarm"], state.get("chart") or {}
        img = _CHART_BYTES.get(chart.get("sha256") or "")
        image = Image.open(BytesIO(img)).convert("RGB") if img else Image.new("RGB", (64, 64), "white")
        t0 = time.time()
        result = rca.analyse(image, a.get("equipment_name") or a.get("equipment_id"), a.get("anomalystarttimestamp"),
                             error_code=a.get("alarmname") or "", alarm_count=1, plant=a.get("plant_name") or "",
                             date=str(a.get("anomalystarttimestamp") or "")[:10], image_name=chart.get("name"),
                             model_id=s.model_id, max_tokens=s.max_tokens)
        return {"llm": {"meta": {"model_id": s.model_id, "seconds": round(time.time() - t0, 1), "prompt_version": "legacy"}},
                "card": {"rca": result}}

    @_timed("finalize_legacy")
    def finalize_legacy(state: CaseState):
        card = {"case_id": state["case_id"], "mode": "legacy", "badge": "LEGACY", "created_utc": _now(),
                "alarm": state.get("alarm"), "usecase": state.get("usecase"), "chart": state.get("chart"),
                "llm": state.get("llm"), "rca": (state.get("card") or {}).get("rca", {}),
                "timings": state.get("timings"), "errors": state.get("errors") or []}
        store.put(card | {"case_id": state["case_id"] + "-legacy"})
        return {"card": card, "badge": "LEGACY"}

    # ── wiring ──────────────────────────────────────────────────────────────
    g = StateGraph(CaseState)
    g.add_node("load_alarm", load_alarm)
    g.add_node("route_usecase", route_usecase)
    g.add_node("fetch_chart", fetch_chart)
    g.add_edge(START, "load_alarm")
    g.add_edge("load_alarm", "route_usecase")

    if mode == "legacy":
        g.add_node("legacy_explain", legacy_explain)
        g.add_node("finalize_legacy", finalize_legacy)
        g.add_edge("route_usecase", "fetch_chart")
        g.add_edge("fetch_chart", "legacy_explain")
        g.add_edge("legacy_explain", "finalize_legacy")
        g.add_edge("finalize_legacy", END)
    else:
        for name, fn in (("load_kb", load_kb), ("load_context", load_context), ("assemble", assemble),
                         ("cache_check", cache_check), ("llm_explain", llm_explain), ("validate", validate_answer),
                         ("finalize", finalize), ("facts_only", facts_only)):
            g.add_node(name, fn)
        g.add_conditional_edges("route_usecase",
                                lambda st: ["fetch_chart", "load_kb", "load_context"]
                                if (st.get("usecase") or {}).get("code") else ["facts_only"],
                                ["fetch_chart", "load_kb", "load_context", "facts_only"])
        g.add_edge(["fetch_chart", "load_kb", "load_context"], "assemble")
        g.add_edge("assemble", "cache_check")
        g.add_conditional_edges("cache_check",
                                lambda st: END if st.get("cached") else
                                ("finalize" if not (st.get("gates") or {}).get("g1_chart") else "llm_explain"),
                                ["finalize", "llm_explain", END])
        g.add_edge("llm_explain", "validate")
        g.add_conditional_edges("validate",
                                lambda st: "finalize" if ((st.get("validation") or {}).get("ok")
                                                          or int(st.get("attempts") or 0) >= s.max_llm_attempts)
                                else "llm_explain",
                                ["finalize", "llm_explain"])
        g.add_edge("finalize", END)
        g.add_edge("facts_only", END)

    return g.compile(checkpointer=checkpointer if checkpointer is not None else InMemorySaver())


def diagnose(graph, request: dict, mode: str = "grounded") -> dict:
    """Run one case. thread_id = case:<id> so a later resume (approvals, P4) finds the same state."""
    cid = case_id_for(request)
    out = graph.invoke({"case_id": cid, "mode": mode, "request": request, "errors": [], "timings": []},
                       config={"configurable": {"thread_id": f"case:{cid}"}})
    return out


# ── card building ───────────────────────────────────────────────────────────
def _now() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).strftime("%Y-%m-%dT%H:%M:%SZ")


def _dicts(items, text_key: str) -> list[dict]:
    """KB lists may hold plain strings (drafts) or dicts; return dicts."""
    out = []
    for i, x in enumerate(items or [], 1):
        if isinstance(x, dict):
            out.append(x)
        elif x not in (None, ""):
            out.append({text_key: str(x), "step": i})
    return out


def _steps(kb: dict, first: list[int]) -> list[dict]:
    steps = _dicts(kb.get("checking_steps"), "action")
    order = {n: i for i, n in enumerate(first)}
    steps.sort(key=lambda x: (order.get(int(x.get("step", 0) or 0), 999), int(x.get("step", 0) or 0)))
    return [{"step": i + 1, "kb_step": x.get("step"), "action": x.get("action", ""), "tool": x.get("tool", ""),
             "time_minutes": x.get("time_minutes", 0), "what_it_means": x.get("what_it_means", "")}
            for i, x in enumerate(steps)]


def _grounded_card(state: CaseState, s: Settings) -> dict:
    a, uc, kb = state.get("alarm") or {}, state.get("usecase") or {}, state.get("kb") or {}
    gates, ctx = state.get("gates") or {}, state.get("context") or {}
    v = state.get("validation") or {}
    hint = gates.get("badge_hint", "NO EVIDENCE")
    ans = v.get("answer") if v.get("ok") else None

    if hint == "NO EVIDENCE":
        badge = "NO EVIDENCE"
    elif not v.get("ok"):
        badge = "NEEDS REVIEW"
    else:
        badge = hint

    cause = None
    if ans and isinstance(ans.get("cause_id"), int):
        cause = next((c for c in kb.get("causes") or [] if str(c.get("id")) == str(ans["cause_id"])), None)

    alts = []
    if ans:
        by_id = {str(c.get("id")): c for c in kb.get("causes") or []}
        alts = [by_id[str(i)] for i in (ans.get("alternative_cause_ids") or [])[:2] if str(i) in by_id]

    summary = EV.context_summary(ctx)
    matches = ((ans or {}).get("chart_observations") or {}).get("matches_alarm_rule")
    r = RULES.evaluate(a, summary, badge, cause, s, chart_matches_rule=matches)
    machine = a.get("equipment_name") or a.get("equipment_id")
    name = uc.get("display_name") or a.get("alarmname")

    if ans:
        text = {k: ans.get(k) for k in ("for_management_summary", "what_happened", "why_alarm_raised", "what_went_wrong",
                                         "chart_explanation", "what_happens_if_not_fixed", "cross_alarm_note", "failure_mode")}
        obs = ans.get("chart_observations") or {}
        visual = [x for x in (obs.get("what_is_plotted"), obs.get("abnormal_part"), obs.get("when")) if x]
        first = ans.get("recommended_steps") or []
    else:
        why = {"NO EVIDENCE": f"The chart for this alarm could not be found ({gates.get('g1_reason') or 'missing'}), "
                              "so no AI analysis was done.",
               "NEEDS REVIEW": "The AI answer did not pass the evidence checks, so it is not shown. "
                               "Use the checks below and the alarm details."}.get(badge, "")
        text = {"for_management_summary": f"{name} alarm on {machine}. {why}",
                "what_happened": f"The monitoring system raised '{a.get('alarmname')}' from {a.get('anomalystarttimestamp')} "
                                 f"to {a.get('anomalyendtimestamp')}.",
                "why_alarm_raised": kb.get("alarm_trigger") or "The alarm rule of this use case was met.",
                "what_went_wrong": why,
                "chart_explanation": kb.get("how_to_read_the_chart") or "",
                "what_happens_if_not_fixed": kb.get("risk_if_ignored") or "",
                "cross_alarm_note": "", "failure_mode": name}
        visual, first = [], []

    rca = dict(text)
    rca.update({
        "how_model_detected": kb.get("how_it_works") or "",
        "visual_evidence": visual,
        "what_to_do_now": _steps(kb, first),
        "preventive_maintenance": [{"task": p.get("task", ""), "frequency": p.get("frequency", "")}
                                   for p in _dicts(kb.get("preventive_maintenance"), "task")],
        "safety_reminders": SAFETY,
        "severity": r["severity"], "priority_score": r["priority_score"],
        "estimated_downtime_hours": r["downtime_hours"],
        "urgency_reasons": r["reasons"],
        "confidence": badge,
        "likely_cause": ({"label": "Likely cause (unverified - confirm on the machine)", "kb_cause_id": cause.get("id"),
                          "cause": cause.get("cause"), "how_to_verify": cause.get("how_to_verify"),
                          "how_to_fix": cause.get("how_to_fix"), "basis": cause.get("basis")} if cause else
                         ({"label": "No chart for this alarm, so no AI analysis", "kb_cause_id": None,
                           "cause": "Use the checks below"} if badge == "NO EVIDENCE" else
                          {"label": "No KB cause list for this alarm type yet", "kb_cause_id": None,
                           "cause": "Use the checks below; add causes to the KB for this use case"})),
        "alternative_causes": [{"kb_cause_id": c.get("id"), "cause": c.get("cause"), "how_to_verify": c.get("how_to_verify")}
                               for c in alts],
        "kb_source": kb.get("source", "none"), "kb_status": kb.get("status", "none"),
        "usecase": name, "usecase_id": uc.get("code"), "model_algorithm": kb.get("model_algorithm", ""),
        "machine_type": kb.get("machine_type", ""), "cluster_id": kb.get("cluster_id", ""),
        "standards_referenced": kb.get("standards") or [], "masters_used": kb.get("masters_used") or {},
        "correlated_alarms": [{"category": x.get("category"), "name": x.get("alarm_name"), "status": x.get("status"),
                               "start": x.get("start_ts")} for x in (ctx.get("cross_alarms") or [])[:15]],
    })
    llm = state.get("llm") or {}
    return {
        "case_id": state["case_id"], "mode": "grounded", "badge": badge, "created_utc": _now(),
        "evidence_hash": state.get("evidence_hash"), "prompt_version": PROMPT_VERSION, "rules_version": r["rules_version"],
        "alarm": a, "usecase": uc, "chart": state.get("chart"), "gates": gates,
        "rules": r, "context_summary": summary,
        "evidence": [{"id": e["id"], "kind": e["kind"], "text": e["text"][:600]} for e in state.get("evidence") or []],
        "ai": {"answer": v.get("answer"), "validation_ok": v.get("ok"), "validation_errors": v.get("errors"),
               "attempts": state.get("attempts"), "calls": llm.get("calls", [])},
        "rca": rca, "timings": state.get("timings"), "errors": state.get("errors") or [],
    }
