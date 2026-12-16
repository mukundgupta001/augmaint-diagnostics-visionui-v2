"""
report_generator.py
────────────────────────────────────────────────────────────────────────────
Date-range maintenance-diagnostics report builder for AugMaint.

This module is completely independent of Streamlit and of the live pipeline.
It reads the historical RCA archive (the rca_output/ folder produced by
machine_rca_pipeline.py), filters records by a [start, end] date range and
renders a polished, self-contained report in two formats:

    • build_html(...) -> str        a gorgeous, print-ready standalone HTML doc
    • build_pdf(...)  -> bytes      a clean professional PDF (needs reportlab)

Nothing here mutates the source data — it only reads the JSON files.
"""
from __future__ import annotations

import base64
import glob
import html
import io
import json
import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

import matplotlib
matplotlib.use("Agg")                      # headless, safe inside Streamlit
import matplotlib.pyplot as plt
from matplotlib import font_manager        # noqa: F401  (kept for parity)

# ─────────────────────────────────────────────────────────────────────────────
# Palette — kept in sync with the app's design tokens
# ─────────────────────────────────────────────────────────────────────────────
ACCENT      = "#2563eb"
ACCENT_SOFT = "#3b82f6"
INK         = "#0f172a"
INK_SUB     = "#475569"
INK_DIM     = "#94a3b8"
LINE        = "#e6ecf6"
PAPER       = "#ffffff"
PANEL       = "#f6f9ff"

SEV_COLORS = {
    "CRITICAL": "#ef4444",
    "HIGH":     "#f97316",
    "MEDIUM":   "#eab308",
    "LOW":      "#22c55e",
    "UNKNOWN":  "#94a3b8",
}

_FNAME_DATE = re.compile(r"_(\d{8})_(\d{6})")
_PCT        = re.compile(r"(\d+(?:\.\d+)?)\s*%")


