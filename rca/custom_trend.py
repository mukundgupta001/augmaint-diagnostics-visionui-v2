"""
Custom trend on Claude Opus 5.5 (RCA screen, roles with deep_analysis = run). Up to 10 days before the alarm.

    plan (Opus)  : question + alarm + KB summary + the machine's parameter list -> JSON spec
                   {params <=4 (from the list only), hours_before 0.17..240, hours_after 0..24, title, why}
    data (code)  : params_data.trend() reads the raw S3 files (read-only); nothing is invented
    explain(Opus): only the computed statistics -> 3-6 short bullets; number check against those statistics
Both calls are recorded in the usage ledger (feature "custom_trend") and checked against the daily budget.
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta
from typing import Optional

from . import usage as US
from .config import ROOT

PLAN_SYSTEM = """You are the chart planner of a graph generator for maintenance engineers at a car plant.
The user selected some parameters on the screen (selected=true in the list, in the order shown). The question may refer to them
("selected", "these", "the first one", "the second one"). If the question names no signal, use the selected ones.

"plot" is one of:
  time   = line over time (default)          cycles = overlay of machine cycles      xy = one signal against another
  pie    = share per category                bar    = value per category             hist = distribution of one signal
If the request says "Chart type named by the user", use exactly that plot. Otherwise infer it: "A vs B" / "against" -> xy;
"cycles" without "vs" -> cycles; "share", "split", "proportion" -> pie; "per shift/day/hour", "total", "compare" -> bar;
"distribution", "how often" -> hist; anything else -> time.
 - xy: y = A (vertical), x = B (horizontal), params = [A, B] only. For the other plots x = y = null.
 - pie / bar: "by" = shift | day | hour | state (default shift; "per day / each day" -> day; "per hour" -> hour; machine state, running,
   idle, stopped -> state). "agg" = increment | mean | max | min | sum | time. Use increment for counters (production count,
   parts number, total production, cycle count: how much the counter went up). Use time only with by = state (hours in each machine
   state; params may be empty). A pie has one parameter.
 - hist: one parameter.
 - cycles / xy: "cycles" = N when the question gives a number of cycles, else null.
Parameters:
 1. If the question names signals, pick exactly those, matched by meaning ("servo load current y axis" = the SERVO LOAD CURRENT (%) ...
    Y1-AXIS parameter). Do NOT add other signals. Only when the question is open ("what explains the alarm") pick up to 4 that best
    explain it, preferring selected and model_signal ones.
 2. Pick parameters ONLY from the given list, using the exact "name" values. At most 4.
Window, relative to the alarm trigger: if the question gives a time span, use it (hours_before 0.17 to 240, hours_after 0 to 24). If it
gives none, return exactly the default window given in the request.
Return ONLY JSON:
{"params": [str], "plot": str, "x": str|null, "y": str|null, "by": str|null, "agg": str|null, "cycles": int|null,
 "hours_before": number, "hours_after": number, "title": str, "why": str}
