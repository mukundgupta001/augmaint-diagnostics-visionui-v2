"""
RCA feedback = the closed loop of the prescriptive system.

After the engineer has read the RCA / report and checked the machine, they say whether the likely cause was right,
what the real cause was, what they did and whether it fixed the problem. This module stores that and turns it into:
  1. a summary on the card ("3 engineers confirmed, 1 said wrong"),
  2. one extra evidence item E-FB for the NEXT diagnosis of the same use case (reports of technicians, never proof),
  3. an export for the KB owner, who decides what goes into the knowledge base (feedback never edits the KB,
     a master or a threshold by itself).

Storage: runs_cache/rca/feedback/<case_id>.jsonl, append-only (every submit is kept; the latest per user counts).
In AWS the same interface moves to DynamoDB.
"""
from __future__ import annotations

import csv
import io
import json
import re
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Optional

from .config import Settings

VERDICTS = ("correct", "partly", "wrong", "not_checked")
OUTCOMES = ("fixed", "not_fixed", "unknown")
USEFUL = ("yes", "no", "not_seen")
CAUSE_KINDS = ("likely", "alternative", "other", "none")
MAX_TEXT = 1000
MAX_PER_USER_CASE = 20

_LOCK = threading.Lock()
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
_PHONE = re.compile(r"(?<!\d)(?:\+?\d[\d\s-]{8,}\d)(?!\d)")
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def clean_text(s: Optional[str], limit: int = MAX_TEXT) -> tuple[str, bool]:
    """Trim, drop control characters and mask e-mail addresses and phone numbers (free text can carry personal data)."""
    s = _CTRL.sub(" ", str(s or "")).strip()
    masked = False
    for rx in (_EMAIL, _PHONE):
        s2 = rx.sub("[removed]", s)
        masked = masked or s2 != s
        s = s2
    return " ".join(s.split())[:limit], masked


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


