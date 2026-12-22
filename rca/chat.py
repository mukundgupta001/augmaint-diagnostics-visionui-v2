"""
Diagnostics Assistant (chat bot) on LangGraph.

    route  ->  answer (Bedrock Converse + read-only tools)  ->  check  -+-> done
      |                                                     ^          |
      |                                                     +- retry --+  (Haiku answer -> redo with Sonnet;
      |                                                                     Sonnet -> one retry with feedback)
Model rule (kb/chat_routing.yaml): reports / RCA = Opus 5.5 (inside the jobs started by tools),
normal chat = Sonnet 5.5, very basic = Haiku 5.5. Routing = regex rules, else a tiny Haiku rating.
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import timedelta
from functools import lru_cache
from typing import Optional, TypedDict

import yaml
from langgraph.graph import END, START, StateGraph

from . import service as SV
from . import usage as US
from .chat_store import ChatStore, LimitError
from .config import ROOT

logger = logging.getLogger("rca.chat")


@lru_cache(maxsize=1)
def cfg() -> dict:
    return yaml.safe_load((ROOT / "kb" / "chat_routing.yaml").read_text(encoding="utf-8")) or {}


def _client():
    import boto3
    from botocore.config import Config as BotoConfig
    s = SV.settings()
    sess = boto3.Session(profile_name=s.bedrock_profile, region_name=s.region) if s.bedrock_profile \
        else boto3.Session(region_name=s.region)
    return sess.client("bedrock-runtime", config=BotoConfig(read_timeout=120, retries={"max_attempts": 3}))


_CLIENT = {"c": None}


def client():
    if _CLIENT["c"] is None:
        _CLIENT["c"] = _client()
    return _CLIENT["c"]


# ─────────────────────────────────────────────────────────────────────────────
# 1. Routing
# ─────────────────────────────────────────────────────────────────────────────
RATER_PROMPT = """Rate how hard this question to a factory maintenance assistant is. Reply with JSON only:
{"level": "basic" | "normal" | "needs_report" | "off_topic", "confidence": 0.0-1.0}
basic = greeting, thanks, help with the screen, meaning of a word or code, a simple count or list lookup.
normal = needs reasoning: causes, why, what to check, comparisons, explaining a chart or an alarm.
needs_report = asks to generate a report or run a new diagnosis.
off_topic = has nothing to do with this plant, its machines, alarms, maintenance, the knowledge base or how to use this app
(for example HR or promotions, sports, news, jokes, general knowledge, personal questions, coding help)."""

OFF_TOPIC_ANSWER = ("I can only help with this plant's maintenance data: alarms, RCA cards, machines and parameters, the "
                    "knowledge base, and how to use this screen. I can't help with that question.\n\n"
                    "You could ask, for example: \"How many alarms are open on this machine?\" or \"Why did this alarm trigger?\"")


def route(text: str, user: Optional[str] = None) -> dict:
    R = cfg()["routing"]
    t = text.strip()
    for kind, key in (("needs_report", "report_patterns"), ("basic", "basic_patterns"), ("normal", "sonnet_patterns")):
        for p in R.get(key) or []:
            if re.search(p, t, re.I):
                return {"level": kind, "by": "rule", "rule": p}
    try:
        rater = cfg()["models"].get("rater") or cfg()["models"]["basic"]
        t0 = time.time()
        r = client().converse(modelId=rater, system=[{"text": RATER_PROMPT}],
                              messages=[{"role": "user", "content": [{"text": t[:1500]}]}],
                              inferenceConfig={"maxTokens": int(cfg()["models"]["max_tokens"]["rater"])})
        _rec("rater", rater, r.get("usage"), user, time.time() - t0)
        raw = "".join(b.get("text", "") for b in r["output"]["message"]["content"])
        j = json.loads(raw[raw.find("{"): raw.rfind("}") + 1])
        lvl, conf = j.get("level", "normal"), float(j.get("confidence", 0))
        if lvl == "off_topic":
            # sure it is off-topic: fixed reply, no model call. Unsure: Haiku (with the check as safety net), never Sonnet.
            lvl = "off_topic" if conf >= float(R.get("off_topic_min_confidence", 0.7)) else "basic"
        elif lvl == "basic" and conf < float(R.get("rater_min_confidence", 0.8)):
            lvl = "normal"
        return {"level": lvl, "by": "haiku_rater", "confidence": conf}
    except Exception as e:  # rater down -> go up, not down
        return {"level": "normal", "by": "fallback", "error": str(e)[:120]}


def _rec(feature: str, model: str, usage: Optional[dict], user: Optional[str], seconds: float, ref: Optional[str] = None) -> dict:
    try:
        return US.record(feature, model, usage or {}, user=user, seconds=round(seconds, 2), ref=ref, settings=SV.settings())
    except Exception:  # the ledger must never break a chat answer
        logger.exception("usage record failed")
        return {"usd": 0.0}


def model_for(level: str) -> str:
    M = cfg()["models"]
    return M["chat"] if level == "normal" else M["basic"]   # needs_report: Haiku only starts the Opus job


# ─────────────────────────────────────────────────────────────────────────────
# 2. Tools (all read-only, except start_* which start Opus jobs)
# ─────────────────────────────────────────────────────────────────────────────
def _resolve_machine(name: Optional[str]) -> Optional[dict]:
    if not name:
        return None
    import masters_context as mc
    e = mc.equipment(name)
    if not e:
        key = re.sub(r"[-_ ]", "", name).upper()
        for r in mc._read_csv("equipment"):
            if re.sub(r"[-_ ]", "", r.get("equipment_name") or "").upper() == key:
                e = r
                break
    return e or None


def _norm_name(s) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(s or "").upper())


def _shops() -> list[dict]:
    try:
        return SV.filters(None).get("shops") or []
    except Exception:
        return []


def _ctx_shop(ctx: dict, args: dict) -> int:
    """Shop id in the masters. Inside the Augmaint shell the shell's shop id can differ from ours (dev / UAT have their
    own ids), so a shop NAME from the screen wins when it matches a shop in the masters."""
    if args.get("shop_id"):
        return int(args["shop_id"])
    name = _norm_name(ctx.get("shop_name"))
    if name:
        hit = next((s for s in _shops() if _norm_name(s.get("shop_name")) == name), None)
        if hit:
            return int(hit["shop_id"])
    return int(ctx.get("shop_id") or 7)


def _shop_label(ctx: dict, args: dict) -> str:
    sid = _ctx_shop(ctx, args)
    hit = next((s for s in _shops() if str(s.get("shop_id")) == str(sid)), None)
    return (hit or {}).get("shop_name") or ctx.get("shop_name") or "your shop"


_IST = timedelta(hours=5, minutes=30)


def _ist(dt) -> str:
    """'18 Dec, 9:54 pm' in plant time (IST)."""
    t = dt + _IST
    return f"{t.day} {t:%b}, {t:%I:%M %p}".replace(" 0", " ").replace("AM", "am").replace("PM", "pm")


def _span_words(days: int) -> str:
    return "the last 24 hours" if days == 1 else f"the last {days} days"


def t_list_alarms(args: dict, ctx: dict, user: str) -> dict:
    from datetime import datetime, timedelta, timezone
    days = max(1, min(int(args.get("days") or 1), 90))
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    f, t = (now - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S"), now.strftime("%Y-%m-%d %H:%M:%S")
    eq = _resolve_machine(args.get("machine") or ctx.get("machine"))
    eps = SV.episodes(_ctx_shop(ctx, args), f, t, bool(args.get("include_closed")), args.get("line"),
                      eq["equipment_id"] if eq else None)
    if args.get("alarm_type"):
        eps = [e for e in eps if args["alarm_type"].lower() in e["alarmname"].lower()]
    by_type, by_machine, open_n = {}, {}, 0
    for e in eps:
        by_type[e["alarmname"]] = by_type.get(e["alarmname"], 0) + 1
        by_machine[e.get("equipment_name") or e["equipment_id"]] = by_machine.get(e.get("equipment_name") or e["equipment_id"], 0) + 1
        open_n += e.get("status") == "OPEN"
    sample = []
    for e in eps[:25]:
        c = SV.card_for(e.get("inferenceid"))
        sample.append({"inferenceid": e.get("inferenceid"), "machine": e.get("equipment_name"), "alarm": e["alarmname"],
                       "start_utc": e.get("anomalystarttimestamp"), "status": e.get("status"),
                       "severity": ((c or {}).get("rca") or {}).get("severity") or "not diagnosed yet"})
    shop = _shop_label(ctx, args)
    span = _span_words(days)
    return {"source": f"Alarms in {shop}, {span}",
            "shop": shop, "period": span, "hours": days * 24, "days": days,
            "from_ist": _ist(now - timedelta(days=days)), "to_ist": _ist(now), "time_zone": "IST (plant time)",
            "alarms_total": len(eps), "open": open_n, "by_type": by_type,
            "by_machine_top10": dict(sorted(by_machine.items(), key=lambda kv: -kv[1])[:10]), "latest": sample}


def t_get_rca_card(args: dict, ctx: dict, user: str) -> dict:
    iid = args.get("inferenceid") or ctx.get("inferenceid")
    from .naming import present_card
    c = present_card(SV.card_for(iid))
    if not c:
        return {"source": "RCA card", "found": False,
                "note": "No RCA card yet for this alarm. Offer to run the diagnosis with start_rca."}
    r, a = c["rca"], c["alarm"]
    ans = (c.get("ai") or {}).get("answer") or {}
    return {"source": f"RCA card for {a.get('equipment_name') or 'this alarm'}", "found": True, "badge": c["badge"], "kb_status": r.get("kb_status"),
            "machine": a.get("equipment_name"), "alarm": a.get("alarmname"), "start_utc": a.get("anomalystarttimestamp"),
            "end_utc": a.get("anomalyendtimestamp"), "value": a.get("anomalyvalue"),
            "severity": r.get("severity"), "priority": r.get("priority_score"), "urgency_reasons": r.get("urgency_reasons"),
            "likely_cause_unverified": r.get("likely_cause"), "alternative_causes": r.get("alternative_causes"),
            "what_happened": r.get("what_happened"), "why_alarm_raised": r.get("why_alarm_raised"),
            "what_went_wrong": r.get("what_went_wrong"), "chart_explanation": r.get("chart_explanation"),
            "chart_observations": ans.get("chart_observations"), "cross_alarm_note": r.get("cross_alarm_note"),
            "checks": [{"step": s["step"], "action": s["action"], "tool": s.get("tool"), "minutes": s.get("time_minutes")}
                       for s in (r.get("what_to_do_now") or [])[:10]],
            "preventive_maintenance": r.get("preventive_maintenance"), "context": c.get("context_summary"),
            "alarm_rule": next((e["text"] for e in c.get("evidence", []) if e["id"] == "E-KB-RULE"), None),
            "history": next((e["text"] for e in c.get("evidence", []) if e["id"] == "E-HIST"), None)}


def t_machine_info(args: dict, ctx: dict, user: str) -> dict:
    import masters_context as mc
    eq = _resolve_machine(args.get("machine") or ctx.get("machine"))
    if not eq:
        return {"source": "Machine master", "found": False}
    m = mc.for_alarm(eq["equipment_id"], args.get("usecase_code") or "", args.get("subsystems") or [])
    return {"source": f"Machine masters for {eq.get('equipment_name')}",
            "found": True, "machine": {k: eq.get(k) for k in ("equipment_id", "equipment_name", "equipment_description",
                                                               "line_name", "shop_name", "machine_make", "machine_model",
                                                               "controller_make", "controller_model")},
            "masters": mc.to_prompt_section(m)[:4000]}


def t_alarm_history(args: dict, ctx: dict, user: str) -> dict:
    from datetime import datetime, timezone
    from .db import ReadOnlyDB
    eq = _resolve_machine(args.get("machine") or ctx.get("machine"))
    if not eq:
        return {"source": "Alarm history", "found": False}
    rows = ReadOnlyDB(SV.settings()).query(
        "alarm_history", equipment_id=eq["equipment_id"], alarmname=args.get("alarm_type") or ctx.get("alarmname") or "",
        anomalytag=None, before_ts=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), days=int(args.get("days") or 90))
    return {"source": f"Alarm history of {eq.get('equipment_name')}", "rows": rows}


def t_kb_lookup(args: dict, ctx: dict, user: str) -> dict:
    from kb_manager import get_manifest
    m = get_manifest()
    q = args.get("alarm_type_or_code") or ctx.get("alarmname") or ""
    code = m.usecase_by_alarm_name(q) or m.resolve_code(q.upper())
    if code not in m.usecases():
        hits = [k for k, u in m.usecases().items() if q.lower() in (u.get("display_name", "") + " " + k).lower()]
        code = hits[0] if hits else None
    if not code:
        return {"source": "Knowledge base", "found": False, "known_codes": {k: u.get("display_name") for k, u in m.usecases().items()}}
    meta = m.usecase_meta(code)
    d = {}
    for f in ("model_doc.yaml", "model_doc.generated.yaml"):
        p = ROOT / "kb" / "usecases" / code / f
        if p.exists():
            d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            break
    topic = args.get("topic") or "summary"
    pick = {"summary": ["what_this_monitors", "how_it_works", "alarm_trigger"], "alarm_rule": ["alarm_trigger"],
            "chart": ["how_to_read_the_chart"], "how_it_works": ["what_this_monitors", "how_it_works"]}.get(topic, ["what_this_monitors"])
    return {"source": f"Knowledge base: {meta.get('display_name') or code}", "found": True, "code": code, "name": meta.get("display_name"),
            "alarm_names": meta.get("alarm_names"), "kb_status": meta.get("kb_status"),
            **{k: str(d.get(k) or "")[:1500] for k in pick}}


def t_start_rca(args: dict, ctx: dict, user: str, store: ChatStore = None, sid: str = None) -> dict:
    iid = args.get("inferenceid") or ctx.get("inferenceid")
    if not iid:
        return {"started": False, "note": "No alarm selected. Ask the user which alarm (or open it on the screen)."}
    c = SV.card_for(iid)
    if c and not args.get("force"):
        return {"started": False, "already_diagnosed": True, "case_id": c["case_id"]}
    US.check_budget(user, cfg().get("budgets") or {}, "report", SV.settings())
    store.check_and_count(user, sid, "report_job")
    r = SV.submit_rca(int(float(iid)), user, force=True)
    return {"started": True, "job_id": r.get("job_id"), "model": cfg()["models"]["report"],
            "note": "Diagnosis runs on Claude Opus 5.5 and takes about 1 minute."}


def t_start_report(args: dict, ctx: dict, user: str, store: ChatStore = None, sid: str = None) -> dict:
    lst = t_list_alarms(args, ctx, user)
    ids = [x["inferenceid"] for x in lst["latest"] if x.get("inferenceid")]
    if not ids:
        return {"started": False, "note": "No alarms found for these filters, so there is nothing to report."}
    US.check_budget(user, cfg().get("budgets") or {}, "report", SV.settings())
    dm = bool(args.get("diagnose_missing"))
    with_card = [i for i in ids if SV.card_for(i)]
    if not with_card and not dm:
        return {"started": False, "alarms": len(ids), "with_rca_card": 0,
                "note": "None of these alarms has an RCA card yet, and a report is built from RCA cards. Ask the user if you should "
                        "diagnose the missing alarms (Opus 5.5, about $0.10 each, max 10), then call again with diagnose_missing=true."}
    store.reserve_report_machines(user, list(SV.machines_for(ids).values()))
    store.check_and_count(user, sid, "report_job")
    r = SV.submit_report(user, ids, title=args.get("title") or "Diagnostics report", max_new=10 if dm else 0)
    return {"started": True, "job_id": r["job_id"], "alarms": len(ids), "with_rca_card": len(with_card), "model": cfg()["models"]["report"],
            "note": ("Report runs now; alarms without an RCA card are diagnosed first on Claude Opus 5.5 (max 10 new)." if dm else
                     f"Report built from the {len(with_card)} existing RCA card(s); {len(ids) - len(with_card)} alarm(s) without a card are left out. No AI cost.")}


TOOLS = {
    "list_alarms": (t_list_alarms, "List / count analytical alarms (episodes) for the user's shop, a line or a machine, over the last N days. Use for 'how many', 'which machines', 'show alarms'.",
                    {"machine": {"type": "string"}, "line": {"type": "string"}, "days": {"type": "integer"},
                     "alarm_type": {"type": "string"}, "include_closed": {"type": "boolean"}, "shop_id": {"type": "integer"}}),
    "get_rca_card": (t_get_rca_card, "Get the grounded RCA card of an alarm (likely cause, alternatives, checks, urgency reasons, chart readings, history). Default = the alarm open on the screen.",
                     {"inferenceid": {"type": "integer"}}),
    "machine_info": (t_machine_info, "Machine facts from the masters: description, signals with operator display names, threshold rules, life-cycle (maintenance / replacement) items.",
                     {"machine": {"type": "string"}, "usecase_code": {"type": "string"}}),
    "alarm_history": (t_alarm_history, "Earlier alarms of one type on one machine with technician comments.",
                      {"machine": {"type": "string"}, "alarm_type": {"type": "string"}, "days": {"type": "integer"}}),
    "kb_lookup": (t_kb_lookup, "Knowledge base for a monitoring use case: what it monitors, how it works, the alarm rule, how to read its chart.",
                  {"alarm_type_or_code": {"type": "string"}, "topic": {"type": "string", "enum": ["summary", "alarm_rule", "chart", "how_it_works"]}}),
    "start_rca": (t_start_rca, "Start a new diagnosis (RCA) of one alarm. Only when the user asks to diagnose / re-run.",
                  {"inferenceid": {"type": "integer"}, "force": {"type": "boolean"}}),
    "start_report": (t_start_report, "Start report generation for alarms matching the filters. Only when the user asks for a report. Uses existing RCA cards; never set diagnose_missing without the user agreeing.",
                     {"machine": {"type": "string"}, "line": {"type": "string"}, "days": {"type": "integer"},
                      "alarm_type": {"type": "string"}, "title": {"type": "string"},
                      "diagnose_missing": {"type": "boolean", "description": "true only after the user agreed to diagnose alarms without an RCA card (Opus 5.5, costs money)"}}),
}


def tool_config(level: str) -> dict:
    names = list(TOOLS) if level != "basic" else ["list_alarms", "kb_lookup", "get_rca_card", "start_report", "start_rca"]
    return {"tools": [{"toolSpec": {"name": n, "description": TOOLS[n][1],
                                    "inputSchema": {"json": {"type": "object", "properties": TOOLS[n][2]}}}} for n in names]}


# ─────────────────────────────────────────────────────────────────────────────
# 3. Answer + check
# ─────────────────────────────────────────────────────────────────────────────
SYSTEM = """You are the AugMaint Diagnostics Assistant for maintenance teams in a car plant.
Talk like an experienced maintenance colleague: friendly, direct, plain words, short sentences. Start with the answer itself,
then add what helps next (for example "Want me to look at the last 7 days?"). No headings for short answers.
Rules:
1. Facts come ONLY from tool results or the screen context below. Call a tool when you need data. Never invent numbers, dates, parts, actions or history.
2. Do not write source tags, brackets or tool names in your answer: the screen already shows the sources under it.
   Name shops, lines and machines by their names (for example "MC-GP5"), never by an id number. Give times in plant time (IST)
   as the tools give them (for example "since 17 Dec, 9:54 pm"); do not mention UTC.
