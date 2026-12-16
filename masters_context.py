"""
masters_context.py
==================
Adds facts from the Augmaint masters to the RCA prompt for one alarm on one machine.

Masters (snapshot CSVs exported read-only by tools/export_masters.ps1 into kb/platform/masters/,
git-ignored because they hold prod data):

  equipment.csv   Equipment Master   machine identity: name, description, line, shop, makes, models
  parameter.csv   Parameter Master   signal name -> Display Name (the name operators know), UoM, LCL/UCL
  threshold.csv   Threshold Master   the limit rules that raise THRESHOLD alarms on this machine
  lifecycle.csv   Life Cycle Master  usage- and time-based maintenance / replacement items per machine
                                     (MASTER tab "Lifecycle Master" = public.iot_clm_component_master,
                                     current rows). The CLM module's runtime status tables are NOT used.

What gets selected for an alarm
  * the machine's Equipment Master row
  * the Parameter Master rows for the signals the use-case model reads
    (signals listed in kb/platform/usecases/<CODE>.yaml), shown with their Display Name
  * Threshold Master rows whose Element / Parameter Display Name match the use case's subsystems
  * Life Cycle Master rows whose Component Family / Component Name match the use case's subsystems
The subsystem -> Element / Family keywords live in kb/masters_map.yaml (no code change to extend).

Everything is optional: if a file is missing the section is simply left out.
"""

from __future__ import annotations

import csv
import logging
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Optional

logger = logging.getLogger("Masters_Context")

try:
    import yaml
    _YAML_OK = True
except Exception:  # pragma: no cover
    _YAML_OK = False

KB_DIR = Path(os.getenv("KB_DIR", "./kb"))
MASTERS_DIR = Path(os.getenv("MASTERS_DIR", str(KB_DIR / "platform" / "masters")))

MAX_PARAMS = 15
MAX_THRESHOLDS = 12
MAX_LIFECYCLE = 15


def _norm(s) -> str:
    return " ".join(str(s or "").split()).strip()


def _key(s) -> str:
    """Loose key for signal-name matching: lower case, no spaces / _ / - ."""
    return re.sub(r"[\s_\-]+", "", str(s or "")).lower()