"why" is one or two plain sentences: which signals you picked for which words of the question, what the chart shows, and why this window."""
EXPLAIN_SYSTEM = """You explain a parameter trend to a line technician in short, plain English.
The app already draws the chart from the same data, right above your text: never say you cannot draw or plot it.
Use ONLY the numbers in the statistics below and copy them exactly as written (do not round or recompute).
Do not invent values, causes or actions. Write 3 to 6 bullets, each at most 40 words: what each signal did before
the alarm, whether it changed near the alarm, and what that suggests (say "likely (unverified)" for any
interpretation). Times in the statistics are UTC; say "UTC" when you give a time. No headers, no preamble.
When the chart is an X-Y graph, explain how the Y signal changes with the X signal (use the correlation if one is given). When it shows
cycles, say whether the cycles look alike or one differs, using the per-cycle numbers. For a pie or bar chart give the value of each
category and which is largest and smallest; for a histogram say where most readings lie and how wide the spread is."""


def _converse(model: str, system: str, text: str, max_tokens: int, user: str, ref: str) -> tuple[str, dict]:
    from .chat import client
    from . import service as SV
    t0 = time.time()
    r = client().converse(modelId=model, system=[{"text": system}], messages=[{"role": "user", "content": [{"text": text}]}],
                          inferenceConfig={"maxTokens": max_tokens})
    rec = US.record("custom_trend", model, r.get("usage") or {}, user=user, seconds=round(time.time() - t0, 2), ref=ref,
                    settings=SV.settings())
    out = "\n".join(b["text"] for b in r["output"]["message"]["content"] if "text" in b).strip()
    return out, rec


def _json(text: str) -> dict:
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip())
    a, b = t.find("{"), t.rfind("}")
    return json.loads(t[a:b + 1])


def _kb_summary(alarmname: str) -> str:
    try:
        import yaml
        from kb_manager import get_manifest
        m = get_manifest()
        code = m.usecase_by_alarm_name(alarmname or "")
        if not code:
            return ""
        for f in ("model_doc.yaml", "model_doc.generated.yaml"):
            p = ROOT / "kb" / "usecases" / code / f
            if p.exists():
                d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
                return f"Use case {code}. " + " ".join(str(d.get(k) or "")[:700] for k in ("what_this_monitors", "alarm_trigger", "target_parameter"))
    except Exception:
        return ""
    return ""


def _rank(params_list: list[dict], question: str) -> list[dict]:
    """Signals named in the question first, then the monitoring model signals, then the rest (so a long
    parameter list never hides what the user asked for)."""
    words = {w for w in re.findall(r"[a-z0-9]{3,}", question.lower()) if w not in {"show", "the", "and", "for", "days", "before",
             "after", "alarm", "trend", "last", "with", "from", "this", "that", "what", "how", "hours"}}

    def score(p):
        text = f"{p.get('display_name') or ''} {p.get('name') or ''}".lower()
        hits = sum(1 for w in words if w in text or (w.endswith("s") and w[:-1] in text))
        return (-hits, not p.get("model_signal"))
    return sorted(params_list, key=score)


def cycle_stats_for_ai(out: dict, spec: dict, labels: dict, focus_utc: Optional[str]) -> str:
    """Numbers for the explanation of a cycle / X-Y chart: per-cycle ranges and the correlation of Y against X."""
    import numpy as np
    from . import params_data as PD
    lines = []
    cy = out.get("cycles") or {}
    cs = cy.get("cycles") or []
    focus = PD._ts(focus_utc) if focus_utc else None
    if focus is not None:                                   # "before the alarm": cycles that started at or before the trigger
        cs = [c for c in cs if PD._ts(c["start"]) <= focus]
    x, y = spec.get("x"), spec.get("y")
    if spec.get("plot") == "xy" and x and y:                 # X-Y: only cycles that have readings of both signals
        cs = [c for c in cs if x in c["series"] and y in c["series"]]
    if spec.get("cycles"):
        cs = cs[-int(spec["cycles"]):]
    if cs:
        d = sorted(c["dur"] for c in cs)
        lines.append(f"Cycles plotted: {len(cs)} (cycles of this machine before the alarm; cycle = {cy.get('mode', '').replace('_', ' ')}); "
                     f"duration min {d[0]} s, median {d[len(d) // 2]} s, max {d[-1]} s; first cycle starts UTC {cs[0]['start'][:19]}, last UTC {cs[-1]['start'][:19]}.")
        for p in spec.get("params", []):
            st = [c["stats"][p] for c in cs if p in c["stats"]]
            if st:
                means = [s["mean"] for s in st if s["mean"] is not None]
                lines.append(f"[{labels.get(p, p)}] per cycle: mean from {min(means)} to {max(means)} (first cycle {means[0]}, last cycle {means[-1]}); "
                             f"lowest reading {min(s['min'] for s in st)}, highest reading {max(s['max'] for s in st)}.")
    if spec.get("plot") == "xy" and x and y:
        pairs = []
        if cs:
            for c in cs:
                if x in c["series"] and y in c["series"]:
                    pairs += [(a, b) for a, b in zip(c["series"][x], c["series"][y]) if a is not None and b is not None]
            basis = f"{len(cs)} cycles"
        else:
            bx = {pt["t"]: pt["mean"] for pt in out["series"].get(x, [])}
            pairs = [(bx[pt["t"]], pt["mean"]) for pt in out["series"].get(y, []) if pt["t"] in bx]
            basis = "time slots"
        if len(pairs) >= 10:
            a = np.array(pairs, dtype=float)
            if a[:, 0].std() > 0 and a[:, 1].std() > 0:
                lines.append(f"X-Y graph: {labels.get(y, y)} (vertical) against {labels.get(x, x)} (horizontal), {len(pairs)} points from {basis}; "
                             f"Pearson correlation r = {np.corrcoef(a[:, 0], a[:, 1])[0, 1]:.2f}; "
                             f"{labels.get(x, x)} ranges {a[:, 0].min():.2f} to {a[:, 0].max():.2f}, {labels.get(y, y)} ranges {a[:, 1].min():.2f} to {a[:, 1].max():.2f}.")
    return "\n".join(lines)


def plan_and_run(equipment: dict, params_list: list[dict], alarm: dict, question: str, user: str, budgets: dict,
                 settings, progress=None, defaults=None, selected=None) -> dict:
    """alarm: {inferenceid, alarmname, start_utc}. Returns the data (one read: time trend + cycles), the chart spec, the category /
    histogram numbers when the chart needs them, the AI explanation and the cost."""
    from . import params_data as PD
    from . import service as SV
    from .charts_custom import PLOTS, build_chart, chart_stats_for_ai, detect_chart_type
    from .chat import cfg, unsupported_numbers
    model = cfg()["models"]["report"]                           # Opus 5.5
    ref = f"trend:{alarm.get('inferenceid')}"
    US.check_budget(user, budgets, "report", settings)
    known = {p["name"]: p for p in params_list}
    sel = [p for p in (selected or []) if p in known]
    q = (question or "").strip()[:800] or "Show the selected signals and how they changed before the alarm."
    hint = detect_chart_type(q)                                 # a chart type named in the words wins over the AI's guess
    ranked = _rank(params_list, q)
    ranked = sorted(ranked, key=lambda p: (sel.index(p["name"]) if p["name"] in sel else 99))      # selected first, in order
    plist = [{"name": p["name"], "display": p.get("display_name"), "uom": p.get("uom"), "model_signal": p.get("model_signal"),
              "selected": p["name"] in sel} for p in ranked][:300]
    d0 = defaults or (None, None)
    dh = min(240.0, max(10 / 60, float(d0[0] or 24)))
    da = min(24.0, max(0.1, float(d0[1] if d0[1] is not None else 0.1)))
    prompt = (f"Default window if the question names none: {dh:g} hours before the trigger, {da:g} hours after.\n"
              f"Chart type named by the user: {hint or 'none'}\n"
              f"Question: {q}\nAlarm: {alarm.get('alarmname')} on {equipment.get('equipment_name')}, trigger UTC {alarm.get('start_utc')}.\n"
              f"Knowledge base: {_kb_summary(alarm.get('alarmname'))[:1500]}\n"
              f"Parameters of this machine (selected = chosen on the screen, model_signal = read by the monitoring model):\n{json.dumps(plist, ensure_ascii=False)}")
    if progress:
        progress("Opus 5.5 is reading the request")
    raw, r1 = _converse(model, PLAN_SYSTEM, prompt, 1000, user, ref)
    try:
        spec = _json(raw)
    except Exception:
        raise PD.ParamDataError("The graph request could not be understood. Try to say which parameter and which kind of graph.")
    plot = hint or (spec.get("plot") if spec.get("plot") in PLOTS else "time")
    ps = [p for p in (spec.get("params") or []) if p in known][:4] or sel[:4]
    xp, yp = spec.get("x"), spec.get("y")
    if plot == "xy":
        if xp not in known or yp not in known or xp == yp:       # the AI gave no usable axes: use the selected ones, Y first
            pair = (ps + [p for p in sel if p not in ps])[:2]
            if len(pair) < 2:
                raise PD.ParamDataError("An X-Y graph needs two parameters. Name two (for example \"load vs position\") or select two.")
            yp, xp = pair
        ps = [yp, xp]
    else:
        xp = yp = None
    by = spec.get("by") if spec.get("by") in ("shift", "day", "hour", "state") else None
    agg = spec.get("agg") if spec.get("agg") in ("increment", "mean", "max", "min", "sum", "time") else None
    if plot in ("pie", "bar"):
        by = by or ("state" if agg == "time" else "shift")
        agg = agg or ("increment" if re.search(r"count|number|production|total", " ".join(known[p].get("display_name") or p for p in ps), re.I) else "mean")
        if agg == "time":
            by = "state"
    if plot == "hist":
        ps = ps[:1]
    if not ps:
        if plot in ("pie", "bar") and agg == "time":
            ps = (sel or [p["name"] for p in params_list if p.get("model_signal")] or list(known))[:1]   # only to load the machine state
        else:
            raise PD.ParamDataError("Opus did not pick any parameter of this machine. Name the signal in your question or select it on the screen.")
    try:
        ncyc = max(1, min(40, int(spec.get("cycles")))) if spec.get("cycles") else None
    except (TypeError, ValueError):
        ncyc = None
    if plot in ("cycles", "xy") and not ncyc:
        ncyc = 10
    if plot not in ("cycles", "xy"):
        ncyc = None
    hb = min(240.0, max(10 / 60, float(spec.get("hours_before") or dh)))
    ha = min(24.0, max(0.1, float(spec.get("hours_after") if spec.get("hours_after") is not None else da)))
    if ncyc:                                                    # cycles are looked up in the day before the trigger
        hb, ha = min(36.0, max(hb, 12.0)), min(ha, 0.5)
    if plot in ("pie", "bar") and by == "shift":
        hb = max(hb, 24.0)                                      # every shift needs a chance to appear
    if plot in ("pie", "bar") and by == "day":
        hb = max(hb, 72.0)
    at = datetime.strptime(str(alarm["start_utc"])[:19], "%Y-%m-%d %H:%M:%S")
    t0, t1 = at - timedelta(hours=hb), min(at + timedelta(hours=ha), datetime.utcnow())
    if progress:
        progress(f"reading {hb:g} h of raw data from S3")
    out = PD.explore(equipment, ps, t0.strftime("%Y-%m-%d %H:%M:%S"), t1.strftime("%Y-%m-%d %H:%M:%S"), settings,
                     focus_utc=str(alarm["start_utc"])[:19], max_hours=PD.MAX_SPAN_CUSTOM_H, progress=progress)
    labels = {p: known[p].get("display_name") or p for p in ps}
    out["meta"] = {p: {"uom": known[p].get("uom")} for p in ps}               # the API adds names and limits later
    spec_out = {"params": ps, "plot": plot, "x": xp, "y": yp, "by": by, "agg": agg, "cycles": ncyc, "hours_before": hb,
                "hours_after": ha, "title": str(spec.get("title") or "")[:140], "why": str(spec.get("why") or "")[:700], "hint": hint}
    shifts = {k: tuple(v) for k, v in SV.SHIFTS.items()}
    chart = build_chart(out, spec_out, labels, shifts)
    if chart and chart.get("type") in PLOTS:
        spec_out["plot"] = chart["type"]                        # a pie with negative values becomes a bar chart
    stats = PD.stats_for_ai(out, str(alarm["start_utc"])[:19], labels)
    extra = cycle_stats_for_ai(out, spec_out, labels, str(alarm["start_utc"])[:19]) if spec_out["plot"] in ("cycles", "xy") else ""
    extra = "\n".join(x for x in (extra, chart_stats_for_ai(chart)) if x)
    if extra:
        stats += "\n" + extra
    if progress:
        progress("Opus 5.5 is explaining the graph")
    US.check_budget(user, budgets, "report", settings)
    text, r2 = _converse(model, EXPLAIN_SYSTEM, f"Question: {q}\nAlarm: {alarm.get('alarmname')}\n\nStatistics:\n{stats}", 2500, user, ref)
    bad = unsupported_numbers(text, stats + "\n" + q)
    out["custom"] = {"spec": spec_out, "chart": chart, "question": q, "explanation": text, "check": {"unsupported_numbers": bad, "ok": not bad},
                     "model": model, "usd": round((r1.get("usd") or 0) + (r2.get("usd") or 0), 5)}
    return out