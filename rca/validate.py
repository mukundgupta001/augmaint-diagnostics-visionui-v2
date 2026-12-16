"""Gate G3: check the AI answer against the evidence before anyone sees it."""

from __future__ import annotations

import re

from pydantic import ValidationError

from .evidence import numbers
from .llm import parse_json
from .state import LLMDiagnosis

_PCT = re.compile(r"(?<![\w.])(-?\d+(?:\.\d+)?)\s*%")
_HEDGE = re.compile(r"not enough information|a lead,? not (a )?(verdict|proof)|cannot be (determined|confirmed)|"
                    r"i do not know|cause (is )?unknown|unable to determine|the (kb|evidence) does not say", re.I)
_ACTION = re.compile(r"\b(is|are|was|were|has been|have been) (planned|scheduled|replaced|repaired|cleaned|recorded|done|carried out)\b|"
                     r"\bwere the actions\b|\baction(s)? (taken|recorded)\b", re.I)
TEXT_FIELDS = ("for_management_summary", "what_happened", "why_alarm_raised", "what_went_wrong", "chart_explanation",
               "what_happens_if_not_fixed", "cross_alarm_note", "cause_reason")


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= max(0.5, 0.02 * abs(b))


def validate(raw_text: str, evidence: list[dict], kb: dict, badge_hint: str) -> dict:
    """Returns {ok, errors, answer}. answer is the parsed dict when it parsed."""
    errors: list[str] = []
    try:
        data = parse_json(raw_text)
    except Exception:
        return {"ok": False, "errors": ["The answer is not a JSON object."], "answer": None}
    try:
        ans = LLMDiagnosis.model_validate(data)
    except ValidationError as e:
        msgs = [f"{'.'.join(str(x) for x in er['loc'])}: {er['msg']}" for er in e.errors()[:8]]
        return {"ok": False, "errors": ["The JSON does not match the required keys: " + "; ".join(msgs)], "answer": data}

    ids = {e["id"] for e in evidence}
    cause_ids = {int(c.get("id")) for c in (kb.get("causes") or []) if str(c.get("id", "")).isdigit()}
    step_ids = {int(s.get("step")) for s in (kb.get("checking_steps") or []) if str(s.get("step", "")).isdigit()}

    # cause id must exist in the KB (or UNKNOWN)
    if ans.cause_id != "UNKNOWN":
        if not isinstance(ans.cause_id, int) or ans.cause_id not in cause_ids:
            errors.append(f"cause_id {ans.cause_id!r} is not in the KB cause list {sorted(cause_ids) or '[] (use UNKNOWN)'}.")
    if badge_hint == "CHART ONLY" and ans.cause_id != "UNKNOWN":
        errors.append("There is no KB cause list for this use case: cause_id must be \"UNKNOWN\".")
    if cause_ids and ans.cause_id == "UNKNOWN":
        errors.append("A KB cause list exists: pick the most likely cause id (it is shown as unverified), not UNKNOWN.")
    bad_alt = [a for a in ans.alternative_cause_ids if a not in cause_ids or a == ans.cause_id]
    if bad_alt:
        errors.append(f"alternative_cause_ids {bad_alt} are not other KB cause ids.")

    # no hedging filler; no invented actions / outcomes for this alarm (P0-H4)
    all_text = [getattr(ans, f) or "" for f in TEXT_FIELDS] + [c.text for c in ans.claims]
    for t in all_text:
        m = _HEDGE.search(t)
        if m:
            errors.append(f"Remove the filler '{m.group(0)}': name the most likely cause and the check that confirms it.")
            break
    for c in ans.claims:
        if _ACTION.search(c.text) and not ({"E-HIST", "E-FB"} & set(c.evidence_ids)):
            errors.append(f"Claim '{c.text[:70]}' states an action or outcome without citing E-HIST or E-FB.")
    for f in TEXT_FIELDS:
        m = _ACTION.search(getattr(ans, f) or "")
        if m and not any({"E-HIST", "E-FB"} & set(c.evidence_ids) for c in ans.claims):
            errors.append(f"{f} says '{m.group(0)}', an action or outcome that no evidence records.")

    # every claim cites existing evidence
    for c in ans.claims:
        bad = [i for i in c.evidence_ids if i not in ids]
        if bad:
            errors.append(f"Claim '{c.text[:60]}' cites evidence ids that do not exist: {bad}.")

    # recommended steps come from the KB list
    bad_steps = [n for n in ans.recommended_steps if n not in step_ids]
    if bad_steps:
        errors.append(f"recommended_steps {bad_steps} are not KB check step numbers {sorted(step_ids) or '[]'}.")

    # quoted threshold equals the KB rule
    kb_thr = kb.get("threshold_primary")
    if kb_thr is not None:
        if ans.quoted_threshold is None:
            errors.append(f"quoted_threshold is missing; E-KB-RULE states the limit.")
        elif not _close(float(ans.quoted_threshold), float(kb_thr)):
            errors.append(f"quoted_threshold {ans.quoted_threshold} does not match the KB alarm limit {kb_thr}.")

    # percentages in the text must appear in the evidence or in what was read off the chart
    allowed = [n for e in evidence for n in e.get("numbers", [])] + list(ans.chart_observations.values_read)
    if kb_thr is not None:
        allowed.append(float(kb_thr))
    for f in TEXT_FIELDS:
        for m in _PCT.finditer(getattr(ans, f) or ""):
            v = float(m.group(1))
            if not any(_close(v, a) for a in allowed):
                errors.append(f"{f} says {m.group(0)}, which is not in the evidence or the chart readings.")
    for c in ans.claims:
        for m in _PCT.finditer(c.text):
            v = float(m.group(1))
            if not any(_close(v, a) for a in allowed):
                errors.append(f"A claim says {m.group(0)}, which is not in the evidence or the chart readings.")

    return {"ok": not errors, "errors": errors[:12], "answer": ans.model_dump()}