class FeedbackStore:
    def __init__(self, settings: Optional[Settings] = None):
        self.dir = (settings or Settings()).cache_dir / "feedback"
        self.dir.mkdir(parents=True, exist_ok=True)

    def _p(self, case_id: str) -> Path:
        return self.dir / f"{''.join(c for c in case_id if c.isalnum() or c in '-_')}.jsonl"

    # ── write ────────────────────────────────────────────────────────────
    def add(self, card: dict, user: str, role: str, body: dict) -> dict:
        """Validate and append one feedback record. `card` is the stored RCA card (case, machine, use case)."""
        case_id = card["case_id"]
        verdict = body.get("verdict")
        if verdict not in VERDICTS:
            raise ValueError("Please say whether the likely cause was right (correct, partly, wrong or not checked yet).")
        outcome = body.get("outcome") or "unknown"
        if outcome not in OUTCOMES:
            raise ValueError("outcome must be fixed, not_fixed or unknown")
        useful = body.get("report_useful") or "not_seen"
        if useful not in USEFUL:
            raise ValueError("report_useful must be yes, no or not_seen")
        ac = body.get("actual_cause") or {}
        kind = ac.get("kind") or ("none" if verdict == "not_checked" else "likely")
        if kind not in CAUSE_KINDS:
            raise ValueError("actual_cause.kind is not valid")
        cause_text, m1 = clean_text(ac.get("text"), 300)
        if kind == "other" and not cause_text:
            raise ValueError("Please describe the actual cause (or pick one of the listed causes).")
        action, m2 = clean_text(body.get("action_taken"))
        comment, m3 = clean_text(body.get("comment"))
        dt = body.get("downtime_min")
        try:
            dt = int(dt) if dt not in (None, "") else None
        except (TypeError, ValueError):
            raise ValueError("downtime_min must be a whole number of minutes")
        if dt is not None and not (0 <= dt <= 60 * 24 * 30):
            raise ValueError("downtime_min is out of range")
        steps = {str(k)[:12]: bool(v) for k, v in list((body.get("steps_useful") or {}).items())[:20]}
        al = card.get("alarm") or {}
        rec = {
            "ts": time.time(), "case_id": case_id, "user": user, "role": role,
            "inferenceid": str(al.get("inferenceid") or ""), "alarm_start": al.get("anomalystarttimestamp"),
            "equipment_id": al.get("equipment_id"), "machine": al.get("equipment_name"), "shop_id": al.get("shop_id"),
            "alarmname": al.get("alarmname"), "usecase": (card.get("usecase") or {}).get("code"),
            "badge": card.get("badge"), "kb_status": ((card.get("rca") or {}).get("kb_status")),
            "verdict": verdict,
            "actual_cause": {"kind": kind, "kb_cause_id": ac.get("kb_cause_id"), "text": cause_text},
            "action_taken": action, "outcome": outcome, "downtime_min": dt,
            "false_alarm": bool(body.get("false_alarm")), "report_useful": useful, "steps_useful": steps, "comment": comment,
            "personal_data_masked": bool(m1 or m2 or m3),
        }
        with _LOCK:
            n = sum(1 for r in self.for_case(case_id) if r["user"] == user)
            if n >= MAX_PER_USER_CASE:
                raise ValueError(f"You already sent {MAX_PER_USER_CASE} updates for this alarm.")
            with self._p(case_id).open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec

    # ── read ─────────────────────────────────────────────────────────────
    def for_case(self, case_id: str) -> list[dict]:
        p = self._p(case_id)
        if not p.exists():
            return []
        out = []
        for ln in p.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(ln))
            except json.JSONDecodeError:
                continue
        return out

    def mine(self, case_id: str, user: str) -> Optional[dict]:
        rows = [r for r in self.for_case(case_id) if r["user"] == user]
        return rows[-1] if rows else None

    def all_latest(self) -> list[dict]:
        """Latest record per (case, user) over all cases."""
        out = []
        for p in sorted(self.dir.glob("*.jsonl")):
            latest = {}
            for r in self.for_case(p.stem):
                latest[r["user"]] = r
            out += list(latest.values())
        return out

    def summary(self, usecase: Optional[str] = None, equipment_id: Optional[str] = None, exclude_case: Optional[str] = None,
                exclude_alarm: Optional[tuple] = None, rows: Optional[list] = None) -> dict:
        """Counts over the latest record per user and case. exclude_alarm = (equipment_id, alarm_start): the very alarm
        being diagnosed is never fed back to the model (it would be its own answer key)."""
        rows = self.all_latest() if rows is None else rows
        sel = []
        for r in rows:
            if usecase and r.get("usecase") != usecase:
                continue
            if equipment_id and r.get("equipment_id") != equipment_id:
                continue
            if exclude_case and (r["case_id"] == exclude_case or r["case_id"].startswith(exclude_case + "-")):
                continue
            if exclude_alarm and (r.get("equipment_id"), r.get("alarm_start")) == tuple(exclude_alarm):
                continue
            sel.append(r)
        v = Counter(r["verdict"] for r in sel)
        checked = sum(v[k] for k in ("correct", "partly", "wrong"))
        causes, fixes, steps = Counter(), Counter(), {}
        label = {}
        for r in sel:
            ac = r.get("actual_cause") or {}
            if r["verdict"] in ("correct", "partly") or ac.get("kind") == "other":
                k = f"kb:{ac.get('kb_cause_id')}" if ac.get("kb_cause_id") not in (None, "") else _key(ac.get("text") or "")
                if k and k != "kb:None":
                    causes[k] += 1
                    label.setdefault(k, ac.get("text") or f"KB cause {ac.get('kb_cause_id')}")
            if r["outcome"] == "fixed" and r.get("action_taken"):
                fixes[_key(r["action_taken"])[:120]] += 1
                label.setdefault(_key(r["action_taken"])[:120], r["action_taken"][:140])
            for s, ok in (r.get("steps_useful") or {}).items():
                a = steps.setdefault(s, [0, 0])
                a[1] += 1
                a[0] += 1 if ok else 0
        dts = [r["downtime_min"] for r in sel if r.get("downtime_min") is not None]
        return {
            "reports": len(sel), "cases": len({r["case_id"] for r in sel}), "verdicts": {k: v.get(k, 0) for k in VERDICTS},
            "checked": checked, "correct_pct": round(100 * (v["correct"] + 0.5 * v["partly"]) / checked) if checked else None,
            "fixed": sum(1 for r in sel if r["outcome"] == "fixed"), "not_fixed": sum(1 for r in sel if r["outcome"] == "not_fixed"),
            "false_alarms": sum(1 for r in sel if r.get("false_alarm")),
            "causes": [{"label": label[k], "n": n} for k, n in causes.most_common(4)],
            "fixes": [{"label": label[k], "n": n} for k, n in fixes.most_common(3)],
            "steps": {k: {"helpful": a[0], "of": a[1]} for k, a in steps.items()},
            "avg_downtime_min": round(sum(dts) / len(dts)) if dts else None,
        }

    # ── feed back into the next diagnosis ────────────────────────────────
    def evidence_text(self, usecase: Optional[str], alarm: dict, exclude_case: Optional[str] = None) -> Optional[str]:
        """Text of evidence item E-FB, or None while nobody has reported on an earlier alarm of this use case."""
        if not usecase:
            return None
        s = self.summary(usecase=usecase, exclude_case=exclude_case,
                         exclude_alarm=(alarm.get("equipment_id"), alarm.get("anomalystarttimestamp")))
        if not s["checked"]:
            return None
        v = s["verdicts"]
        parts = [f"Technician feedback on {s['reports']} earlier alarm report(s) of this use case ({usecase}): the AI's likely cause was "
                 f"judged correct {v['correct']} time(s), partly correct {v['partly']} time(s) and wrong {v['wrong']} time(s)."]
        if s["causes"]:
            parts.append("Causes the technicians found: " + "; ".join(f"{c['label']} ({c['n']})" for c in s["causes"][:3]) + ".")
        if s["fixes"]:
            parts.append("Actions reported as fixing it: " + "; ".join(f"{c['label'][:90]} ({c['n']})" for c in s["fixes"][:2]) + ".")
        if s["false_alarms"]:
            parts.append(f"{s['false_alarms']} of these were reported as false alarms.")
        parts.append("These are reports from technicians about other alarms, not confirmed facts about this alarm.")
        return " ".join(parts)

    # ── export for the KB owner ──────────────────────────────────────────
    def export_csv(self) -> str:
        cols = ["time_utc", "case_id", "usecase", "machine", "alarmname", "alarm_start", "verdict", "cause_kind", "kb_cause_id",
                "actual_cause", "action_taken", "outcome", "downtime_min", "false_alarm", "report_useful", "kb_status", "comment"]
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(cols)
        for r in self.all_latest():
            ac = r.get("actual_cause") or {}
            w.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(r["ts"])), r["case_id"], r.get("usecase"), r.get("machine"),
                        r.get("alarmname"), r.get("alarm_start"), r["verdict"], ac.get("kind"), ac.get("kb_cause_id"), ac.get("text"),
                        r.get("action_taken"), r["outcome"], r.get("downtime_min"), r.get("false_alarm"), r.get("report_useful"),
                        r.get("kb_status"), r.get("comment")])
        return buf.getvalue()
