"""
Evidence for one alarm case: routing, KB facts, machine context from the DB, and the numbered evidence
items the AI has to cite (diagnostic_flow_v2.md stages 2-5).
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Optional

import yaml

import kb_manager
from kb_manager import KBLoaderV2, get_manifest

from .config import Settings
from .db import ReadOnlyDB

logger = logging.getLogger("rca.evidence")

_NUM = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?")
_LOADER: Optional[KBLoaderV2] = None


def numbers(text: str) -> list[float]:
    out = []
    for m in _NUM.finditer(str(text or "")):
        try:
            out.append(float(m.group(0)))
        except ValueError:
            pass
    return out


def _ts(v) -> Optional[datetime]:
    if not v:
        return None
    s = str(v).strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:26], fmt)
        except ValueError:
            continue
    return None


# ── 1. Alarm ────────────────────────────────────────────────────────────────
def load_alarm(request: dict, db: ReadOnlyDB) -> dict:
    if request.get("alarm"):
        return dict(request["alarm"])
    iid = request.get("inferenceid")
    if iid is None:
        raise ValueError("request needs 'inferenceid' or 'alarm'")
    rows = db.query("ml_inference_by_id", inferenceid=int(iid))
    if not rows:
        raise LookupError(f"inferenceid {iid} not found in ml.mlinference")
    return rows[0]


# ── 2. Route by alarm name ──────────────────────────────────────────────────
def route(alarm: dict) -> dict:
    man = get_manifest()
    name = alarm.get("alarmname") or ""
    code = man.usecase_by_alarm_name(name)
    routed_by = "alarm_name"
    if not code and alarm.get("anomalygraph"):
        prefix = KBLoaderV2.usecase_from_image_name(str(alarm["anomalygraph"]).rsplit("/", 1)[-1])
        code = man.usecase_by_prefix(prefix) if prefix else None
        routed_by = "image_prefix"
    if not code:
        return {"code": None, "routed_by": "none", "alarm_name": name}
    meta = man.usecase_meta(code)
    return {"code": code, "display_name": meta.get("display_name", code), "pipeline": meta.get("pipeline"),
            "kb_status": meta.get("kb_status", "none"), "subsystems": meta.get("subsystems", []),
            "routed_by": routed_by, "alarm_name": name}


# ── 3. Knowledge base ───────────────────────────────────────────────────────
def _read_yaml(p: Path) -> dict:
    if not p.exists():
        return {}
    try:
        return yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception as e:  # pragma: no cover
        logger.warning("bad yaml %s: %s", p, e)
        return {}


def load_kb(code: str, alarm: dict, settings: Settings, allow_draft: bool) -> dict:
    global _LOADER
    if _LOADER is None:
        _LOADER = KBLoaderV2(get_manifest())
    _LOADER._cache.clear()
    kb_manager.KB_ALLOW_DRAFT = allow_draft
    image_name = str(alarm.get("anomalygraph") or "").rsplit("/", 1)[-1] or None
    ctx = _LOADER.load_context(alarm.get("equipment_id") or "", alarm.get("alarmname") or code, image_name)

    uc_dir = settings.kb_dir / "usecases" / code
    md_path = uc_dir / "model_doc.yaml"
    if not md_path.exists() and allow_draft:
        md_path = uc_dir / "model_doc.generated.yaml"
    md = _read_yaml(md_path)
    facts = _read_yaml(settings.kb_dir / "platform" / "usecases" / f"{code}.yaml")
    thresholds = {k: v for k, v in md.items() if k.startswith("alarm_") and k != "alarm_trigger"}
    t = md.get("alarm_threshold_pct", md.get("alarm_threshold_mohm", md.get("alarm_threshold_nm",
          md.get("alarm_threshold_ratio", md.get("alarm_threshold_sigma")))))
    primary = None
    try:
        primary = float(t) if t is not None and str(t).lower() != "none" else None
    except (TypeError, ValueError):
        primary = None
    return {
        "status": ctx.kb_status if ctx.has_structured_kb else "none",
        "source": ctx.kb_source,
        "usecase_name": ctx.usecase_name,
        "model_algorithm": ctx.model_algorithm,
        "machine_type": ctx.machine_type,
        "cluster_id": ctx.cluster_id,
        "equipment_id": ctx.equipment_id,
        "what_this_monitors": ctx.what_this_monitors,
        "how_it_works": ctx.how_it_works,
        "alarm_trigger": ctx.alarm_trigger,
        "platform_rule": facts.get("anomaly_rule"),
        "threshold_primary": primary,
        "thresholds": thresholds,
        "how_to_read_the_chart": ctx.how_to_read_the_chart,
        "key_relationship": ctx.key_relationship,
        "historical_example": ctx.historical_example,
        "checking_steps": ctx.checking_steps or [],
        "causes": ctx.common_causes or [],
        "risk_if_ignored": ctx.risk_if_ignored,
        "preventive_maintenance": ctx.preventive_maintenance or [],
        "standards": [{"id": s.get("id"), "text": (s.get("plain_language") or "").strip()} for s in (ctx.standards or [])][:8],
        "masters_section": ctx.masters_section,
        "masters_used": ctx.masters_used,
        "machine_info": ctx.machine_info,
    }


# ── 4. Machine context from the DB ──────────────────────────────────────────
def load_context(alarm: dict, settings: Settings, db: Optional[ReadOnlyDB]) -> dict:
    eq = (alarm.get("equipment_id") or "").strip()
    start = _ts(alarm.get("anomalystarttimestamp"))
    out = {"cross_alarms": [], "downtime": [], "history": {}, "history_comments": [], "loaded": False, "notes": []}
    if db is None or not eq or start is None:
        out["notes"].append("machine context not loaded (offline or missing machine / time)")
        return out
    rows = db.query("cross_alarms_for_machine", equipment_id=eq, at_ts=start, hours=settings.cross_alarm_hours)
    own = str(alarm.get("inferenceid") or "")
    own_graph = (alarm.get("anomalygraph") or "").strip()
    own_start = str(alarm.get("anomalystarttimestamp") or "")[:19]
    out["duplicate_rows"] = 0
    for r in rows:
        if r.get("category") == "DOWNTIME":
            out["downtime"].append(r)
            continue
        if r.get("category") == "ANALYTICAL":
            if r.get("source_id") == own:
                continue
            # the same alarm written again by later daily runs (same chart / same start): count, don't list
            if (own_graph and (r.get("detail") or "").strip() == own_graph) or \
               (str(r.get("start_ts") or "")[:19] == own_start and r.get("alarm_name") == alarm.get("alarmname")):
                out["duplicate_rows"] += 1
                continue
        out["cross_alarms"].append(r)
    hist = db.query("alarm_history", equipment_id=eq, alarmname=alarm.get("alarmname") or "",
                    anomalytag=(alarm.get("anomalytag") or None), before_ts=start, days=settings.history_days)
    out["history_days"] = settings.history_days
    for r in hist:
        if r.get("kind") == "summary":
            out["history"] = {k: _int(r.get(k)) for k in ("n", "false_alarms", "human_comments", "n_30d")}
        elif r.get("kind") == "comment":
            out["history_comments"].append({"start": r.get("start_ts"), "false_alarm": r.get("false_alarms") == "true",
                                            "comment": r.get("comment")})
    out["loaded"] = True
    return out


def _int(v) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def context_summary(ctx: dict) -> dict:
    xa = ctx.get("cross_alarms") or []
    dt = ctx.get("downtime") or []
    secs = 0.0
    for r in dt:
        m = re.search(r"duration_s=(-?\d+(?:\.\d+)?)", r.get("detail") or "")
        if m and float(m.group(1)) > 0:
            secs += float(m.group(1))
    return {
        "threshold_open": sum(1 for r in xa if r.get("category") == "THRESHOLD" and r.get("status") == "OPEN"),
        "threshold_total": sum(1 for r in xa if r.get("category") == "THRESHOLD"),
        "clm_open": sum(1 for r in xa if r.get("category") == "CLM" and r.get("status") == "OPEN"),
        "controller_alarms": sum(1 for r in xa if r.get("category") == "CONTROLLER" and "/Alarms" in (r.get("detail") or "")),
        "other_analytical": sum(1 for r in xa if r.get("category") == "ANALYTICAL"),
        "downtime_hours": round(secs / 3600.0, 2),
        "downtime_events": len(dt),
        **{f"history_{k}": v for k, v in (ctx.get("history") or {}).items()},
    }


# ── 5. Evidence items ───────────────────────────────────────────────────────
def _item(eid: str, kind: str, text: str) -> dict:
    text = " ".join(str(text or "").split())
    return {"id": eid, "kind": kind, "text": text, "numbers": numbers(text)}


_SENT = re.compile(r"(?<=[.!?;])\s+|\n+")
_DATED = re.compile(r"\b20\d\d-\d\d-\d\d\b")
_PAST = re.compile(r"\b(comments?|closed with|past alarm|earlier alarm|technician|was found|were found|done in \d+)\b", re.I)


def _machine_keys(alarm: dict) -> list[str]:
    keys = set()
    for v in (alarm.get("equipment_name"), alarm.get("equipment_id")):
        v = (v or "").strip()
        if len(v) >= 4:
            keys.add(re.sub(r"[-_ ]", "", v).upper())
    return sorted(keys)


def redact_kb(text, alarm: dict) -> str:
    """P0-H1 label leak: remove KB sentences about THIS machine, and dated past-case sentences, so the model
    reads the chart instead of repeating an outcome that was written into the KB from this machine's history."""
    if not text:
        return ""
    keys = _machine_keys(alarm)
    kept, dropped = [], 0
    for s in _SENT.split(str(text)):
        flat = re.sub(r"[-_ ]", "", s).upper()
        if any(k in flat for k in keys) or (_DATED.search(s) and _PAST.search(s)):
            dropped += 1
            continue
        kept.append(s)
    out = " ".join(kept).strip()
    return out + (" [machine-specific examples removed]" if dropped else "")