3. A likely cause from the RCA card is shown as "Likely cause (unverified, confirm on the machine)". Do not add filler such as "not enough information"; say what is most likely and which check confirms it.
4. For "5 Why + 1 How": each Why goes one level deeper (alarm rule -> signal change -> part behaviour -> why not caught earlier -> systemic cause), then How = checks in order, fix if confirmed, prevention. Mark each step "confirmed by evidence" or "likely (unverified)".
5. You cannot change machines, thresholds or masters. Threshold changes and deep analysis go through approval in the screen.
6. Reports and new diagnoses: call start_report / start_rca; they run on Claude Opus 5.5 and take about a minute.
7. Use the operator display names of signals when the masters give them. Use markdown (short lists, small tables)."""

_MON = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_DATE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?(?:Z|[+-]\d{2}:?\d{2})?\b"   # ISO
    r"|\b\d{1,2}:\d{2}(?::\d{2})?\b"                                                             # 03:36
    r"|\b\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}\b|\b\d{4}/\d{1,2}/\d{1,2}\b"                            # 11-12-2026, 11/12/2026
    r"|\b\d{1,2}(?:st|nd|rd|th)?[ -]" + _MON + r"(?:[ -,]+\d{4})?\b"                             # 11 Dec 2026
    r"|\b" + _MON + r" \d{1,2}(?:st|nd|rd|th)?(?:,? \d{4})?\b", re.I)                            # Dec 11, 2026
_NUM = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?")


_TS = re.compile(r"\b(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})(?::(\d{2}))?")
_DUR = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*-?\s*(hours?|hrs?|h|minutes?|mins?|days?)\b", re.I)


def _derived_durations(sources_text: str) -> dict:
    """Gaps between any two timestamps in the sources, in hours / minutes / days ("14 hours later")."""
    from datetime import datetime
    ts = sorted({datetime.strptime(f"{d} {hm}:{s or '00'}", "%Y-%m-%d %H:%M:%S") for d, hm, s in _TS.findall(sources_text)})[:60]
    out = {"h": set(), "m": set(), "d": set()}
    for i in range(len(ts)):
        for j in range(i + 1, len(ts)):
            sec = (ts[j] - ts[i]).total_seconds()
            out["h"].add(sec / 3600)
            out["m"].add(sec / 60)
            out["d"].add(sec / 86400)
    return out


def _duration_ok(v: float, unit: str, gaps: dict) -> bool:
    u = unit.lower()[0]
    tol = {"h": 0.5, "m": 2.0, "d": 0.5}[u]
    return any(abs(v - g) <= max(tol, 0.05 * g) for g in gaps[u])


# Product / model names carry a version ("Sonnet 5.5", "Haiku 5.5", "Opus 5"): that is a name, not a measured value.
_MODEL_VER = re.compile(r"(?i)\b(?:claude|opus|sonnet|haiku|ergo|bedrock|gpt|gemini|llama|nova)\b[\s\-_]*v?\d+(?:[.\-]\d+)*")


@lru_cache(maxsize=1)
def _config_numbers() -> frozenset:
    """Numbers the assistant may quote from its own settings (limits, budgets, caps, model versions): they are facts about
    the app, not about a machine, and are not in any tool result."""
    out: set = set()

    def walk(v):
        if isinstance(v, bool):
            return
        if isinstance(v, (int, float)):
            out.add(round(float(v), 1))
        elif isinstance(v, str):
            for a, b in re.findall(r"(?<!\d)(\d+)-(\d+)(?!\d)", v):          # claude-opus-5-5 -> 5.5
                out.add(round(float(f"{a}.{b}"), 1))
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)
    try:
        c = cfg()
        for k in ("models", "limits", "budgets"):
            walk(c.get(k))
    except Exception:
        logger.exception("config numbers")
    return frozenset(out)


def unsupported_numbers(answer: str, sources_text: str) -> list[str]:
    allowed = set(_config_numbers())
    gaps = _derived_durations(sources_text)
    for m in _DATE.finditer(sources_text):             # date parts in sources (year, day, hour) are fine to repeat
        for x in re.findall(r"\d+", m.group(0)):
            allowed.add(round(float(x), 1))
    for m in _NUM.finditer(_DATE.sub(" ", sources_text)):
        try:
            allowed.add(round(float(m.group(0)), 1))
        except ValueError:
            pass
    bad = []
    body = _MODEL_VER.sub(" ", answer)                 # model names with a version are not measured values
    body = re.sub(r"\[[^\]]*\]", " ", body)           # source chips
    body = re.sub(r"(?im)^\s*\d+[.)]\s", " ", body)    # list numbering
    body = re.sub(r"(?i)\bwhy\s*[1-5]\b|\b1\s*how\b|\b5\s*why\b", " ", body)
    # a duration that equals the gap between two source timestamps is derived, not invented
    body = _DUR.sub(lambda m: " " if _duration_ok(float(m.group(1)), m.group(2), gaps) else m.group(0), body)
    for m in _NUM.finditer(_DATE.sub(" ", body)):
        v = float(m.group(0))
        if (abs(v) <= 10 and v == int(v)) or v in (12, 15, 24, 30, 48, 60, 90, 100):   # list numbers, common time units
            continue
        if not any(abs(v - a) <= max(0.06, 0.01 * abs(a)) for a in allowed):
            bad.append(m.group(0))
    return sorted(set(bad))[:8]


class Turn(TypedDict, total=False):
    user: str
    sid: str
    text: str
    ctx: dict
    history: list
    route: dict
    model: str
    answer: str
    sources: list
    tool_log: list
    jobs: list
    check: dict
    attempts: int
    usage: dict
    feedback: list


def _cache_last(messages: list) -> list:
    """Copy of messages with one cachePoint after the last message, so the next tool round re-reads the
    conversation from cache. Earlier cachePoints are dropped (Bedrock allows at most 4 per request)."""
    out = []
    for m in messages:
        out.append({**m, "content": [b for b in m["content"] if "cachePoint" not in b]})
    if out:
        out[-1]["content"] = out[-1]["content"] + [{"cachePoint": {"type": "default"}}]
    return out


def _converse_with_tools(model: str, level: str, messages: list, ctx: dict, user: str, store, sid, max_rounds: int):
    # Order Bedrock reads: tools -> system -> messages. The fixed SYSTEM text (+ tools before it) is cached;
    # the per-chat screen context comes after the cachePoint so it does not break the cache.
    # prompt_cache: "system" = cache tools + fixed system prompt (shared by all users and questions)
    #               "all"    = also a moving cachePoint after the latest message (Claude only; pays off from round 3)
    #               "off"
    mode = str(cfg().get("optimise", {}).get("prompt_cache", "system")).lower()
    mode = {"true": "system", "false": "off"}.get(mode, mode)
    use_cache = mode in ("system", "all")
    # Moving message cache only for Sonnet / Opus: measured -33% per Sonnet answer; for Haiku the extra cache writes
    # cost more than they save (2 rounds). Ergo rejects a cachePoint after tool / reasoning blocks.
    msg_cache = mode == "all" and "anthropic" in model and "haiku" not in model
    sys = [{"text": SYSTEM}] + ([{"cachePoint": {"type": "default"}}] if use_cache else []) \
        + [{"text": "Screen context: " + json.dumps(ctx or {}, default=str)}]
    tool_log, sources_text, jobs = [], json.dumps(ctx or {}, default=str), []
    usage = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "usd": 0.0, "calls": 0}
    mt = int(cfg()["models"]["max_tokens"]["chat" if level == "normal" else "basic"])
    tmax = int(cfg().get("optimise", {}).get("tool_result_max_chars", 12000))
    for _ in range(max_rounds + 1):
        t0 = time.time()
        r = client().converse(modelId=model, system=sys, messages=_cache_last(messages) if msg_cache else messages,
                              toolConfig=tool_config(level), inferenceConfig={"maxTokens": mt})
        rec = _rec("chat", model, r.get("usage"), user, time.time() - t0, ref=sid)
        tk = US.tokens_from(r.get("usage"))
        for k in ("input", "output", "cache_read", "cache_write"):
            usage[k] += tk[k]
        usage["usd"] = round(usage["usd"] + rec.get("usd", 0.0), 6)
        usage["calls"] += 1
        msg = r["output"]["message"]
        messages.append(msg)
        uses = [b["toolUse"] for b in msg["content"] if "toolUse" in b]
        if r.get("stopReason") != "tool_use" or not uses:
            text = "\n".join(b["text"] for b in msg["content"] if "text" in b).strip()
            return text, tool_log, sources_text, jobs, usage
        results = []
        for tu in uses:
            fn = TOOLS.get(tu["name"], (None,))[0]
            try:
                if tu["name"] in ("start_rca", "start_report"):
                    out = fn(tu.get("input") or {}, ctx, user, store=store, sid=sid)
                    if out.get("job_id"):
                        jobs.append({"job_id": out["job_id"], "kind": tu["name"]})
                else:
                    out = fn(tu.get("input") or {}, ctx, user) if fn else {"error": "unknown tool"}
            except LimitError as e:
                out = {"error": str(e)}
            except Exception as e:
                logger.exception("tool %s failed", tu["name"])
                out = {"error": f"{type(e).__name__}: {str(e)[:200]}"}
            js = json.dumps(out, default=str)[:tmax]
            sources_text += "\n" + js
            tool_log.append({"tool": tu["name"], "input": tu.get("input"), "source": out.get("source"), "ok": "error" not in out})
            results.append({"toolResult": {"toolUseId": tu["toolUseId"], "content": [{"text": js}]}})
        messages.append({"role": "user", "content": results})
    return "I could not finish looking this up. Please ask a narrower question.", tool_log, sources_text, jobs, usage


def build_chat_graph(store: ChatStore):
    L = cfg()["limits"]

    def n_route(st: Turn):
        rt = route(st["text"], st.get("user"))
        return {"route": rt, "model": model_for(rt["level"]), "attempts": 0}

    def n_answer(st: Turn):
        if (st.get("route") or {}).get("level") == "off_topic":
            # no tools, no answer model: the fixed reply costs nothing beyond the rater call
            return {"answer": OFF_TOPIC_ANSWER, "tool_log": [], "jobs": [], "check": {"sources_text": ""}, "attempts": 1,
                    "usage": {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "usd": 0.0, "calls": 0}}
        hn = int(cfg().get("optimise", {}).get("history_messages", 10))
        msgs = [{"role": m["role"], "content": [{"text": m["text"]}]} for m in (st.get("history") or [])[-hn:]] if hn else []
        while msgs and msgs[0]["role"] != "user":       # Bedrock needs the first message to be the user
            msgs.pop(0)
        msgs.append({"role": "user", "content": [{"text": st["text"]}]})
        if st.get("feedback") and st.get("answer"):
            # retry: show the draft, then an internal note. The user never sees this exchange.
            msgs.append({"role": "assistant", "content": [{"text": st["answer"]}]})
            msgs.append({"role": "user", "content": [{"text":
                "[Internal check, not from the user] These numbers in your draft are not in any tool result: "
                + ", ".join(st["feedback"]) + ". Look them up with a tool or remove them. Then write the full answer "
                "to the user's question again. Do not mention this check, a checker, a draft or an earlier answer."}]})
        level = "normal" if st["model"] == cfg()["models"]["chat"] else st["route"]["level"]
        text, log, src, jobs, usage = _converse_with_tools(st["model"], level, msgs, st.get("ctx") or {},
                                                           st["user"], store, st["sid"], int(L.get("max_tool_rounds", 4)))
        return {"answer": text, "tool_log": (st.get("tool_log") or []) + log, "jobs": (st.get("jobs") or []) + jobs,
                "check": {"sources_text": src}, "attempts": st.get("attempts", 0) + 1,
                "usage": {k: round((st.get("usage") or {}).get(k, 0) + v, 6) for k, v in usage.items()}}

    def n_check(st: Turn):
        bad = unsupported_numbers(st.get("answer") or "", (st.get("check") or {}).get("sources_text", "") + "\n" + st["text"])
        return {"check": {"unsupported_numbers": bad, "ok": not bad}}

    def after_check(st: Turn):
        if st["check"]["ok"] or st.get("attempts", 0) >= 2:
            return "done"
        return "retry"

    def n_retry(st: Turn):
        out = {"feedback": st["check"]["unsupported_numbers"]}
        if cfg()["routing"].get("escalate_on_failed_check") and st["model"] != cfg()["models"]["chat"]:
            out["model"] = cfg()["models"]["chat"]
            out["route"] = {**st["route"], "escalated": True, "escalated_from": st["model"],
                            "escalation_reason": "numbers not in tool results: " + ", ".join(st["check"]["unsupported_numbers"])}
        return out

    g = StateGraph(Turn)
    for n, f in (("route", n_route), ("answer", n_answer), ("check", n_check), ("retry", n_retry)):
        g.add_node(n, f)
    g.add_edge(START, "route")
    g.add_edge("route", "answer")
    g.add_edge("answer", "check")
    g.add_conditional_edges("check", after_check, {"done": END, "retry": "retry"})
    g.add_edge("retry", "answer")
    return g.compile()


class ChatService:
    def __init__(self):
        self.store = ChatStore(cfg()["limits"], SV.settings())
        self.graph = build_chat_graph(self.store)

    def config(self) -> dict:
        c = cfg()
        return {"limits": c["limits"], "suggestions": c["suggestions"], "languages": c["languages"],
                "models": {k: v for k, v in c["models"].items() if k != "max_tokens"}}

    def send(self, user: str, sid: str, text: str, ctx: Optional[dict] = None) -> dict:
        text = (text or "").strip()[:4000]
        if not text:
            raise ValueError("empty message")
        US.check_budget(user, cfg().get("budgets") or {}, "chat", SV.settings())
        self.store.check_and_count(user, sid, "message")
        if ctx:
            self.store.update_context(user, sid, ctx)
        sess = self.store.get(user, sid)
        t0 = time.time()
        self.store.append(user, sid, {"role": "user", "text": text, "ts": t0}, title_from=text)
        out = self.graph.invoke({"user": user, "sid": sid, "text": text, "ctx": sess.get("context") or {},
                                 "history": [m for m in sess["messages"] if m["role"] in ("user", "assistant")]})
        msg = {"role": "assistant", "text": out.get("answer") or "", "ts": time.time(),
               "model": out.get("model"), "route": out.get("route"), "tools": out.get("tool_log"),
               "jobs": out.get("jobs"), "check": {k: v for k, v in (out.get("check") or {}).items() if k != "sources_text"},
               "seconds": round(time.time() - t0, 1), "usage": out.get("usage")}
        self.store.append(user, sid, msg)
        return msg

    # ── Deep analysis on demand (Figma step 6): runs only after approval ─────
    def run_deep_analysis(self, req: dict) -> dict:
        """Opus 5.5 full 5 Why + 1 How with all read-only tools. The answer goes into the approval record and,
        when the chat still exists, into that chat. Called in a job thread after the request is approved."""
        p, user = req["payload"], req["requested_by"]
        ctx = p.get("context") or {}
        model = cfg()["models"]["report"]
        US.bind(user=user, ref=f"deep:{req['id']}", feature="deep_analysis")
        US.check_budget(user, cfg().get("budgets") or {}, "report", SV.settings())
        ask = (cfg()["suggestions"]["five_why_all"]["ask"] + " This is an approved DEEP ANALYSIS: use get_rca_card, "
               "alarm_history, machine_info and kb_lookup before answering. " + (p.get("question") or ""))
        t0 = time.time()
        text, log, src, jobs, usage = _converse_with_tools(model, "normal", [{"role": "user", "content": [{"text": ask}]}],
                                                           ctx, user, self.store, p.get("session_id"),
                                                           int(cfg()["limits"].get("max_tool_rounds", 4)) + 2)
        bad = unsupported_numbers(text, src + "\n" + ask)
        msg = {"role": "assistant", "text": text, "ts": time.time(), "model": model, "deep_analysis": req["id"],
               "route": {"level": "deep_analysis", "by": "approval", "approved_by": req.get("decided_by")},
               "tools": log, "jobs": [], "check": {"unsupported_numbers": bad, "ok": not bad},
               "seconds": round(time.time() - t0, 1), "usage": usage}
        sid = p.get("session_id")
        if sid:
            try:
                self.store.append(user, sid, msg)
            except Exception:                      # chat expired or deleted: the answer stays on the request
                logger.info("deep analysis %s: chat %s gone", req["id"], sid)
        return msg
