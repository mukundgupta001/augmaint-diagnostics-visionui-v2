"""Deterministic urgency rules (kb/rca_rules.yaml). The AI never sets severity, priority or downtime."""

from __future__ import annotations

from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Optional

import yaml

from .config import RULES_VERSION, Settings

_ORDER = ["LOW", "MEDIUM", "HIGH", "CRITICAL"]


@lru_cache(maxsize=None)
def _rules(path: str) -> dict:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}


def _parse_ts(v) -> Optional[datetime]:
    if not v:
        return None
    s = str(v).replace("T", " ")[:19]
    try:
        return datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def evaluate(alarm: dict, summary: dict, badge: str, cause: Optional[dict],
             settings: Settings | None = None, now: Optional[datetime] = None,
             chart_matches_rule: Optional[str] = None) -> dict:
    s = settings or Settings()
    R = _rules(str(s.kb_dir / "rca_rules.yaml"))
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)

    facts = {
        "repeats_30d": int(summary.get("history_n_30d", 0) or 0),
        "downtime_hours": float(summary.get("downtime_hours", 0) or 0),
        "open_days": 0,
        "threshold_open": int(summary.get("threshold_open", 0) or 0),
        "clm_open": int(summary.get("clm_open", 0) or 0),
        "controller_alarms": int(summary.get("controller_alarms", 0) or 0),
    }
    start = _parse_ts(alarm.get("anomalystarttimestamp"))
    if start and str(alarm.get("anomalystatus") or "").upper() == "OPEN":
        facts["open_days"] = max(0, (now - start).days)

    points, reasons = 0, []
    for key, steps in (R.get("points") or {}).items():
        n = facts.get(key, 0)
        best = None
        for st in steps:
            if n >= st["at_least"]:
                best = st
        if best:
            points += best["points"]
            reasons.append(best["reason"].format(n=round(n, 1) if isinstance(n, float) else n))

    fa = R.get("false_alarm_discount") or {}
    n_hist = int(summary.get("history_n", 0) or 0)
    n_false = int(summary.get("history_false_alarms", 0) or 0)
    if fa and n_hist >= fa.get("min_labelled", 5) and n_hist and n_false / n_hist >= fa.get("min_rate", 0.5):
        points += fa.get("points", -2)
        reasons.append(fa["reason"].format(rate=round(100 * n_false / n_hist), n=n_hist))

    level = "LOW"
    for st in R.get("severity") or []:
        if points >= st["at_least"]:
            level = st["level"]
            break
    cap = (R.get("badge_cap") or {}).get(badge)
    if cap and _ORDER.index(level) > _ORDER.index(cap):
        level = cap
        reasons.append(f"Capped at {cap} because the card is {badge}")
    # P0-R1: if the chart does not clearly show the alarm rule being met, do not let context push urgency up
    wcap = (R.get("weak_evidence_cap") or {})
    if wcap and chart_matches_rule in ("no", "unclear") and _ORDER.index(level) > _ORDER.index(wcap.get("level", "MEDIUM")):
        level = wcap.get("level", "MEDIUM")
        reasons.append(wcap.get("reason", "Capped: the chart does not clearly show the alarm rule being met"))

    pr = R.get("priority") or {}
    priority = max(pr.get("min", 1), min(pr.get("max", 10), pr.get("base", 3) + points))

    downtime = None
    if cause and cause.get("downtime_hours") not in (None, "", "unknown"):
        try:
            downtime = float(cause["downtime_hours"])
        except (TypeError, ValueError):
            downtime = None

    return {"severity": level, "priority_score": int(priority), "points": points,
            "downtime_hours": downtime, "reasons": reasons or ["No urgency signals found around this alarm"],
            "facts": facts, "rules_version": R.get("version", RULES_VERSION)}
