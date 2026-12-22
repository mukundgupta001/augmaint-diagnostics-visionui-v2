"""Operator names instead of model names (user review 2026-12-22: "axis 0" means nothing on the shop floor).

The models and the draft knowledge base speak of "axis 0 / 1 / 2" and raw tags such as ServoCurrentPer_0_path1_JCH_70B.
The Parameter Master has the names the operator sees on the CNC screen ("SERVO LOAD CURRENT (%) X1-AXIS"). This module
maps one to the other for a machine and rewrites the text of an RCA card when it is shown. Deterministic, no AI; the stored
card is not changed.
"""
from __future__ import annotations

import copy
import re
from functools import lru_cache
from typing import Optional

_AXIS_IN_NAME = re.compile(r"\b([A-Z]{1,3}\d?)[- ]AXIS\b", re.I)
_TAG = re.compile(r"^([A-Za-z]+?)_(\d+)_path(\d+)_", re.I)


def _params(equipment_id: str) -> list[dict]:
    try:
        import masters_context as mc
        return mc._by_equipment("parameter").get(mc._norm(equipment_id).upper(), [])     # cached index, 16 MB file read once
    except Exception:
        return []


@lru_cache(maxsize=512)
def axis_names(equipment_id: str, path: int = 1) -> dict:
    """{0: 'X1', 1: 'Y1', 2: 'Z1', ...} for one CNC path, read from the display names of the axis signals."""
    out = {}
    for r in _params(equipment_id):
        m = _TAG.match(r.get("parameter_name") or "")
        if not m or int(m.group(3)) != path:
            continue
        a = _AXIS_IN_NAME.search(r.get("display_name") or "")
        if a:
            out.setdefault(int(m.group(2)), a.group(1).upper())
    return out


@lru_cache(maxsize=2048)
def tag_display(equipment_id: str, tag: str) -> str:
    """'ServoCurrentPer_0_path1_JCH_70B' -> 'SERVO LOAD CURRENT (%) X1-AXIS' (the tag itself if not in the master)."""
    t = (tag or "").strip()
    if not t:
        return ""
    for r in _params(equipment_id):
        if (r.get("parameter_name") or "").strip().lower() == t.lower() and r.get("display_name"):
            return r["display_name"].strip()
    return t


def _path_of(tag: str) -> int:
    m = _TAG.match(tag or "")
    return int(m.group(3)) if m else 1


def humanize(text: str, axes: dict, tags: Optional[dict] = None, signals: Optional[dict] = None) -> str:
    """Rewrite one text: raw tags to display names, 'axis 0 (usually X)' / 'axis-0' / 'axis 0' to 'X1 axis'."""
    if not isinstance(text, str) or not text:
        return text
    for raw, nice in (tags or {}).items():
        if raw and nice and raw != nice:
            text = re.sub(re.escape(raw), nice, text, flags=re.I)
    if not axes:
        return text

    # "axis 0 current" -> the exact name of the alarm's signal for that axis, as on the CNC screen
    if signals:
        def sig(m):
            n = int(m.group(1))
            return signals.get(n) or m.group(0)
        text = re.sub(r"\baxis[- ](\d)\s+(?:servo\s+)?(?:load\s+)?current\b", sig, text, flags=re.I)
        text = re.sub(r"\b(?:the\s+)?([A-Z]{1,3}\d?) axis\s+(?:servo\s+)?(?:load\s+)?current\b",
                      lambda m: next((v for k, v in signals.items() if axes.get(k) == m.group(1).upper()), m.group(0)), text)
        for d in set(signals.values()):                                   # "an SERVO LOAD ..." -> "the SERVO LOAD ..."
            text = re.sub(r"\b[Aa]n? (?=" + re.escape(d) + ")", "the ", text)

    def ax(m):
        n = int(m.group(1))
        return f"{axes[n]} axis" if n in axes else m.group(0)
    text = re.sub(r"\baxis[- ](\d)\s*\((?:usually|normally|often)\s+[A-Z]\)", ax, text, flags=re.I)   # axis 0 (usually X)
    text = re.sub(r"\baxis[- ](\d)\b", ax, text, flags=re.I)                                          # axis 0, axis-1
    text = re.sub(r"\b([A-Z]{1,3}\d?) axis axis\b", r"\1 axis", text)                                 # double word
    text = re.sub(r"\b([Aa])n? (?=[A-Z]{1,3}\d? axis\b)", lambda m: "The " if m.group(1) == "A" else "the ", text)   # "an Y1 axis"
    return text


def _walk(o, fn):
    if isinstance(o, str):
        return fn(o)
    if isinstance(o, list):
        return [_walk(x, fn) for x in o]
    if isinstance(o, dict):
        return {k: (v if k in _KEEP else _walk(v, fn)) for k, v in o.items()}
    return o


# fields that are ids, links or evidence quotes: never rewritten
_KEEP = {"case_id", "uri", "sha256", "evidence", "evidence_hash", "kb_source", "inferenceid", "anomalytag", "equipment_id",
         "anomalygraph", "legacy_file", "id", "calls", "prompt_version", "model_id"}


def present_card(card: Optional[dict]) -> Optional[dict]:
    """A copy of the card with operator names in every text the user reads."""
    if not card:
        return card
    a = card.get("alarm") or {}
    eq, tag = a.get("equipment_id") or "", a.get("anomalytag") or ""
    axes = axis_names(eq, _path_of(tag)) if eq else {}
    tags = {tag: tag_display(eq, tag)} if tag else {}
    signals = {}
    m = _TAG.match(tag)
    if m and eq:                      # the same signal family on the other axes: ServoCurrentPer_1_path1_..., _2_ ...
        for n in axes:
            other = _TAG.sub(f"{m.group(1)}_{n}_path{m.group(3)}_", tag, count=1)
            d = tag_display(eq, other)
            if d != other:
                signals[n] = d
    if not axes and not any(v != k for k, v in tags.items()):
        return card
    out = copy.deepcopy(card)
    for k in ("rca", "ai", "context_summary"):
        if k in out:
            out[k] = _walk(out[k], lambda s: humanize(s, axes, tags, signals))
    out["signal_names"] = {"axes": {str(k): v for k, v in axes.items()}, "alarm_signal": tags.get(tag) or tag}
    return out