# ─────────────────────────────────────────────────────────────────────────────
# Loading & parsing
# ─────────────────────────────────────────────────────────────────────────────
def _to_date(value) -> Optional[date]:
    """Best-effort parse of an ISO-ish date string or datetime to a date object.

    Handles:
      - date objects directly
      - "YYYY-MM-DD", "YYYY/MM/DD", "DD-MM-YYYY", "DD/MM/YYYY"
      - Full ISO datetimes like "2024-03-15T14:30:22" (takes the date part)
    """
    if value is None:
        return None
    if isinstance(value, date):          # already a date / datetime
        return value if isinstance(value, date) and not isinstance(value, datetime) \
               else value.date()
    s = str(value).strip()
    if not s or s == "—":
        return None
    # Strip time component so "%Y-%m-%d" can match "2024-03-15T14:30:22"
    s10 = s[:10].replace("/", "-")
    for fmt in ("%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(s10, fmt).date()
        except ValueError:
            continue
    return None


def _conf_pct(value) -> Optional[float]:
    """Extract a numeric confidence percentage if one is present."""
    if value is None:
        return None
    m = _PCT.search(str(value))
    return float(m.group(1)) if m else None


def _as_list(value):
    if isinstance(value, list):
        return [str(x) for x in value if str(x).strip()]
    if value in (None, "", "—"):
        return []
    return [str(value)]


def load_records(rca_dir) -> list[dict]:
    """Read every rca_*.json in the folder (recursively) into a normalised record dict.

    Uses rglob so it catches files saved in subdirectories — this happens when
    machine_id contains a slash (e.g. "JCH/JCH_90B"), causing the pipeline to
    write  rca_output/rca_JCH/JCH_90B_YYYYMMDD_HHMMSS.json  which a flat
    glob("rca_*.json") would silently miss.
    """
    rca_dir = Path(rca_dir)
    records: list[dict] = []
    if not rca_dir.exists():
        return records

    # rglob recurses into every subdirectory; sort for deterministic order
    for fp in sorted(str(p) for p in rca_dir.rglob("rca_*.json")):
        try:
            with open(fp, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except Exception:
            continue

        rca = raw.get("rca", {})
        if not isinstance(rca, dict):
            rca = {"root_cause_summary": str(rca)}

        # Date resolution priority:
        #   1. "date" field (set by pipeline as resolved_date_str — most reliable)
        #   2. Filename timestamp  _YYYYMMDD_HHMMSS
        #   3. "alarm_ts" ISO datetime field (fallback)
        d = _to_date(raw.get("date"))
        if d is None:
            m = _FNAME_DATE.search(os.path.basename(fp))
            if m:
                try:
                    d = datetime.strptime(m.group(1), "%Y%m%d").date()
                except ValueError:
                    pass
        if d is None:
            d = _to_date(raw.get("alarm_ts"))

        png = fp[:-5] + ".png"

        # ── Schema compatibility ─────────────────────────────────────────────
        # v3 (new) fields use plain-language names; v2 (old) files use the
        # original names. We read new first, fall back to old, so BOTH render.
        def pick(*keys, default=None):
            for k in keys:
                v = rca.get(k)
                if v not in (None, "", [], {}):
                    return v
            return default

        # what_to_do_now is a list of dicts in v3; immediate_actions was a
        # list of strings in v2. _steps_to_list normalises both to strings
        # while _steps keeps the structured form for the technician report.
        raw_steps = pick("what_to_do_now", "immediate_actions", default=[])
        raw_pm    = pick("preventive_maintenance", default=[])

        records.append({
            "file":        fp,
            "image":       png if os.path.exists(png) else None,
            "date":        d,
            "date_str":    d.isoformat() if d else (raw.get("date") or "—"),
            "plant":       raw.get("plant", "—"),
            "machine":     raw.get("machine_id", "—"),
            "alarm":       raw.get("alarm_type", "—"),
            "alarm_ts":    raw.get("alarm_ts", ""),
            "alarm_count": raw.get("alarm_count", 0),
            "severity":    (str(rca.get("severity")).upper()
                            if rca.get("severity") else "UNKNOWN"),
            "confidence":  rca.get("confidence") or "—",
            "conf_pct":    _conf_pct(rca.get("confidence")),
            "downtime":    rca.get("estimated_downtime_hours"),
            "failure_mode": pick("failure_mode", default="—"),

            # ── Multi-audience plain-language fields (v3) ──
            "management_summary": pick("for_management_summary", default=""),
            "priority_score":     rca.get("priority_score"),
            "what_happened":      pick("what_happened", default=""),
            "why_alarm":          pick("why_alarm_raised", default=""),
            # summary = the main "what went wrong" line (new) or old summary
            "summary":            pick("what_went_wrong", "root_cause_summary", "identified_root_cause", default=""),
            "chart_explanation":  pick("chart_explanation", default=""),
            "risk":               pick("what_happens_if_not_fixed", "risk_if_unaddressed", default=""),
            "how_detected":       pick("how_model_detected", default=""),
            "cross_alarm_note":   pick("cross_alarm_note", default=""),
            "correlated_alarms":  rca.get("correlated_alarms", []),
            "standards":          rca.get("standards_referenced", []),
            "model_algorithm":    rca.get("model_algorithm", ""),
            "usecase":            pick("usecase", default=""),

            # Lists for display
            "visual":      _as_list(rca.get("visual_evidence")),
            "actions":     _steps_to_list(raw_steps),      # flat strings for display
            "steps":       _steps_struct(raw_steps),       # structured for technician table
            "preventive":  _pm_to_list(raw_pm),            # flat strings for display
            "preventive_struct": _pm_struct(raw_pm),       # structured for table
            "safety":      _as_list(pick("safety_reminders", "safety_precautions", default=[])),
            "kb_source":   rca.get("kb_source", "none"),

            # ── Grounded RCA (rca/ LangGraph) fields; empty for older files ──
            "badge":              raw.get("badge") or (rca.get("confidence") if rca.get("confidence") in _BADGES else None),
            "kb_status":          rca.get("kb_status", ""),
            "likely_cause":       rca.get("likely_cause") or {},
            "alternative_causes": rca.get("alternative_causes") or [],
            "urgency_reasons":    rca.get("urgency_reasons") or [],
        })
    return records


_BADGES = {"KB-BACKED", "CHART ONLY", "NO EVIDENCE", "NEEDS REVIEW", "FACTS ONLY"}


def _evidence_label(r) -> str:
    """Grounding badge for new cards, AI confidence for old ones."""
    if r.get("badge"):
        return f"Evidence: {r['badge']}"
    return f"{r.get('confidence', '—')} confidence"


def _downtime_label(r) -> str:
    d = r.get("downtime")
    return f"est. {d:g} h downtime" if isinstance(d, (int, float)) and d > 0 else "downtime not estimated"


_CAT_NAME = {"CONTROLLER": "Controller", "THRESHOLD": "Threshold", "CLM": "Life-cycle",
             "ANALYTICAL": "Other analytics", "DOWNTIME": "Downtime"}


def _corr_summary(corr, limit: int = 10) -> list[str]:
    """Group the other alarms by type and name: 'Controller: EMERGENCY STOP (x4)'."""
    groups: dict = {}
    for a in corr or []:
        if not isinstance(a, dict):
            continue
        name = str(a.get("display") or a.get("name") or "").strip()
        if not name or name.lower() == "none":
            continue
        key = (str(a.get("category") or "").upper(), name)
        n = a.get("count")
        groups[key] = groups.get(key, 0) + (int(n) if str(n).isdigit() else 1)
    items = sorted(groups.items(), key=lambda kv: -kv[1])
    out = [f"{_CAT_NAME.get(c, c.title() or 'Alarm')}: {nm}" + (f" (x{n})" if n > 1 else "") for (c, nm), n in items[:limit]]
    if len(items) > limit:
        out.append(f"... and {len(items) - limit} more alarm types")
    return out


# ── Step / PM normalisation helpers (handle v2 strings and v3 dicts) ──────────
def _steps_struct(raw) -> list[dict]:
    """Return a list of {step, action, tool, time_minutes} dicts."""
    out = []
    if not isinstance(raw, list):
        return out
    for i, item in enumerate(raw, 1):
        if isinstance(item, dict):
            out.append({
                "step": item.get("step", i),
                "action": str(item.get("action", "")).strip(),
                "tool": str(item.get("tool", "") or "").strip(),
                "time_minutes": item.get("time_minutes", ""),
            })
        elif str(item).strip():
            out.append({"step": i, "action": str(item).strip(), "tool": "", "time_minutes": ""})
    return out


def _steps_to_list(raw) -> list[str]:
    """Flatten steps to plain strings for simple bullet display."""
    return [s["action"] for s in _steps_struct(raw) if s["action"]]


def _pm_struct(raw) -> list[dict]:
    """Return a list of {task, frequency} dicts (handles v2 strings + v3 dicts)."""
    out = []
    if not isinstance(raw, list):
        return out
    for item in raw:
        if isinstance(item, dict):
            task = str(item.get("task", "")).strip()
            freq = str(item.get("frequency", "") or "").strip()
            if task:
                out.append({"task": task, "frequency": freq})
        elif str(item).strip():
            out.append({"task": str(item).strip(), "frequency": ""})
    return out


def _pm_to_list(raw) -> list[str]:
    out = []
    for p in _pm_struct(raw):
        out.append(f"{p['task']} ({p['frequency']})" if p["frequency"] else p["task"])
    return out


def available_date_range(rca_dir):
    """Return (min_date, max_date) across all records, or (None, None)."""
    dates = [r["date"] for r in load_records(rca_dir) if r["date"]]
    return (min(dates), max(dates)) if dates else (None, None)


def data_coverage(records, start: date, end: date) -> dict:
    """Summarise how many calendar days in [start, end] actually have data.

    This is a pure transparency helper — it doesn't change what gets shown
    in the report, it just tells the reader (right at the top) how complete
    the underlying archive is for the range they picked. That way a thin
    report is immediately understood as "the pipeline wasn't run on most of
    these days" rather than looking like a bug in the report itself.

    `records` should already be the date-filtered list (output of
    filter_records) so the day-count matches what's actually shown below.
    """
    if not start or not end:
        return {"days_total": 0, "days_with_data": 0, "days_missing": 0}

    days_total = (end - start).days + 1
    days_with_data = len({r["date"] for r in records if r["date"]})
    days_missing = max(days_total - days_with_data, 0)
    return {
        "days_total":     days_total,
        "days_with_data": days_with_data,
        "days_missing":   days_missing,
    }


def debug_records(rca_dir) -> dict:
    """Diagnostic helper — call this when the report shows 0 incidents.

    Returns a dict with:
      - files_found : list of all rca_*.json paths discovered (recursive)
      - parse_errors: files that failed to load
      - date_missing: files whose date could not be parsed
      - records     : list of (file, date_str) for every successfully parsed file

    Usage in a Python shell or notebook:
        import report_generator as RPT
        import pprint, pathlib
        pprint.pprint(RPT.debug_records(pathlib.Path("./rca_output")))
    """
    rca_dir = Path(rca_dir)
    result = {
        "rca_dir":      str(rca_dir.resolve()),
        "dir_exists":   rca_dir.exists(),
        "files_found":  [],
        "parse_errors": [],
        "date_missing": [],
        "records":      [],
    }
    if not rca_dir.exists():
        return result

    for fp in sorted(str(p) for p in rca_dir.rglob("rca_*.json")):
        result["files_found"].append(fp)
        try:
            with open(fp, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except Exception as e:
            result["parse_errors"].append({"file": fp, "error": str(e)})
            continue

        d = _to_date(raw.get("date"))
        if d is None:
            m = _FNAME_DATE.search(os.path.basename(fp))
            if m:
                d = _to_date(datetime.strptime(m.group(1), "%Y%m%d").date().isoformat())
        if d is None:
            result["date_missing"].append({
                "file": fp,
                "raw_date_field": raw.get("date"),
                "hint": "No date field and filename doesn't contain _YYYYMMDD_HHMMSS pattern",
            })
        result["records"].append({
            "file":       fp,
            "date":       d.isoformat() if d else None,
            "machine_id": raw.get("machine_id"),
            "plant":      raw.get("plant"),
        })
    return result


def filter_records(records, start: date, end: date, plant: Optional[str] = None):
    """Filter records by date range and optional plant.

    Plant matching is intentionally lenient:
      - None / empty string / "all" → no plant filter applied
      - Otherwise: case-insensitive substring match in EITHER direction
        (record plant contains filter value, OR filter value contains record plant)
    This avoids missing records when the UI sends "PLT-GP1" but the JSON stores
    "plt-gp1", "PLT_GP1", "GP1", etc.
    """
    plant_filter = (plant or "").strip().upper()
    # Treat "ALL" / "ALL PLANTS" / empty as "no filter"
    skip_plant = not plant_filter or plant_filter in ("ALL", "ALL PLANTS", "-", "—")

    out = []
    for r in records:
        if r["date"] is None:
            continue
        if start and r["date"] < start:
            continue
        if end and r["date"] > end:
            continue
        if not skip_plant:
            rec_plant = str(r["plant"]).strip().upper()
            # Accept if either string contains the other (handles prefix/suffix variants)
            if plant_filter not in rec_plant and rec_plant not in plant_filter:
                continue
        out.append(r)
    return sorted(out, key=lambda x: (x["date"], x["machine"]))


def filter_records_debug(rca_dir, start: date, end: date, plant: Optional[str] = None) -> dict:
    """Diagnostic: shows exactly why each record passes or fails the filter.

    Usage in Python shell:
        import report_generator as RPT, pprint, datetime
        pprint.pprint(RPT.filter_records_debug(
            "./rca_output",
            datetime.date(2026,1,1),
            datetime.date(2026,12,31),
            plant=None   # or "PLT-GP1"
        ))
    """
    records = load_records(rca_dir)
    plant_filter = (plant or "").strip().upper()
    skip_plant = not plant_filter or plant_filter in ("ALL", "ALL PLANTS", "-", "—")
    result = {"total_files": len(records), "passed": [], "rejected": []}
    for r in records:
        reason = None
        if r["date"] is None:
            reason = "no_date"
        elif start and r["date"] < start:
            reason = f"date_before_start ({r['date']} < {start})"
        elif end and r["date"] > end:
            reason = f"date_after_end ({r['date']} > {end})"
        elif not skip_plant:
            rec_plant = str(r["plant"]).strip().upper()
            if plant_filter not in rec_plant and rec_plant not in plant_filter:
                reason = f"plant_mismatch (record='{r['plant']}' filter='{plant}')"
        entry = {"file": r["file"], "date": str(r["date"]), "plant": r["plant"],
                 "machine": r["machine"]}
        if reason:
            entry["reason"] = reason
            result["rejected"].append(entry)
        else:
            result["passed"].append(entry)
    return result


# ─────────────────────────────────────────────────────────────────────────────
# Aggregation
# ─────────────────────────────────────────────────────────────────────────────
def _kpi_evidence(agg) -> tuple:
    """Last KPI tile: share of evidence-backed cards (grounded RCA) or old average AI confidence."""
    b = agg.get("badges") or {}
    if b:
        return "KB-backed cards", f"{b.get('KB-BACKED', 0)} of {agg['total']}"
    return "Avg AI confidence", (f"{agg['avg_conf']:.0f}%" if agg.get("avg_conf") is not None else "—")


def aggregate(records) -> dict:
    by_machine: dict[str, int] = {}
    downtime_machine: dict[str, float] = {}
    by_severity: dict[str, int] = {}
    by_alarm: dict[str, int] = {}
    total_downtime = 0.0
    confs: list[float] = []
    badges: dict[str, int] = {}

    for r in records:
        by_machine[r["machine"]]   = by_machine.get(r["machine"], 0) + 1
        by_severity[r["severity"]] = by_severity.get(r["severity"], 0) + 1
        by_alarm[r["alarm"]]       = by_alarm.get(r["alarm"], 0) + 1
        if isinstance(r["downtime"], (int, float)):
            total_downtime += float(r["downtime"])
            downtime_machine[r["machine"]] = \
                downtime_machine.get(r["machine"], 0.0) + float(r["downtime"])
        if r["conf_pct"] is not None:
            confs.append(r["conf_pct"])
        if r.get("badge"):
            badges[r["badge"]] = badges.get(r["badge"], 0) + 1

    crit_high = by_severity.get("CRITICAL", 0) + by_severity.get("HIGH", 0)

    # ── Executive intelligence: priority ranking, recurring issues, trends ──
    priority_ranking = _rank_priorities(records)
    recurring = _recurring_issues(records)
    escalating = _escalating_machines(records)

    return {
        "total":            len(records),
        "machines":         len(by_machine),
        "total_downtime":   total_downtime,
        "crit_high":        crit_high,
        "avg_conf":         round(sum(confs) / len(confs), 1) if confs else None,
        "badges":           badges,
        "by_machine":       dict(sorted(by_machine.items(),
                                        key=lambda x: x[1], reverse=True)),
        "downtime_machine": dict(sorted(downtime_machine.items(),
                                        key=lambda x: x[1], reverse=True)),
        "by_severity":      by_severity,
        "by_alarm":         by_alarm,
        "priority_ranking": priority_ranking,
        "recurring_issues": recurring,
        "escalating_machines": escalating,
    }


_SEVERITY_WEIGHT = {"CRITICAL": 4, "HIGH": 3, "MEDIUM": 2, "LOW": 1, "UNKNOWN": 1}


def sort_by_criticality(records) -> list:
    """Most critical first: severity (CRITICAL > HIGH > MEDIUM > LOW), then priority score,
    then newest date. Used for the incident sections of the reports."""
    def key(r):
        try:
            prio = float(r.get("priority_score") or 0)
        except (TypeError, ValueError):
            prio = 0.0
        d = r.get("date")
        return (-_SEVERITY_WEIGHT.get(str(r.get("severity") or "").upper(), 0), -prio,
                -(d.toordinal() if d else 0))
    return sorted(records, key=key)


def _rank_priorities(records) -> list[dict]:
    """
    Rank incidents for the management summary. Score combines the AI's own
    priority_score (if present), severity weight, alarm frequency and downtime.
    Returns the top few, each with a plain-language one-liner.
    """
    scored = []
    for r in records:
        sev_w = _SEVERITY_WEIGHT.get(r.get("severity", "UNKNOWN"), 1)
        ai_prio = r.get("priority_score")
        ai_prio = float(ai_prio) if isinstance(ai_prio, (int, float)) else sev_w * 2
        cnt = r.get("alarm_count") or 0
        dt = r.get("downtime") if isinstance(r.get("downtime"), (int, float)) else 0
        score = ai_prio * 2 + sev_w * 2 + min(cnt, 20) * 0.2 + min(dt, 24) * 0.3
        scored.append((score, r))
    scored.sort(key=lambda x: x[0], reverse=True)

    out = []
    for score, r in scored[:5]:
        summary = r.get("management_summary") or r.get("summary") or ""
        out.append({
            "machine": r["machine"],
            "date": r["date_str"],
            "severity": r["severity"],
            "usecase": r.get("usecase") or r.get("alarm"),
            "score": round(score, 1),
            "summary": summary,
            "downtime": r.get("downtime"),
        })
    return out


def _recurring_issues(records, min_repeats: int = 3) -> list[dict]:
    """Flag machine+usecase pairs that appear repeatedly across the range."""
    groups: dict[tuple, list] = {}
    for r in records:
        key = (r["machine"], r.get("usecase") or r.get("alarm"))
        groups.setdefault(key, []).append(r)
    out = []
    for (machine, usecase), items in groups.items():
        if len(items) >= min_repeats:
            dates = sorted([i["date"] for i in items if i["date"]])
            out.append({
                "machine": machine,
                "usecase": usecase,
                "count": len(items),
                "first_seen": dates[0].isoformat() if dates else "—",
                "last_seen": dates[-1].isoformat() if dates else "—",
            })
    out.sort(key=lambda x: x["count"], reverse=True)
    return out


def _escalating_machines(records) -> list[dict]:
    """
    Compare first half vs second half of the date range per machine to spot
    machines whose alarm frequency is increasing.
    """
    dated = [r for r in records if r["date"]]
    if len(dated) < 4:
        return []
    dates = sorted({r["date"] for r in dated})
    mid = dates[len(dates) // 2]

    first: dict[str, int] = {}
    second: dict[str, int] = {}
    for r in dated:
        if r["date"] < mid:
            first[r["machine"]] = first.get(r["machine"], 0) + 1
        else:
            second[r["machine"]] = second.get(r["machine"], 0) + 1

    out = []
    for machine in set(list(first) + list(second)):
        p, n = first.get(machine, 0), second.get(machine, 0)
        if n > p and n >= 2:
            out.append({"machine": machine, "prior_count": p, "recent_count": n,
                        "trend": "increasing"})
    out.sort(key=lambda x: x["recent_count"] - x["prior_count"], reverse=True)
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Charts  (matplotlib → base64 PNG)
# ─────────────────────────────────────────────────────────────────────────────
def _fig_to_b64(fig, transparent=True) -> str:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=150, bbox_inches="tight",
                transparent=transparent, facecolor="none")
    plt.close(fig)
    buf.seek(0)
    return "data:image/png;base64," + base64.b64encode(buf.read()).decode()


def _style_ax(ax):
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(LINE)
    ax.tick_params(colors=INK_SUB, labelsize=10, length=0)
    ax.title.set_color(INK)


def chart_incidents_by_machine(agg) -> Optional[str]:
    data = agg["by_machine"]
    if not data:
        return None
    machines = list(data.keys())[::-1]
    vals     = list(data.values())[::-1]
    fig, ax = plt.subplots(figsize=(6.4, max(2.0, 0.52 * len(machines) + 0.8)))
    bars = ax.barh(machines, vals, color=ACCENT, height=0.6, zorder=3)
    ax.bar_label(bars, padding=5, color=INK_SUB, fontsize=10, fontweight="bold")
    ax.set_xlim(0, max(vals) * 1.18)
    ax.set_xticks([])
    _style_ax(ax)
    ax.spines["bottom"].set_visible(False)
    fig.patch.set_alpha(0)
    return _fig_to_b64(fig)


def chart_severity_donut(agg) -> Optional[str]:
    data = {k: v for k, v in agg["by_severity"].items() if v}
    if not data:
        return None
    order   = ["CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN"]
    labels  = [k for k in order if k in data]
    sizes   = [data[k] for k in labels]
    colors  = [SEV_COLORS[k] for k in labels]
    fig, ax = plt.subplots(figsize=(4.6, 3.6))
    wedges, _ = ax.pie(sizes, colors=colors, startangle=90,
                       wedgeprops=dict(width=0.42, edgecolor=PAPER, linewidth=3))
    ax.text(0, 0.12, str(sum(sizes)), ha="center", va="center",
            fontsize=30, fontweight="bold", color=INK)
    ax.text(0, -0.26, "incidents", ha="center", va="center",
            fontsize=11, color=INK_SUB)
    ax.legend(wedges, [f"{l.title()} · {data[l]}" for l in labels],
              loc="center left", bbox_to_anchor=(1.0, 0.5), frameon=False,
              fontsize=10, labelcolor=INK_SUB)
    ax.set_aspect("equal")
    fig.patch.set_alpha(0)
    return _fig_to_b64(fig)


def chart_downtime(agg) -> Optional[str]:
    data = {k: v for k, v in agg["downtime_machine"].items() if v and v > 0}
    if not data:
        return None   # nothing estimated: no empty "0h" chart
    machines = list(data.keys())
    vals     = list(data.values())
    fig, ax = plt.subplots(figsize=(6.4, 3.0))
    bars = ax.bar(machines, vals, color=ACCENT_SOFT, width=0.6, zorder=3)
    ax.bar_label(bars, fmt="%.0fh", padding=4, color=INK_SUB,
                 fontsize=10, fontweight="bold")
    ax.set_ylim(0, max(vals) * 1.22)
    ax.set_yticks([])
    plt.setp(ax.get_xticklabels(), rotation=20, ha="right")
    _style_ax(ax)
    ax.spines["left"].set_visible(False)
    fig.patch.set_alpha(0)
    return _fig_to_b64(fig)


def chart_timeline(records) -> Optional[str]:
    pts = [(r["date"], r["severity"]) for r in records if r["date"]]
    if not pts:
        return None
    pts.sort(key=lambda x: x[0])
    xs  = [p[0] for p in pts]
    ys  = [1] * len(pts)
    cls = [SEV_COLORS.get(p[1], INK_DIM) for p in pts]
    fig, ax = plt.subplots(figsize=(6.8, 1.7))
    ax.hlines(1, min(xs), max(xs), color=LINE, linewidth=2, zorder=1)
    ax.scatter(xs, ys, c=cls, s=170, zorder=3, edgecolors=PAPER, linewidths=2)
    ax.set_yticks([])
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_visible(False)
    ax.spines["bottom"].set_color(LINE)
    ax.tick_params(colors=INK_SUB, labelsize=9, length=0)
    fig.autofmt_xdate(rotation=20)
    fig.patch.set_alpha(0)
    return _fig_to_b64(fig)


def build_charts(records, agg) -> dict:
    return {
        "machine":  chart_incidents_by_machine(agg),
        "severity": chart_severity_donut(agg),
        "downtime": chart_downtime(agg),
        "timeline": chart_timeline(records),
    }


# ─────────────────────────────────────────────────────────────────────────────
# HTML report  (self-contained, print-ready)
# ─────────────────────────────────────────────────────────────────────────────
def _esc(x) -> str:
    return html.escape(str(x))


def _sev_chip(sev) -> str:
    c = SEV_COLORS.get(str(sev).upper(), INK_DIM)
    return (f"<span class='chip' style='color:{c};background:{c}1a;"
            f"border:1px solid {c}40'>{_esc(str(sev).title())}</span>")


def _ul(items, cls="lst") -> str:
    if not items:
        return "<p class='muted'>None recorded.</p>"
    lis = "".join(f"<li>{_esc(i)}</li>" for i in items)
    return f"<ul class='{cls}'>{lis}</ul>"


def _img_tag(src, alt="", cls="") -> str:
    return f"<img class='{cls}' alt='{_esc(alt)}' src='{src}'/>" if src else ""


def _incident_image_datauri(path) -> Optional[str]:
    """Base64-encode a saved anomaly-image PNG for embedding in the report.

    Each backfilled/analysed machine now has its anomaly image saved next
    to its rca_*.json (see machine_rca_pipeline.py). This turns that file
    path into an inline data-URI so build_html/build_pdf can show it per
    incident, the same way the live single-day dashboard shows it in its
    "Anomaly image" tab.
    """
    if not path:
        return None
    try:
        with open(path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("ascii")
        return f"data:image/png;base64,{b64}"
    except Exception:
        return None


def _steps_table_html(steps: list) -> str:
    """Render the structured 'what to do now' steps as a table."""
    if not steps:
        return "<p class='muted'>No specific steps recorded - inspect the machine.</p>"
    rows = ""
    for s in steps:
        tm = f"{s['time_minutes']} min" if s.get("time_minutes") not in ("", None) else "-"
        tool = _esc(s.get("tool") or "-")
        rows += (f"<tr><td class='step-n'>{_esc(s.get('step',''))}</td>"
                 f"<td>{_esc(s.get('action',''))}</td>"
                 f"<td>{tool}</td><td>{_esc(tm)}</td></tr>")
    return (
        "<table class='steps-table'><thead><tr>"
        "<th>#</th><th>What to do</th><th>Tool</th><th>Time</th>"
        "</tr></thead><tbody>" + rows + "</tbody></table>"
    )


def _pm_table_html(pm: list) -> str:
    if not pm:
        return "<p class='muted'>No preventive tasks recorded.</p>"
    rows = ""
    for p in pm:
        rows += f"<tr><td>{_esc(p.get('task',''))}</td><td>{_esc(p.get('frequency') or '-')}</td></tr>"
    return ("<table class='steps-table'><thead><tr><th>Task</th><th>How often</th>"
            "</tr></thead><tbody>" + rows + "</tbody></table>")


def _build_exec_summary_html(agg: dict) -> str:
    """Management-facing summary: top priorities, recurring issues, escalations."""
    prio = agg.get("priority_ranking", [])
    recurring = agg.get("recurring_issues", [])
    escalating = agg.get("escalating_machines", [])
    if not (prio or recurring or escalating):
        return ""

    parts = ["<div class='sec-title'>Executive summary</div>",
             "<div class='exec-box'>"]

    if prio:
        parts.append("<div class='exec-sub'>Top priorities</div>")
        parts.append("<table class='steps-table'><thead><tr>"
                     "<th>#</th><th>Machine</th><th>Issue</th><th>Severity</th><th>Date</th>"
                     "</tr></thead><tbody>")
        for idx, p in enumerate(prio, 1):
            parts.append(
                f"<tr><td class='step-n'>{idx}</td><td><b>{_esc(p['machine'])}</b></td>"
                f"<td>{_esc(p.get('summary') or p.get('usecase') or '-')}</td>"
                f"<td>{_sev_chip(p['severity'])}</td><td>{_esc(p['date'])}</td></tr>"
            )
        parts.append("</tbody></table>")

    if recurring:
        parts.append("<div class='exec-sub'>Recurring issues (same machine + problem repeating)</div><ul class='lst'>")
        for rc in recurring:
            parts.append(
                f"<li><b>{_esc(rc['machine'])}</b> - {_esc(rc['usecase'])}: "
                f"seen {rc['count']} times ({_esc(rc['first_seen'])} to {_esc(rc['last_seen'])})</li>"
            )
        parts.append("</ul>")

    if escalating:
        parts.append("<div class='exec-sub'>Machines getting worse over this period</div><ul class='lst'>")
        for e in escalating:
            parts.append(
                f"<li><b>{_esc(e['machine'])}</b>: alarms rose from {e['prior_count']} "
                f"to {e['recent_count']} - trend {_esc(e['trend'])}</li>"
            )
        parts.append("</ul>")

    parts.append("</div>")
    return "\n".join(parts)


def _likely_html(r: dict) -> str:
    lc = r.get("likely_cause") or {}
    if not lc.get("cause"):
        return ""
    alts = "".join(f"<li>{_esc(a.get('cause',''))}"
                   + (f" <span class='muted'>- check: {_esc(a.get('how_to_verify'))}</span>" if a.get("how_to_verify") else "")
                   + "</li>" for a in r.get("alternative_causes") or [])
    urg = "".join(f"<li>{_esc(x)}</li>" for x in r.get("urgency_reasons") or [])
    draft = (" <span class='chip' style='background:#fef3c7;color:#92400e'>Draft KB</span>"
             if r.get("kb_status") == "draft" else "")
    return (
        "<div class='likely-box' style='background:#f0fdf4;border:1px solid #bbf7d0;border-radius:10px;"
        "padding:11px 14px;margin-bottom:14px;font-size:13.5px;color:#14532d'>"
        f"<div style='font-weight:800;font-size:11px;text-transform:uppercase;color:#15803d'>"
        f"{_esc(lc.get('label') or 'Likely cause')}{draft}</div>"
        f"<div style='font-weight:700;margin:3px 0'>{_esc(lc.get('cause'))}</div>"
        + (f"<div><b>How to confirm:</b> {_esc(lc.get('how_to_verify'))}</div>" if lc.get("how_to_verify") else "")
        + (f"<div><b>Fix if confirmed:</b> {_esc(lc.get('how_to_fix'))}</div>" if lc.get("how_to_fix") else "")
        + (f"<div style='margin-top:6px'><b>Other possible causes:</b><ul class='lst'>{alts}</ul></div>" if alts else "")
        + (f"<div style='margin-top:6px'><b>Why this urgency:</b><ul class='lst'>{urg}</ul></div>" if urg else "")
        + "</div>")


def _build_incident_html(i: int, r: dict) -> str:
    """One incident rendered in three plain-language layers."""
    ev_lbl = _esc(_evidence_label(r))
    dt_lbl = _esc(_downtime_label(r))
    prio = r.get("priority_score")
    prio_badge = (f"<span class='prio-badge'>Priority {_esc(prio)}/10</span>"
                  if prio not in (None, "") else "")
    _img_uri  = _incident_image_datauri(r.get("image"))
    _img_alt  = f"{r['machine']} anomaly chart"
    _img_html = (f"<div class='inc-image'>{_img_tag(_img_uri, _img_alt, 'inc-image-img')}</div>"
                 if _img_uri else "")

    # Management one-liner
    mgmt = r.get("management_summary") or r.get("summary") or ""
    mgmt_html = (f"<div class='mgmt-box'><span class='lbl'>For management</span> {_esc(mgmt)}</div>"
                 if mgmt else "")

    # Understanding-the-problem blocks (only render what exists)
    def block(title, text):
        return (f"<div class='inc-block'><h4>{title}</h4><p>{_esc(text)}</p></div>"
                if text else "")

    understand = "".join([
        block("What happened", r.get("what_happened")),
        block("Why the alarm was raised", r.get("why_alarm")),
        block("What went wrong", r.get("summary")),
        block("How to read the chart", r.get("chart_explanation")),
        block("What happens if not fixed", r.get("risk")),
        block("How the monitoring system detected this", r.get("how_detected")),
    ])

    # Cross-alarm note
    cross = r.get("cross_alarm_note") or ""
    corr_list = r.get("correlated_alarms") or []
    cross_html = ""
    if cross or corr_list:
        items = "".join(f"<li>{_esc(x)}</li>" for x in _corr_summary(corr_list))
        cross_html = (
            "<div class='inc-block'><h4>Other alarms on this machine</h4>"
            f"<p>{_esc(cross)}</p>"
            + (f"<ul class='lst'>{items}</ul>" if items else "")
            + "</div>"
        )

    # Standards check
    stds = r.get("standards") or []
    std_html = ""
    if stds:
        items = "".join(
            f"<li>(Spec #{_esc(s.get('id',''))}) {_esc(s.get('text',''))}</li>" for s in stds
        )
        std_html = ("<div class='inc-block'><h4>Machine standards to verify (MSIL)</h4>"
                    f"<ul class='lst'>{items}</ul></div>")

    return f"""
    <section class='incident'>
      <div class='inc-head'>
        <div class='inc-id'>{i:02d}</div>
        <div class='inc-meta'>
          <div class='inc-machine'>{_esc(r['machine'])} {_sev_chip(r['severity'])} {prio_badge}</div>
          <div class='inc-sub'>{_esc(r['date_str'])} &nbsp;·&nbsp;
            {_esc(r.get('usecase') or r['alarm'])} &nbsp;·&nbsp; {_esc(r['plant'])}
            &nbsp;·&nbsp; {ev_lbl} &nbsp;·&nbsp; {dt_lbl}</div>
        </div>
      </div>
      <div class='inc-body'>
        {mgmt_html}
        <div class='inc-fail'><span class='lbl'>Fault</span>
          <span>{_esc(r['failure_mode'])}</span></div>
        {_likely_html(r)}
        {_img_html}

        <div class='layer-title'>Understanding the problem</div>
        {understand}
        {cross_html}
        <div class='inc-block'><h4>What we see in the chart</h4>{_ul(r['visual'])}</div>
        {std_html}

        <div class='layer-title'>What to do now</div>
        {_steps_table_html(r.get('steps'))}
        <div class='inc-block'><h4>Safety reminders</h4>{_ul(r['safety'])}</div>

        <div class='layer-title'>Preventive maintenance</div>
        {_pm_table_html(r.get('preventive_struct'))}
      </div>
    </section>"""


def build_html(records, agg, charts, meta) -> str:
    records = sort_by_criticality(records)
    start = meta.get("start"); end = meta.get("end")
    plant = meta.get("plant") or "All plants"
    gen   = meta.get("generated") or datetime.now().strftime("%Y-%m-%d %H:%M")
    rng   = (f"{start.isoformat()} → {end.isoformat()}"
             if start and end else "All dates")

    # ── Data coverage note — transparency about how complete the underlying
    # archive is for the selected range, so a thin report is immediately
    # understood as a data-coverage gap rather than a broken report. ──
    coverage = meta.get("coverage") or data_coverage(records, start, end)
    coverage_html = ""
    if coverage.get("days_total"):
        coverage_html = (
            f"<div class='coverage-note'>"
            f"📊 Data available for <b>{coverage['days_with_data']} of "
            f"{coverage['days_total']}</b> days in the selected range."
            f"</div>"
        )

    last_l, last_v = _kpi_evidence(agg)
    downtime = f"{agg['total_downtime']:.0f}h" if agg["total_downtime"] else "Not estimated"

    kpis = [
        ("Total incidents", agg["total"],     ACCENT),
        ("Machines affected", agg["machines"], "#0ea5e9"),
        ("High / critical", agg["crit_high"],  SEV_COLORS["HIGH"]),
        ("Est. downtime", downtime,            "#f59e0b"),
        (last_l, last_v,                       "#8b5cf6"),
    ]
    kpi_html = "".join(
        f"<div class='kpi'><div class='kpi-v' style='color:{c}'>{_esc(v)}</div>"
        f"<div class='kpi-l'>{_esc(l)}</div></div>"
        for l, v, c in kpis
    )

    charts_html = ""
    chart_blocks = [
        ("Incidents by machine", charts.get("machine")),
        ("Severity distribution", charts.get("severity")),
        ("Estimated downtime by machine (hours)", charts.get("downtime")),
        ("Incident timeline", charts.get("timeline")),
    ]
    cards = [(t, c) for t, c in chart_blocks if c]
    for title_, src in cards:
        charts_html += (
            f"<div class='chart-card'><div class='chart-title'>{_esc(title_)}</div>"
            f"{_img_tag(src, title_, 'chart-img')}</div>"
        )

    # ── Executive summary block (management view) ──
    exec_html = _build_exec_summary_html(agg)

    # ── per-incident detail sections (three-layer, plain language) ──
    incidents_html = ""
    for i, r in enumerate(records, 1):
        incidents_html += _build_incident_html(i, r)

    if not records:
        incidents_html = ("<div class='empty'>No incidents found in this date "
                          "range. Try widening the dates.</div>")

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>AugMaint Report · {_esc(rng)}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700;800;900&family=JetBrains+Mono:wght@500&display=swap" rel="stylesheet">
<style>
  :root{{
    --accent:{ACCENT}; --ink:{INK}; --sub:{INK_SUB}; --dim:{INK_DIM};
    --line:{LINE}; --paper:{PAPER}; --panel:{PANEL};
  }}
  *{{box-sizing:border-box;margin:0;padding:0}}
  body{{font-family:'Inter',system-ui,sans-serif;color:var(--ink);
    background:#eef2f8;line-height:1.55;-webkit-font-smoothing:antialiased}}
  .page{{max-width:1080px;margin:0 auto;padding:40px 20px 80px}}
  .mono{{font-family:'JetBrains Mono',monospace}}
  .muted{{color:var(--dim)}}

  /* ── cover ── */
  .cover{{background:linear-gradient(135deg,#0b1220 0%,#15233f 55%,#1e3a8a 130%);
    color:#fff;border-radius:24px;padding:44px 46px;position:relative;
    overflow:hidden;box-shadow:0 30px 60px -28px rgba(15,23,42,.5)}}
  .cover::after{{content:"";position:absolute;right:-80px;top:-80px;width:320px;
    height:320px;border-radius:50%;
    background:radial-gradient(circle,rgba(59,130,246,.45),transparent 70%)}}
  .brand{{display:flex;align-items:center;gap:14px;position:relative;z-index:1}}
  .brand-mark{{width:46px;height:46px;border-radius:13px;display:grid;
    place-items:center;font-size:24px;
    background:linear-gradient(135deg,#3b82f6,#2563eb);
    box-shadow:0 8px 22px -6px rgba(37,99,235,.7)}}
  .brand-name{{font-size:19px;font-weight:800;letter-spacing:.2px}}
  .brand-sub{{font-size:12px;color:#9fb6e8;font-weight:600;letter-spacing:1.4px;
    text-transform:uppercase}}
  .cover h1{{font-size:34px;font-weight:800;margin:26px 0 10px;
    letter-spacing:-.5px;position:relative;z-index:1}}
  .cover .meta{{display:flex;flex-wrap:wrap;gap:10px;position:relative;z-index:1;
    margin-top:6px}}
  .pill{{background:rgba(255,255,255,.1);border:1px solid rgba(255,255,255,.16);
    padding:7px 14px;border-radius:999px;font-size:12.5px;font-weight:600;
    color:#dbeafe}}
  .pill b{{color:#fff}}
  .coverage-note{{margin-top:14px;position:relative;z-index:1;
    background:rgba(255,255,255,.08);border:1px solid rgba(255,255,255,.18);
    border-radius:10px;padding:9px 14px;font-size:12.5px;color:#dbeafe;
    display:inline-block}}
  .coverage-note b{{color:#fff}}

  /* ── KPIs ── */
  .kpis{{display:grid;grid-template-columns:repeat(5,1fr);gap:14px;margin:24px 0 8px}}
  .kpi{{background:var(--paper);border:1px solid var(--line);border-radius:16px;
    padding:18px 16px;text-align:center;
    box-shadow:0 10px 24px -20px rgba(15,23,42,.5)}}
  .kpi-v{{font-size:26px;font-weight:800;letter-spacing:-.5px}}
  .kpi-l{{font-size:11px;font-weight:600;color:var(--sub);margin-top:5px;
    text-transform:uppercase;letter-spacing:.6px}}

  /* ── section headings ── */
  .sec-title{{font-size:13px;font-weight:800;color:var(--accent);
    text-transform:uppercase;letter-spacing:1.4px;margin:38px 0 16px;
    display:flex;align-items:center;gap:10px}}
  .sec-title::before{{content:"";width:22px;height:3px;border-radius:3px;
    background:var(--accent)}}

  /* ── charts ── */
  .charts{{display:grid;grid-template-columns:1fr 1fr;gap:16px}}
  .chart-card{{background:var(--paper);border:1px solid var(--line);
    border-radius:18px;padding:20px 22px;
    box-shadow:0 12px 30px -24px rgba(15,23,42,.5)}}
  .chart-title{{font-size:13.5px;font-weight:700;color:var(--ink);margin-bottom:10px}}
  .chart-img{{width:100%;height:auto;display:block}}

  /* ── incidents ── */
  .incident{{background:var(--paper);border:1px solid var(--line);
    border-radius:18px;padding:0;margin-bottom:18px;overflow:hidden;
    box-shadow:0 14px 34px -26px rgba(15,23,42,.55)}}
  .inc-head{{display:flex;gap:16px;align-items:center;padding:20px 24px;
    background:var(--panel);border-bottom:1px solid var(--line)}}
  .inc-id{{width:40px;height:40px;border-radius:12px;flex:none;display:grid;
    place-items:center;font-weight:800;color:#fff;font-size:15px;
    background:linear-gradient(135deg,#3b82f6,#2563eb)}}
  .inc-machine{{font-size:18px;font-weight:800;display:flex;align-items:center;gap:10px}}
  .inc-sub{{font-size:12.5px;color:var(--sub);margin-top:3px}}
  .chip{{font-size:11px;font-weight:700;padding:3px 10px;border-radius:999px;
    text-transform:uppercase;letter-spacing:.5px}}
  .inc-body{{padding:22px 24px}}
  .inc-summary{{font-size:14.5px;color:#1e293b;margin-bottom:14px}}
  .inc-fail{{display:flex;gap:10px;align-items:baseline;font-size:13.5px;
    margin-bottom:18px;padding:11px 14px;background:#fff7ed;
    border:1px solid #fed7aa;border-radius:12px;color:#9a3412}}
  .inc-fail .lbl{{font-weight:800;text-transform:uppercase;font-size:10.5px;
    letter-spacing:.7px;color:#c2410c;flex:none}}
  .inc-image{{margin-bottom:18px}}
  .inc-image-img{{width:100%;max-width:520px;border-radius:12px;
    border:1px solid var(--line);display:block}}
  .inc-grid{{display:grid;grid-template-columns:1fr 1fr;gap:22px 30px}}
  /* v3 plain-language layout */
  .exec-box{{background:var(--paper);border:1px solid var(--line);border-radius:16px;
    padding:20px 22px;box-shadow:0 12px 30px -24px rgba(15,23,42,.5)}}
  .exec-sub{{font-size:13px;font-weight:800;color:var(--ink);margin:14px 0 8px}}
  .exec-sub:first-child{{margin-top:0}}
  .mgmt-box{{background:#eff6ff;border:1px solid #bfdbfe;border-radius:12px;
    padding:12px 14px;margin-bottom:14px;font-size:14px;color:#1e3a8a}}
  .mgmt-box .lbl{{font-weight:800;text-transform:uppercase;font-size:10.5px;
    letter-spacing:.7px;color:#2563eb;margin-right:6px}}
  .prio-badge{{font-size:11px;font-weight:800;padding:3px 10px;border-radius:999px;
    background:#fef3c7;color:#92400e;border:1px solid #fcd34d}}
  .layer-title{{font-size:12.5px;font-weight:800;color:var(--accent);
    text-transform:uppercase;letter-spacing:1px;margin:20px 0 10px;
    padding-bottom:6px;border-bottom:2px solid var(--line)}}
  .inc-block{{margin-bottom:12px}}
  .inc-block h4{{font-size:12.5px;font-weight:800;color:var(--ink);margin-bottom:5px}}
  .inc-block p{{font-size:13.5px;color:#334155}}
  .steps-table{{width:100%;border-collapse:collapse;font-size:13px;margin-bottom:10px}}
  .steps-table th{{text-align:left;background:var(--panel);color:var(--sub);
    font-size:11px;text-transform:uppercase;letter-spacing:.5px;padding:8px 10px;
    border-bottom:1px solid var(--line)}}
  .steps-table td{{padding:8px 10px;border-bottom:1px solid var(--line);color:#334155}}
  .steps-table .step-n{{font-weight:800;color:var(--accent);width:34px}}
  .inc-col h4{{font-size:12.5px;font-weight:800;color:var(--ink);margin-bottom:8px}}
  .lst{{list-style:none}}
  .lst li{{position:relative;padding:4px 0 4px 18px;font-size:13px;color:#334155}}
  .lst li::before{{content:"";position:absolute;left:0;top:11px;width:6px;height:6px;
    border-radius:50%;background:var(--accent)}}
  .empty{{text-align:center;padding:60px;color:var(--dim);font-size:15px;
    background:var(--paper);border:1px dashed var(--line);border-radius:18px}}

  .foot{{margin-top:40px;padding-top:18px;border-top:1px solid var(--line);
    font-size:12px;color:var(--dim);display:flex;justify-content:space-between;
    flex-wrap:wrap;gap:8px}}

  /* ── floating print button ── */
  .printbtn{{position:fixed;right:26px;bottom:26px;z-index:50;border:none;
    cursor:pointer;font-family:inherit;font-weight:700;font-size:14px;color:#fff;
    padding:13px 22px;border-radius:999px;
    background:linear-gradient(135deg,#3b82f6,#2563eb);
    box-shadow:0 14px 30px -10px rgba(37,99,235,.7)}}
  .printbtn:hover{{filter:brightness(1.08)}}

  @media print{{
    body{{background:#fff}} .page{{padding:0}} .printbtn{{display:none}}
    .incident,.chart-card,.kpi{{box-shadow:none}}
    .cover{{box-shadow:none}}
    .incident{{break-inside:avoid;page-break-inside:avoid}}
    .chart-card{{break-inside:avoid;page-break-inside:avoid}}
    .kpis{{break-inside:avoid;page-break-inside:avoid}}
    .charts{{break-inside:avoid;page-break-inside:avoid}}
    .sec-title{{break-after:avoid;page-break-after:avoid;break-before:auto}}
    .cover{{break-after:avoid;page-break-after:avoid}}
  }}
  @media (max-width:760px){{
    .kpis{{grid-template-columns:repeat(2,1fr)}}
    .charts,.inc-grid{{grid-template-columns:1fr}}
  }}
</style></head>
<body>
<div class="page">
  <header class="cover">
    <div class="brand">
      <div class="brand-mark">⚙️</div>
      <div>
        <div class="brand-name">AugMaint</div>
        <div class="brand-sub">Diagnostics Platform</div>
      </div>
    </div>
    <h1>Maintenance Diagnostics Report</h1>
    <div class="meta">
      <span class="pill">📅 Period&nbsp; <b>{_esc(rng)}</b></span>
      <span class="pill">🏭 Plant&nbsp; <b>{_esc(plant)}</b></span>
      <span class="pill">🧾 Incidents&nbsp; <b>{agg['total']}</b></span>
      <span class="pill">🕒 Generated&nbsp; <b>{_esc(gen)}</b></span>
    </div>
    {coverage_html}
  </header>

  <div class="kpis">{kpi_html}</div>

  {exec_html}

  <div class="sec-title">Overview</div>
  <div class="charts">{charts_html}</div>

  <div class="sec-title">Incident details</div>
  {incidents_html}

  <div class="foot">
    <span>AugMaint Diagnostics Platform · AI-assisted root-cause analysis</span>
    <span>Report generated {_esc(gen)}</span>
  </div>
</div>
<button class="printbtn" onclick="window.print()">🖨 Print / Save as PDF</button>
</body></html>"""


# ─────────────────────────────────────────────────────────────────────────────
# Per-machine "hand to the line technician" report (single incident)
# ─────────────────────────────────────────────────────────────────────────────
def find_record(rca_dir, machine: str, date_str: Optional[str] = None) -> Optional[dict]:
    """
    Find one incident record by machine (and optionally date). Used by the
    per-machine downloadable report endpoint. Matches machine case-insensitively
    and, when multiple exist, prefers the given date, else the most recent.
    """
    recs = [r for r in load_records(rca_dir)
            if str(r["machine"]).strip().lower() == str(machine).strip().lower()]
    if not recs:
        return None
    if date_str:
        exact = [r for r in recs if r["date_str"] == date_str]
        if exact:
            recs = exact
    recs.sort(key=lambda r: (r["date"] or date.min), reverse=True)
    return recs[0]


def build_incident_html(record: dict) -> str:
    """
    Standalone, print-ready HTML for ONE machine's incident. This is the report
    that gets handed to the man at the line - same three-layer plain-language
    structure as a full report, but focused on a single machine.
    """
    if not record:
        return "<html><body><h2>No data found for this machine.</h2></body></html>"

    machine = _esc(record["machine"])
    date_str = _esc(record["date_str"])
    plant = _esc(record["plant"])
    usecase = _esc(record.get("usecase") or record["alarm"])
    gen = datetime.now().strftime("%Y-%m-%d %H:%M")

    incident_body = _build_incident_html(1, record)

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>AugMaint - {machine} - {date_str}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800;900&display=swap" rel="stylesheet">
<style>
  :root{{--accent:{ACCENT};--ink:{INK};--sub:{INK_SUB};--dim:{INK_DIM};
    --line:{LINE};--paper:{PAPER};--panel:{PANEL}}}
  *{{box-sizing:border-box;margin:0;padding:0}}
  body{{font-family:'Inter',system-ui,sans-serif;color:var(--ink);
    background:#eef2f8;line-height:1.55}}
  .page{{max-width:820px;margin:0 auto;padding:32px 20px 80px}}
  .muted{{color:var(--dim)}}
  .cover{{background:linear-gradient(135deg,#0b1220,#1e3a8a);color:#fff;
    border-radius:18px;padding:26px 28px;margin-bottom:20px}}
  .cover h1{{font-size:24px;font-weight:800;margin-bottom:6px}}
  .cover .meta{{font-size:13px;color:#dbeafe}}
  .incident{{background:var(--paper);border:1px solid var(--line);border-radius:16px;
    overflow:hidden}}
  .inc-head{{display:flex;gap:14px;align-items:center;padding:18px 22px;
    background:var(--panel);border-bottom:1px solid var(--line)}}
  .inc-id{{width:38px;height:38px;border-radius:11px;flex:none;display:grid;
    place-items:center;font-weight:800;color:#fff;
    background:linear-gradient(135deg,#3b82f6,#2563eb)}}
  .inc-machine{{font-size:17px;font-weight:800;display:flex;align-items:center;gap:8px}}
  .inc-sub{{font-size:12.5px;color:var(--sub);margin-top:3px}}
  .chip{{font-size:11px;font-weight:700;padding:3px 10px;border-radius:999px;
    text-transform:uppercase;letter-spacing:.5px}}
  .inc-body{{padding:20px 22px}}
  .inc-fail{{display:flex;gap:10px;align-items:baseline;font-size:13.5px;
    margin-bottom:16px;padding:10px 14px;background:#fff7ed;border:1px solid #fed7aa;
    border-radius:10px;color:#9a3412}}
  .inc-fail .lbl{{font-weight:800;text-transform:uppercase;font-size:10.5px;
    letter-spacing:.7px;color:#c2410c}}
  .inc-image{{margin-bottom:16px}}
  .inc-image-img{{width:100%;max-width:640px;border-radius:10px;border:1px solid var(--line)}}
  .mgmt-box{{background:#eff6ff;border:1px solid #bfdbfe;border-radius:10px;
    padding:11px 14px;margin-bottom:14px;font-size:14px;color:#1e3a8a}}
  .mgmt-box .lbl{{font-weight:800;text-transform:uppercase;font-size:10.5px;
    color:#2563eb;margin-right:6px}}
  .prio-badge{{font-size:11px;font-weight:800;padding:3px 10px;border-radius:999px;
    background:#fef3c7;color:#92400e;border:1px solid #fcd34d}}
  .layer-title{{font-size:12.5px;font-weight:800;color:var(--accent);
    text-transform:uppercase;letter-spacing:1px;margin:18px 0 10px;
    padding-bottom:6px;border-bottom:2px solid var(--line)}}
  .inc-block{{margin-bottom:12px}}
  .inc-block h4{{font-size:12.5px;font-weight:800;margin-bottom:5px}}
  .inc-block p{{font-size:13.5px;color:#334155}}
  .lst{{list-style:none}}
  .lst li{{position:relative;padding:4px 0 4px 18px;font-size:13px;color:#334155}}
  .lst li::before{{content:"";position:absolute;left:0;top:11px;width:6px;height:6px;
    border-radius:50%;background:var(--accent)}}
  .steps-table{{width:100%;border-collapse:collapse;font-size:13px;margin-bottom:10px}}
  .steps-table th{{text-align:left;background:var(--panel);color:var(--sub);
    font-size:11px;text-transform:uppercase;padding:8px 10px;border-bottom:1px solid var(--line)}}
  .steps-table td{{padding:8px 10px;border-bottom:1px solid var(--line);color:#334155}}
  .steps-table .step-n{{font-weight:800;color:var(--accent);width:34px}}
  .printbtn{{position:fixed;right:24px;bottom:24px;border:none;cursor:pointer;
    font-family:inherit;font-weight:700;font-size:14px;color:#fff;padding:12px 20px;
    border-radius:999px;background:linear-gradient(135deg,#3b82f6,#2563eb)}}
  @media print{{body{{background:#fff}}.page{{padding:0}}.printbtn{{display:none}}
    .incident{{border:none}}}}
</style></head>
<body>
<div class="page">
  <div class="cover">
    <h1>Machine Report - {machine}</h1>
    <div class="meta">{usecase} &nbsp;·&nbsp; {date_str} &nbsp;·&nbsp; Plant {plant} &nbsp;·&nbsp; Generated {gen}</div>
  </div>
  {incident_body}
</div>
<button class="printbtn" onclick="window.print()">Print / Save as PDF</button>
</body></html>"""


def build_incident_pdf(record: dict) -> bytes:
    """Single-machine PDF for the line technician. Raises ImportError if no reportlab."""
    return build_pdf([record] if record else [],
                     aggregate([record] if record else []),
                     {}, {"start": record["date"] if record else None,
                          "end": record["date"] if record else None,
                          "plant": record.get("plant") if record else None,
                          "generated": datetime.now().strftime("%Y-%m-%d %H:%M"),
                          "single_machine": record.get("machine") if record else None})


# ─────────────────────────────────────────────────────────────────────────────
# PDF report  (reportlab — optional dependency)
# ─────────────────────────────────────────────────────────────────────────────
def pdf_available() -> bool:
    try:
        import reportlab  # noqa: F401
        return True
    except Exception:
        return False


def _b64_to_img(data_uri, target_w_mm):
    """Build a reportlab Image flowable from a base64 PNG data-URI."""
    from reportlab.platypus import Image as RLImage
    from reportlab.lib.units import mm
    from PIL import Image as PILImage
    b64 = data_uri.split(",", 1)[1]
    raw = base64.b64decode(b64)
    with PILImage.open(io.BytesIO(raw)) as im:
        iw, ih = im.size
    w = target_w_mm * mm
    h = w * (ih / float(iw))
    return RLImage(io.BytesIO(raw), width=w, height=h)


def build_pdf(records, agg, charts, meta) -> bytes:
    """Render a clean professional PDF. Raises ImportError if reportlab absent."""
    records = sort_by_criticality(records)
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.lib import colors
    from reportlab.platypus import (
        SimpleDocTemplate, Paragraph, Spacer, Image, Table, TableStyle,
        HRFlowable, KeepTogether,
    )
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

    start = meta.get("start"); end = meta.get("end")
    plant = meta.get("plant") or "All plants"
    gen   = meta.get("generated") or datetime.now().strftime("%Y-%m-%d %H:%M")
    rng   = (f"{start.isoformat()} to {end.isoformat()}"
             if start and end else "All dates")

    ACC = colors.HexColor(ACCENT)
    INKc = colors.HexColor(INK)
    SUBc = colors.HexColor(INK_SUB)
    LINEc = colors.HexColor(LINE)
    PANELc = colors.HexColor(PANEL)

    ss = getSampleStyleSheet()
    h1 = ParagraphStyle("h1", parent=ss["Title"], fontName="Helvetica-Bold",
                        fontSize=22, textColor=INKc, spaceAfter=2, leading=26)
    sub = ParagraphStyle("sub", parent=ss["Normal"], fontSize=10,
                         textColor=SUBc, spaceAfter=2)
    sec = ParagraphStyle("sec", parent=ss["Normal"], fontName="Helvetica-Bold",
                         fontSize=12, textColor=ACC, spaceBefore=14, spaceAfter=8)
    body = ParagraphStyle("body", parent=ss["Normal"], fontSize=9.5,
                          textColor=INKc, leading=14)
    bodb = ParagraphStyle("bodb", parent=body, fontName="Helvetica-Bold")
    small = ParagraphStyle("small", parent=ss["Normal"], fontSize=8.5,
                           textColor=SUBc, leading=12)
    bullet = ParagraphStyle("bullet", parent=body, leftIndent=10,
                            bulletIndent=0, fontSize=9, leading=13)

    def bullets(items):
        if not items:
            return [Paragraph("<i>None recorded.</i>", small)]
        return [Paragraph(f"• {_esc(x)}", bullet) for x in items]

    flow = []
    flow.append(Paragraph("AugMaint · Diagnostics Platform", sub))
    flow.append(Paragraph("Maintenance Diagnostics Report", h1))
    flow.append(Paragraph(
        f"Period: <b>{_esc(rng)}</b> &nbsp;|&nbsp; Plant: <b>{_esc(plant)}</b> "
        f"&nbsp;|&nbsp; Incidents: <b>{agg['total']}</b> &nbsp;|&nbsp; "
        f"Generated: {_esc(gen)}", sub))

    # ── Data coverage note — same transparency addition as the HTML report ──
    coverage = meta.get("coverage") or data_coverage(records, start, end)
    if coverage.get("days_total"):
        flow.append(Paragraph(
            f"📊 Data available for <b>{coverage['days_with_data']} of "
            f"{coverage['days_total']}</b> days in the selected range.", sub))

    flow.append(Spacer(1, 6))
    flow.append(HRFlowable(width="100%", thickness=1, color=LINEc))
    flow.append(Spacer(1, 10))

    # KPI table
    last_l, last_v = _kpi_evidence(agg)
    downtime = f"{agg['total_downtime']:.0f}h" if agg["total_downtime"] else "Not estimated"
    kpi_labels = ["Total incidents", "Machines", "High / critical",
                  "Est. downtime", last_l]
    kpi_vals   = [str(agg["total"]), str(agg["machines"]), str(agg["crit_high"]),
                  downtime, last_v]
    kstyle_v = ParagraphStyle("kv", parent=body, fontName="Helvetica-Bold",
                              fontSize=17, textColor=ACC, alignment=1)
    kstyle_l = ParagraphStyle("kl", parent=small, alignment=1)
    kpi_row = [[Paragraph(v, kstyle_v) for v in kpi_vals],
               [Paragraph(l, kstyle_l) for l in kpi_labels]]
    kt = Table(kpi_row, colWidths=[(170 * mm) / 5] * 5)
    kt.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), PANELc),
        ("BOX", (0, 0), (-1, -1), 0.5, LINEc),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.white),
        ("TOPPADDING", (0, 0), (-1, -1), 9),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    flow.append(kt)

    # Charts — two per row (skipped when there are none, e.g. single-machine reports)
    chart_imgs = [c for c in (charts.get("machine"), charts.get("severity"),
                              charts.get("downtime"), charts.get("timeline")) if c]
    if chart_imgs:
        flow.append(Paragraph("Overview", sec))
    row = []
    for src in chart_imgs:
        img = _b64_to_img(src, 82)
        row.append(img)
        if len(row) == 2:
            flow.append(Table([row], colWidths=[86 * mm, 86 * mm]))
            flow.append(Spacer(1, 6))
            row = []
    if row:
        flow.append(Table([row], colWidths=[86 * mm]))
        flow.append(Spacer(1, 6))

    # Incidents
    flow.append(Spacer(1, 6))
    flow.append(Paragraph("Incident details", sec))
    if not records:
        flow.append(Paragraph("No incidents found in this date range.", body))
    for i, r in enumerate(records, 1):
        sev_c = colors.HexColor(SEV_COLORS.get(r["severity"], INK_DIM))
        head = Table([[
            Paragraph(f"<b>{i:02d}  {_esc(r['machine'])}</b>",
                      ParagraphStyle("ih", parent=body, fontSize=12,
                                     textColor=colors.white)),
            Paragraph(f"<b>{_esc(r['severity'])}</b>",
                      ParagraphStyle("is", parent=body, fontSize=9,
                                     textColor=colors.white, alignment=2)),
        ]], colWidths=[120 * mm, 50 * mm])
        head.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (0, 0), ACC),
            ("BACKGROUND", (1, 0), (1, 0), sev_c),
            ("TOPPADDING", (0, 0), (-1, -1), 7),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
            ("LEFTPADDING", (0, 0), (-1, -1), 10),
            ("RIGHTPADDING", (0, 0), (-1, -1), 10),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ]))
        block = [
            head,
            Spacer(1, 4),
            Paragraph(
                f"{_esc(r['date_str'])} &nbsp;·&nbsp; {_esc(r.get('usecase') or r['alarm'])} "
                f"&nbsp;·&nbsp; {_esc(r['plant'])} &nbsp;·&nbsp; "
                f"{_esc(_evidence_label(r))} &nbsp;·&nbsp; {_esc(_downtime_label(r))}"
                + (" &nbsp;·&nbsp; <b>Draft KB</b>" if r.get("kb_status") == "draft" else ""),
                small),
            Spacer(1, 5),
        ]

        # Management one-liner
        if r.get("management_summary"):
            block.append(Paragraph(f"<b>For management:</b> {_esc(r['management_summary'])}", body))
            block.append(Spacer(1, 5))

        block.append(Paragraph(f"<b>Fault:</b> {_esc(r['failure_mode'])}", body))
        block.append(Spacer(1, 6))

        lc = r.get("likely_cause") or {}
        if lc.get("cause"):
            block.append(Paragraph(f"<b>{_esc(lc.get('label') or 'Likely cause')}:</b> {_esc(lc['cause'])}", body))
            if lc.get("how_to_verify"):
                block.append(Paragraph(f"<b>How to confirm:</b> {_esc(lc['how_to_verify'])}", body))
            alts = [a.get("cause", "") for a in r.get("alternative_causes") or [] if a.get("cause")]
            if alts:
                block.append(Paragraph("<b>Other possible causes:</b>", body))
                block.extend(bullets(alts))
            if r.get("urgency_reasons"):
                block.append(Paragraph("<b>Why this urgency:</b>", body))
                block.extend(bullets(r["urgency_reasons"]))
            block.append(Spacer(1, 6))
        head_n = len(block)   # keep only the header part together; the rest flows across pages

        # Per-incident anomaly image
        _img_uri = _incident_image_datauri(r.get("image"))
        if _img_uri:
            try:
                block.append(_b64_to_img(_img_uri, 90))
                block.append(Spacer(1, 6))
            except Exception:
                pass

        # Understanding-the-problem paragraphs (plain language, render if present)
        for label, key in (("What happened", "what_happened"),
                           ("Why the alarm was raised", "why_alarm"),
                           ("What went wrong", "summary"),
                           ("How to read the chart", "chart_explanation"),
                           ("What happens if not fixed", "risk"),
                           ("How the system detected this", "how_detected")):
            val = r.get(key)
            if val:
                block.append(Paragraph(f"<b>{label}:</b> {_esc(val)}", body))
                block.append(Spacer(1, 4))

        # Cross-alarm note
        if r.get("cross_alarm_note"):
            block.append(Paragraph(f"<b>Other alarms on this machine:</b> {_esc(r['cross_alarm_note'])}", body))
            corr = _corr_summary(r.get("correlated_alarms"))
            if corr:
                block.extend(bullets(corr))
            block.append(Spacer(1, 4))

        # What we see in the chart
        if r["visual"]:
            block.append(Paragraph("What we see in the chart", bodb))
            block.extend(bullets(r["visual"]))
            block.append(Spacer(1, 4))

        # Standards to verify (MSIL)
        if r.get("standards"):
            block.append(Paragraph("Machine standards to verify (MSIL)", bodb))
            block.extend(bullets([f"(Spec #{s.get('id')}) {s.get('text','')}" for s in r["standards"]]))
            block.append(Spacer(1, 4))

        # What to do now (structured steps)
        block.append(Paragraph("What to do now", bodb))
        steps = r.get("steps") or []
        if steps:
            for s in steps:
                tm = f" [{s['time_minutes']} min]" if s.get("time_minutes") not in ("", None) else ""
                tool = f" (tool: {s['tool']})" if s.get("tool") else ""
                block.append(Paragraph(f"{s.get('step','')}. {_esc(s.get('action',''))}{_esc(tool)}{_esc(tm)}", bullet))
        else:
            block.extend(bullets(r["actions"]))
        block.append(Spacer(1, 4))

        # Safety
        block.append(Paragraph("Safety reminders", bodb))
        block.extend(bullets(r["safety"]))
        block.append(Spacer(1, 4))

        # Preventive maintenance
        block.append(Paragraph("Preventive maintenance", bodb))
        pm_struct = r.get("preventive_struct") or []
        if pm_struct:
            block.extend(bullets([f"{p['task']} ({p['frequency']})" if p['frequency'] else p['task']
                                  for p in pm_struct]))
        else:
            block.extend(bullets(r["preventive"]))

        block.append(Spacer(1, 6))
        block.append(HRFlowable(width="100%", thickness=0.5, color=LINEc))
        block.append(Spacer(1, 8))
        flow.append(KeepTogether(block[:head_n]))
        flow.extend(block[head_n:])

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4,
                            leftMargin=20 * mm, rightMargin=20 * mm,
                            topMargin=18 * mm, bottomMargin=16 * mm,
                            title="AugMaint Diagnostics Report")

    def _footer(canvas, doc_):
        canvas.saveState()
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(SUBc)
        canvas.drawString(20 * mm, 10 * mm,
                          "AugMaint Diagnostics Platform · AI-assisted RCA")
        canvas.drawRightString(190 * mm, 10 * mm, f"Page {doc_.page}")
        canvas.restoreState()

    doc.build(flow, onFirstPage=_footer, onLaterPages=_footer)
    buf.seek(0)
    return buf.read()


# ─────────────────────────────────────────────────────────────────────────────
# Convenience entry point
# ─────────────────────────────────────────────────────────────────────────────
def generate(rca_dir, start: date, end: date, plant: Optional[str] = None):
    """Returns (records, agg, charts, meta) for a date range."""
    recs = filter_records(load_records(rca_dir), start, end, plant)
    agg  = aggregate(recs)
    charts = build_charts(recs, agg)
    coverage = data_coverage(recs, start, end)
    meta = {"start": start, "end": end, "plant": plant,
            "generated": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "coverage": coverage}
    return recs, agg, charts, meta


def generate_iterative(rca_dir, start: date, end: date, plant: Optional[str] = None, on_progress=None):
    """
    Day-by-day version of generate(), built to mirror
    MachineDiagnosticsPipeline.run_range()'s loop exactly — one day at a
    time, in order, so the report walks the SAME days in the SAME order
    a backfill would, instead of one bulk load+filter over the whole
    range at once.

    Single-day mode: just call this with start == end.

    Why this exists: generate() already produced the correct records via
    filter_records() in one pass, so the *data* was never wrong — but a
    single bulk filter gives no visibility into which individual days
    were actually present vs missing, and doesn't fail loudly per-day the
    way run_range() does. This version loops date-by-date, so:
      - each day's incidents are collected under that day (day_breakdown)
      - missing days are explicit (missing_dates), not just an aggregate
        count
      - on_progress(day_str, idx, total, status, detail) can be wired to
        a UI exactly like run_range()'s on_progress, for a consistent
        "iterating over a range" experience whether you're backfilling
        or reporting.

    Returns (records, agg, charts, meta) — same shape as generate(), plus
    meta["day_breakdown"] and meta["missing_dates"].
    """
    all_records = load_records(rca_dir)

    start_dt, end_dt = start, end
    if end_dt < start_dt:
        start_dt, end_dt = end_dt, start_dt

    all_days = []
    d = start_dt
    while d <= end_dt:
        all_days.append(d)
        d += timedelta(days=1)

    records: list = []
    day_breakdown: list = []
    missing_dates: list = []

    for i, day in enumerate(all_days, start=1):
        day_str = day.isoformat()
        day_recs = filter_records(all_records, day, day, plant)
        if day_recs:
            records.extend(day_recs)
            # headline incident for that day = highest alarm_count
            headline = max(day_recs, key=lambda r: r.get("alarm_count") or 0)
            day_breakdown.append({
                "date": day_str,
                "incident_count": len(day_recs),
                "machine": headline.get("machine"),
                "alarm_type": headline.get("alarm_type") or headline.get("alarm_display"),
                "alarm_count": headline.get("alarm_count"),
            })
            if on_progress:
                on_progress(day_str, i, len(all_days), "ok", None)
        else:
            missing_dates.append(day_str)
            if on_progress:
                on_progress(day_str, i, len(all_days), "missing", "no RCA data for this day")

    records = sorted(records, key=lambda x: (x["date"], x["machine"]))
    agg = aggregate(records)
    charts = build_charts(records, agg)
    coverage = {
        "days_total":     len(all_days),
        "days_with_data": len(all_days) - len(missing_dates),
        "days_missing":   len(missing_dates),
    }
    meta = {
        "start": start_dt, "end": end_dt, "plant": plant,
        "generated": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "coverage": coverage,
        "day_breakdown": day_breakdown,
        "missing_dates": missing_dates,
    }
    return records, agg, charts, meta