def _redact_kb_dict(kb: dict, alarm: dict) -> dict:
    kb = dict(kb)
    for k in ("alarm_trigger", "how_to_read_the_chart", "how_it_works", "what_this_monitors", "key_relationship"):
        if kb.get(k):
            kb[k] = redact_kb(kb[k], alarm)
    kb["causes"] = [dict(c, **{f: redact_kb(c.get(f), alarm) for f in ("cause", "how_it_shows", "how_to_verify", "how_to_fix")})
                    for c in (kb.get("causes") or []) if isinstance(c, dict)]
    kb["checking_steps"] = [dict(s, **{f: redact_kb(s.get(f), alarm) for f in ("action", "what_it_means")})
                            if isinstance(s, dict) else {"step": i, "action": redact_kb(str(s), alarm)}
                            for i, s in enumerate(kb.get("checking_steps") or [], 1)]
    kb["historical_example"] = ""   # never shown to the model: it is a past outcome
    return kb


def build_evidence(alarm: dict, usecase: dict, chart: dict, kb: dict, ctx: dict, settings: Optional[Settings] = None) -> list[dict]:
    kb.update(_redact_kb_dict(kb, alarm))
    ev = [_item("E-ALARM", "alarm",
                f"Alarm '{alarm.get('alarmname')}' on {alarm.get('equipment_name') or ''} ({alarm.get('equipment_id')}), "
                f"line {alarm.get('line_name') or alarm.get('line') or '-'}. Element: {alarm.get('anomalyelement')}. "
                f"Tag: {alarm.get('anomalytag')}. From {alarm.get('anomalystarttimestamp')} to {alarm.get('anomalyendtimestamp')}. "
                f"Value stored by the model: {alarm.get('anomalyvalue')}. Status: {alarm.get('anomalystatus')}. "
                f"Parameters: {alarm.get('parameters')}.")]
    if chart.get("found"):
        ev.append(_item("E-CHART", "chart", f"Anomaly chart from the monitoring job: {chart.get('name')} (attached image)."))
    if kb.get("alarm_trigger") or kb.get("platform_rule"):
        thr = "; ".join(f"{k}={v}" for k, v in (kb.get("thresholds") or {}).items())
        ev.append(_item("E-KB-RULE", "kb", f"Alarm rule: {kb.get('alarm_trigger') or ''} Facts file rule: {kb.get('platform_rule') or ''}. "
                                         f"Configured limits: {thr}."))
    if kb.get("how_to_read_the_chart"):
        ev.append(_item("E-KB-CHART", "kb", kb["how_to_read_the_chart"]))
    if kb.get("how_it_works"):
        ev.append(_item("E-KB-MODEL", "kb", f"{kb.get('what_this_monitors') or ''} {kb['how_it_works']}"))
    kb["causes"] = [c for c in (kb.get("causes") or []) if isinstance(c, dict)]
    kb["checking_steps"] = [s if isinstance(s, dict) else {"step": i, "action": str(s)}
                            for i, s in enumerate(kb.get("checking_steps") or [], 1)]
    for c in kb.get("causes") or []:
        ev.append(_item(f"E-KB-CAUSE-{c.get('id')}", "kb_cause",
                        f"Cause {c.get('id')}: {c.get('cause')}. Shows as: {c.get('how_it_shows')}. "
                        f"Verify: {c.get('how_to_verify')}. Fix: {c.get('how_to_fix')}."))
    for s in kb.get("checking_steps") or []:
        ev.append(_item(f"E-KB-STEP-{s.get('step')}", "kb_step", f"Step {s.get('step')}: {s.get('action')} ({s.get('tool')}). {s.get('what_it_means') or ''}"))
    if kb.get("masters_section"):
        ev.append(_item("E-MASTERS", "masters", kb["masters_section"]))
    for i, r in enumerate((ctx.get("cross_alarms") or [])[:30], 1):
        ev.append(_item(f"E-XA-{i}", "cross_alarm",
                        f"{r.get('category')} '{r.get('alarm_name')}' element {r.get('element')}, {r.get('status')}, "
                        f"{r.get('start_ts')} to {r.get('end_ts')}. {r.get('detail') or ''}"))
    for i, r in enumerate((ctx.get("downtime") or [])[:10], 1):
        ev.append(_item(f"E-DT-{i}", "downtime", f"Downtime {r.get('start_ts')} to {r.get('end_ts')}. {r.get('detail') or ''}"))
    h = ctx.get("history") or {}
    if ctx.get("loaded"):
        # P0-H3: one line per earlier alarm episode (comments are de-duplicated by start time in the SQL)
        comments = " | ".join(f"earlier alarm of {c['start']}: technician wrote '{c['comment']}'"
                              f"{' (marked false alarm)' if c['false_alarm'] else ''}"
                              for c in (ctx.get("history_comments") or [])[:8])
        ev.append(_item("E-HIST", "history",
                        f"Same alarm on this machine in the last {ctx.get('history_days', 90)} days: {h.get('n', 0)} separate alarms "
                        f"({h.get('n_30d', 0)} in 30 days), {h.get('false_alarms', 0)} marked false alarm, "
                        f"{h.get('human_comments', 0)} with a technician comment. Comments: {comments or 'none'}. "
                        f"This same alarm is stored {ctx.get('duplicate_rows', 0)} more time(s) (re-written by later daily runs)."))
    # closed loop: what technicians reported for EARLIER alarms of this use case (never this alarm: it would be its own answer key)
    try:
        from .feedback import FeedbackStore
        iid = str(alarm.get("inferenceid") or "").split(".")[0]
        fb = FeedbackStore(settings).evidence_text((usecase or {}).get("code"), alarm, exclude_case=f"inf-{iid}" if iid else None)
        if fb:
            ev.append(_item("E-FB", "feedback", fb))
    except Exception:                                   # feedback must never break a diagnosis
        logger.exception("feedback evidence")
    return ev
