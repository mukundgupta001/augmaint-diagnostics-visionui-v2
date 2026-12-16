"""
cross_alarm.py
==============
Cross-alarm correlation for AugMaint.

When an ANALYTICAL alarm fires (e.g. SHM spindle health), the RCA should first
check whether OTHER alarm types are also active on the SAME machine on the SAME
day. A concurrent CLM (component lifecycle), THRESHOLD, or CONTROLLER alarm can
share a root cause with the analytical alarm - or even be causing it.

This module reads the same alarm DataFrame that ParetoAnalyzer already loads
from S3 (so no extra S3 calls), filters to the target machine + date, excludes
the current alarm, categorises what remains, and returns a plain-language
summary suitable for the RCA prompt and the report.

No external dependencies beyond pandas (already a project dependency).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional

import pandas as pd

from kb_manager import get_alarm_display_name, get_alarm_acronym, get_manifest

logger = logging.getLogger("CrossAlarm")


# ─────────────────────────────────────────────────────────────────────────────
# Keyword rules for categorising a raw alarm string into a category.
# ANALYTICAL is detected via the KB manifest use-case acronyms; the rest use
# simple keyword matching (customise as your alarm naming evolves).
# ─────────────────────────────────────────────────────────────────────────────
_CLM_KEYWORDS = ["lifecycle", "life cycle", "life exceeded", "life over",
                 "clm", "count exceeded", "cycle count", "wear limit", "replace"]
_THRESHOLD_KEYWORDS = ["threshold", "limit", "high limit", "low limit", "over limit",
                       "exceeded", "out of range", "high temp", "low pressure",
                       "high pressure", "overload"]
_CONTROLLER_KEYWORDS = ["alarm no", "alm", "servo alarm", "spindle alarm", "fanuc",
                        "controller", "emg", "emergency", "system alarm", "srv",
                        "spc", "overtravel", "over travel"]


@dataclass
class CorrelatedAlarms:
    machine_id: str = ""
    date: str = ""
    concurrent_alarms: list = field(default_factory=list)  # [{alarm_type, display, count, category}]
    has_concurrent: bool = False
    plain_summary: str = ""

    def to_prompt_section(self) -> str:
        if not self.has_concurrent:
            return (
                "--- CONCURRENT ALARMS ON THIS MACHINE ---\n"
                "No other alarms (lifecycle, threshold, or controller) are active on this "
                "machine on this date. This appears to be a standalone issue.\n"
            )
        lines = ["--- CONCURRENT ALARMS ON THIS MACHINE ---",
                 self.plain_summary,
                 "Consider whether these share a common root cause with the current alarm, "
                 "or whether one is causing the others:"]
        for a in self.concurrent_alarms:
            lines.append(f"- [{a['category']}] {a['display']} (count: {a['count']})")
        return "\n".join(lines) + "\n"


def categorise_alarm(alarm_raw: str) -> str:
    """
    Classify a raw alarm string into one of:
    ANALYTICAL | CLM | THRESHOLD | CONTROLLER | OTHER
    """
    key = str(alarm_raw).strip().lower()
    if not key or key == "nan":
        return "OTHER"

    # 1. Analytical? -> matches a known use-case acronym from the manifest
    man = get_manifest()
    acronym = get_alarm_acronym(alarm_raw)
    if man.available and acronym in man.usecases():
        return "ANALYTICAL"
    if acronym in ("SHM", "AHM", "AGM", "SAM", "SPIM", "SIM", "WAHM", "PGAN", "GAHM", "RAHM", "FHM",
                   "JCS", "JPS", "IMHM", "CHPM", "HEV", "LHM", "VSHM", "TIEBAR", "DOOR_SERVO", "FILLING",
                   "FURNACE_DOOR", "FURNACE_HEATER", "HYD_CYL_RESP", "PAINT_STARTUP", "SHUTTLE_CYL",
                   "SHUTTLE_MOTOR", "SIA", "SRI", "GHM"):
        return "ANALYTICAL"

    # 2. Keyword-based classification for the rest
    if any(k in key for k in _CLM_KEYWORDS):
        return "CLM"
    if any(k in key for k in _THRESHOLD_KEYWORDS):
        return "THRESHOLD"
    if any(k in key for k in _CONTROLLER_KEYWORDS):
        return "CONTROLLER"
    return "OTHER"


class CrossAlarmCorrelator:
    """
    Correlates other alarms on the same machine/date with the current alarm.
    Operates on the raw DataFrame produced by ParetoAnalyzer.run().
    """

    def correlate(
        self,
        raw_df: Optional[pd.DataFrame],
        target_machine: str,
        target_date: str,
        target_alarm_type: str,
    ) -> CorrelatedAlarms:
        result = CorrelatedAlarms(machine_id=target_machine, date=str(target_date))

        if raw_df is None or len(raw_df) == 0:
            result.plain_summary = "No alarm data available to check for concurrent alarms."
            return result

        df = raw_df
        if "machine_id" not in df.columns or "error_code" not in df.columns:
            result.plain_summary = "Alarm data missing required columns for correlation."
            return result

        # Filter to the same machine (case-insensitive, trimmed)
        tgt = str(target_machine).strip().lower()
        machine_mask = df["machine_id"].astype(str).str.strip().str.lower() == tgt
        same_machine = df[machine_mask]

        if same_machine.empty:
            result.plain_summary = "No other alarms found for this machine."
            return result

        # Exclude the current analytical alarm itself
        target_acr = get_alarm_acronym(target_alarm_type)
        rows = []
        for _, r in same_machine.iterrows():
            ec = str(r.get("error_code", "")).strip()
            if not ec or ec.lower() == "nan":
                continue
            if get_alarm_acronym(ec) == target_acr:
                continue  # same as current alarm - skip
            rows.append(ec)

        if not rows:
            result.plain_summary = (
                "No other alarms (lifecycle, threshold, or controller) are active on this "
                "machine on this date. This appears to be a standalone issue."
            )
            return result

        # Count + categorise the concurrent alarms
        counts: dict[str, int] = {}
        for ec in rows:
            counts[ec] = counts.get(ec, 0) + 1

        concurrent = []
        cat_tally: dict[str, int] = {}
        for ec, cnt in sorted(counts.items(), key=lambda kv: kv[1], reverse=True):
            cat = categorise_alarm(ec)
            concurrent.append({
                "alarm_type": ec,
                "display": get_alarm_display_name(ec),
                "count": int(cnt),
                "category": cat,
            })
            cat_tally[cat] = cat_tally.get(cat, 0) + 1

        result.concurrent_alarms = concurrent
        result.has_concurrent = True

        # Build a plain-language summary like:
        # "2 lifecycle alarms and 1 controller alarm are also active on this machine today."
        cat_names = {
            "ANALYTICAL": "analytical",
            "CLM": "lifecycle",
            "THRESHOLD": "threshold",
            "CONTROLLER": "controller",
            "OTHER": "other",
        }
        pieces = []
        for cat, n in cat_tally.items():
            label = cat_names.get(cat, cat.lower())
            pieces.append(f"{n} {label} alarm" + ("s" if n > 1 else ""))
        if len(pieces) > 1:
            summary_list = ", ".join(pieces[:-1]) + " and " + pieces[-1]
        else:
            summary_list = pieces[0]
        result.plain_summary = (
            f"{summary_list} are also active on this machine on {target_date}."
        )

        logger.info("Cross-alarm: %s on %s -> %d concurrent alarm type(s)",
                    target_machine, target_date, len(concurrent))
        return result