@lru_cache(maxsize=None)
def _read_csv(name: str) -> list:
    p = MASTERS_DIR / f"{name}.csv"
    if not p.exists():
        return []
    try:
        with open(p, "r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        logger.info("Loaded %s: %d rows", p.name, len(rows))
        return rows
    except Exception as e:  # pragma: no cover
        logger.warning("Failed to read %s: %s", p, e)
        return []


@lru_cache(maxsize=None)
def _by_equipment(name: str) -> dict:
    idx: dict = {}
    for r in _read_csv(name):
        idx.setdefault(_norm(r.get("equipment_id")).upper(), []).append(r)
    return idx


@lru_cache(maxsize=None)
def _equipment_index() -> dict:
    idx = {}
    for r in _read_csv("equipment"):
        for k in (r.get("equipment_id"), r.get("equipment_name")):
            if k:
                idx.setdefault(_norm(k).upper(), r)
    return idx


@lru_cache(maxsize=None)
def _masters_map() -> dict:
    p = KB_DIR / "masters_map.yaml"
    if not (_YAML_OK and p.exists()):
        return {}
    with open(p, "r", encoding="utf-8") as f:
        return (yaml.safe_load(f) or {}).get("subsystems", {}) or {}


@lru_cache(maxsize=None)
def _usecase_signals(code: str) -> tuple:
    """Signal base names the model reads, from kb/platform/usecases/<CODE>.yaml 'signals'."""
    p = KB_DIR / "platform" / "usecases" / f"{code}.yaml"
    if not (_YAML_OK and p.exists()):
        return ()
    with open(p, "r", encoding="utf-8") as f:
        sig = (yaml.safe_load(f) or {}).get("signals") or []
    out = []
    for s in sig:
        if not isinstance(s, str):
            continue
        s = re.split(r"\s+\(|:\s", s, maxsplit=1)[0]          # drop "(explanation)" / "target: "
        for part in re.split(r"\s*/\s*|,\s*", s):             # "A / B", "A, B"
            part = part.strip(" '\"*")
            if not part or len(part) < 3:
                continue
            # expand "ServoLoad_<axis>_path1" / "ServoCurrentPer_0/1/2_path1" style templates
            part = re.sub(r"<[^>]+>", "*", part)
            out.append(part)
    return tuple(dict.fromkeys(out))


def equipment(equipment_id: str) -> dict:
    return dict(_equipment_index().get(_norm(equipment_id).upper(), {}))


def display_name(equipment_id: str, signal: str) -> Optional[str]:
    """Operator display name for a signal on a machine (Parameter Master), or None."""
    m = _match_params(equipment_id, (signal,), limit=1)
    return m[0].get("display_name") if m else None


def _match_params(equipment_id: str, signals, limit: int) -> list:
    eq = equipment(equipment_id)
    eid = _norm(eq.get("equipment_id") or equipment_id).upper()
    ename = _key(eq.get("equipment_name"))
    rows = _by_equipment("parameter").get(eid, [])
    if not rows or not signals:
        return []
    out, seen = [], set()
    for sig in signals:
        if "*" in sig:
            rx = re.compile("^" + re.escape(_key(sig)).replace(r"\*", ".*") + "(" + re.escape(ename) + ")?$")
            test = lambda pn, rx=rx: bool(rx.match(pn))  # noqa: E731
        else:
            ks = _key(sig)
            test = lambda pn, ks=ks: pn == ks or (ename and pn == ks + ename)  # noqa: E731
        for r in rows:
            pn = _key(r.get("parameter_name"))
            if pn in seen or not test(pn):
                continue
            seen.add(pn)
            out.append(r)
            if len(out) >= limit:
                return out
    return out


def _keyword_rows(rows: list, fields: tuple, keywords: list, limit: int, group_on: Optional[str] = None) -> list:
    """Rows whose fields contain any keyword. With group_on, rows that are identical apart from
    that column (e.g. the same threshold rule for several product models) are merged into one row
    whose group_on value lists all of them."""
    kws = [k.upper() for k in keywords if k]
    if not kws:
        return []
    out, groups = [], {}
    for r in rows:
        text = " ".join(_norm(r.get(f)).upper() for f in fields)
        if not any(k in text for k in kws):
            continue
        if group_on:
            sig = tuple((k, _norm(v)) for k, v in sorted(r.items()) if k != group_on)
            if sig in groups:
                g = groups[sig]
                vals = g[group_on].split(", ")
                if _norm(r.get(group_on)) not in vals:
                    g[group_on] = ", ".join(vals + [_norm(r.get(group_on))])
                continue
            r = dict(r)
            groups[sig] = r
        out.append(r)
        if len(out) >= limit:
            break
    return out


def _subsystem_keywords(subsystems: list, key: str) -> list:
    mm = _masters_map()
    kw: list = []
    for s in subsystems or []:
        kw += (mm.get(str(s), {}) or {}).get(key, []) or []
    return list(dict.fromkeys(kw))


def _num(v) -> str:
    try:
        f = float(v)
        return str(int(f)) if f.is_integer() else f"{f:g}"
    except (TypeError, ValueError):
        return _norm(v)


def _threshold_line(r: dict) -> str:
    cond = f"{_norm(r.get('alert_type')).lower()} {_num(r.get('value_of_parameter'))}"
    trig = ""
    if r.get("trigger_tag"):
        trig = (f", only while {_norm(r.get('trigger_tag'))} {_norm(r.get('trigger_tag_condition')).lower()} "
                f"{_num(r.get('trigger_tag_value'))}")
    fd = _norm(r.get("frequency_or_delay")).lower()
    tail = ""
    if fd.startswith("delay") and r.get("value"):
        tail = f", for {_num(r.get('value'))} s"
    elif fd.startswith("freq") and r.get("value"):
        tail = f", {_num(r.get('value'))} times"
    return (f"- [{_norm(r.get('element'))}] {_norm(r.get('parameter_display_name'))}: alarm when {cond}{trig}{tail}"
            f" (product models {_norm(r.get('model_name'))})")


def _lifecycle_line(r: dict) -> str:
    parts = []
    basis = _norm(r.get("replacement_schedule_type")).upper()
    unit = "days" if basis == "TIME" else "counts" if basis == "COUNT" else "units"
    if str(r.get("is_replacement_required")).lower() in ("t", "true", "1", "y", "yes"):
        parts.append(f"replace every {_num(r.get('replacement_overdue'))} {unit}"
                     f" (due alarm at {_num(r.get('replacement_due'))})")
    if str(r.get("is_maintenance_required")).lower() in ("t", "true", "1", "y", "yes"):
        mb = _norm(r.get("maintenance_schedule_type")).upper()
        munit = "days" if mb == "TIME" else "counts" if mb == "COUNT" else "units"
        parts.append(f"maintain every {_num(r.get('maintenance_overdue'))} {munit}")
    plan = "; ".join(parts) or "no schedule set"
    code = f", item {_norm(r.get('item_code'))}" if r.get("item_code") else ""
    return f"- [{_norm(r.get('component_family_name'))}] {_norm(r.get('component_name'))}{code}: {plan}"


def for_alarm(equipment_id: str, usecase_code: str, subsystems: list) -> dict:
    """Collect master rows for one alarm. Returns dict with lists (possibly empty)."""
    eq = equipment(equipment_id)
    eid = _norm(eq.get("equipment_id") or equipment_id).upper()
    params = _match_params(eid, _usecase_signals(usecase_code), MAX_PARAMS)
    thr_kw = _subsystem_keywords(subsystems, "threshold_elements")
    lc_kw = _subsystem_keywords(subsystems, "lifecycle_families")
    thresholds = _keyword_rows(_by_equipment("threshold").get(eid, []),
                               ("element", "parameter_display_name"), thr_kw, MAX_THRESHOLDS, group_on="model_name")
    lifecycle = _keyword_rows(_by_equipment("lifecycle").get(eid, []),
                              ("component_family_name", "component_name"), lc_kw, MAX_LIFECYCLE)
    return {"equipment": eq, "parameters": params, "thresholds": thresholds, "lifecycle": lifecycle,
            "masters_available": {n: bool(_read_csv(n)) for n in ("equipment", "parameter", "threshold", "lifecycle")}}


def to_prompt_section(m: dict) -> str:
    eq, lines = m.get("equipment") or {}, []
    if eq:
        lines.append("--- MACHINE FROM EQUIPMENT MASTER ---")
        lines.append(f"{_norm(eq.get('equipment_name'))} ({_norm(eq.get('equipment_id'))}): "
                     f"{_norm(eq.get('equipment_description'))}")
        lines.append(f"Line {_norm(eq.get('line_name'))}, shop {_norm(eq.get('shop_name'))}, plant {_norm(eq.get('plant_name'))}. "
                     f"Machine {_norm(eq.get('machine_make'))} {_norm(eq.get('machine_model'))}, controller "
                     f"{_norm(eq.get('controller_make'))} {_norm(eq.get('controller_model'))}.")
        lines.append("")
    if m.get("parameters"):
        lines.append("--- SIGNALS THIS MODEL READS (Parameter Master display names; use these names in the answer) ---")
        for r in m["parameters"]:
            lim = ""
            if _norm(r.get("lcl")) or _norm(r.get("ucl")):
                lim = f", limits {_num(r.get('lcl')) or '-'} to {_num(r.get('ucl')) or '-'}"
            lines.append(f"- {_norm(r.get('display_name'))} (tag {_norm(r.get('parameter_name'))}, "
                         f"unit {_norm(r.get('uom')) or 'not set'}{lim})")
        lines.append("")
    if m.get("thresholds"):
        lines.append("--- RELATED THRESHOLD RULES ON THIS MACHINE (Threshold Master) ---")
        lines.append("Check whether any of these THRESHOLD alarms is also active; they are separate from this alarm.")
        lines += [_threshold_line(r) for r in m["thresholds"]]
        lines.append("")
    if m.get("lifecycle"):
        lines.append("--- RELATED LIFE CYCLE ITEMS ON THIS MACHINE (Life Cycle Master) ---")
        lines.append("Planned usage/time-based maintenance and replacement for parts in this area. "
                     "Only name a part as a cause or spare if it appears here or in the KB.")
        lines += [_lifecycle_line(r) for r in m["lifecycle"]]
        lines.append("")
    return "\n".join(lines).strip()
