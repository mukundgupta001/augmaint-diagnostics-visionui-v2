"""
The AI step. The model reads the chart and the numbered evidence, picks a KB cause id (or UNKNOWN) and
writes the plain-language explanation. It does NOT set severity, priority, confidence or downtime.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Optional, Protocol

from .config import PROMPT_VERSION, Settings

logger = logging.getLogger("rca.llm")

SYSTEM_PROMPT = """You are a senior maintenance engineer at a car plant. You explain a machine alarm to a line technician in short, plain English.

Hard rules:
1. Use ONLY the numbered evidence you are given and the attached chart. If something is not in the evidence, leave it out (do not write 'I do not know' sentences); never fill the gap with invented facts.
2. Every claim in "claims" must cite the evidence ids it rests on (e.g. ["E-CHART", "E-KB-RULE"]).
3. "cause_id" is the id of the MOST LIKELY cause from the KB cause list (E-KB-CAUSE-<id>). Always pick one, even when the evidence is thin; the report labels it "likely cause, unverified, confirm on the machine". Put up to 2 next most likely KB cause ids in "alternative_cause_ids". Use "UNKNOWN" ONLY when there is no KB cause list at all.
3b. Do not write hedging filler such as "not enough information", "a lead, not a verdict", "cannot be determined", "I do not know the cause". Say what is most likely and what check confirms it.
3c. Never say an action is planned, was done, was recorded or was replaced, unless that claim cites E-HIST (an earlier alarm's technician comment) or E-FB (technician feedback on earlier alarms). The current alarm has no outcome yet.
3d. E-FB, when present, is what technicians reported for EARLIER alarms of this use case (which cause they found, what fixed it). Use it only to rank the KB causes, and say "technicians reported ..." when you rely on it. It is not proof for this alarm, and never name a cause that is not in the KB cause list.
4. "quoted_threshold" is the alarm limit exactly as written in E-KB-RULE (a number). If E-KB-RULE is missing, use null.
5. Any number you write in the text must come from the evidence or from what you read on the chart; put chart readings in chart_observations.values_read.
6. Do not give severity, priority, confidence or downtime: the system computes them.
7. No machine-learning words (regression, model accuracy, feature, R-squared). Say "the system expected ...".
8. "recommended_steps" are step numbers from the KB check list (E-KB-STEP-<n>) to do first. Empty if there is no list.

Return ONLY one JSON object, no markdown, with exactly these keys:
{"chart_observations": {"what_is_plotted": str, "abnormal_part": str, "when": str, "values_read": [number], "matches_alarm_rule": "yes"|"no"|"unclear"},
 "quoted_threshold": number|null,
 "cause_id": int|"UNKNOWN",
 "alternative_cause_ids": [int],
 "cause_reason": str,
 "claims": [{"text": str, "evidence_ids": [str]}],
 "recommended_steps": [int],
 "for_management_summary": str,
 "what_happened": str,
 "why_alarm_raised": str,
 "what_went_wrong": str,
 "chart_explanation": str,
 "what_happens_if_not_fixed": str,
 "cross_alarm_note": str,
 "failure_mode": str}"""


def build_prompt(alarm: dict, usecase: dict, evidence: list[dict], badge_hint: str,
                 feedback: Optional[list[str]] = None) -> str:
    lines = [
        f"Alarm case: {usecase.get('display_name') or alarm.get('alarmname')} ({usecase.get('code')}) on "
        f"{alarm.get('equipment_name') or alarm.get('equipment_id')}.",
        "",
        "=== NUMBERED EVIDENCE ===",
    ]
    lines += [f"[{e['id']}] {e['text']}" for e in evidence]
    lines.append("")
    if badge_hint == "CHART ONLY":
        lines.append("There is NO KB cause list for this use case: describe what the chart shows against the alarm rule, "
                     "set cause_id to \"UNKNOWN\" and recommended_steps to [].")
    else:
        lines.append("Pick the KB cause that best matches the chart and the other evidence (always one), plus up to 2 alternatives.")
    if feedback:
        lines.append("")
        lines.append("Your previous answer was rejected by the checker for these reasons. Fix them and answer again:")
        lines += [f"- {f}" for f in feedback]
    lines.append("")
    lines.append("Return ONLY the JSON object.")
    return "\n".join(lines)


class LLM(Protocol):
    model_id: str

    def complete(self, system: str, prompt: str, image: Optional[bytes]) -> dict: ...


class BedrockLLM:
    """Bedrock Converse. Reads every text block (newer models can return thinking blocks first)."""

    def __init__(self, settings: Settings | None = None):
        import boto3
        from botocore.config import Config as BotoConfig

        self.s = settings or Settings()
        sess = boto3.Session(profile_name=self.s.bedrock_profile, region_name=self.s.region) if self.s.bedrock_profile \
            else boto3.Session(region_name=self.s.region)
        self.client = sess.client("bedrock-runtime", config=BotoConfig(read_timeout=300, retries={"max_attempts": 3}))
        self.model_id = self.s.model_id

    def complete(self, system: str, prompt: str, image: Optional[bytes]) -> dict:
        content = []
        if image:
            content.append({"image": {"format": "png", "source": {"bytes": image}}})
        content.append({"text": prompt})
        cfg = {"maxTokens": self.s.max_tokens}
        if self.s.temperature is not None:
            cfg["temperature"] = self.s.temperature
        t0 = time.time()
        # cachePoint: the fixed system prompt is reused by every RCA call (ignored by Bedrock if below the model minimum)
        r = self.client.converse(modelId=self.model_id, system=[{"text": system}, {"cachePoint": {"type": "default"}}],
                                 messages=[{"role": "user", "content": content}], inferenceConfig=cfg)
        text = "\n".join(b["text"] for b in r["output"]["message"]["content"] if "text" in b).strip()
        u = r.get("usage", {})
        secs = round(time.time() - t0, 1)
        try:
            from . import usage as US
            b = US.bound()
            rec = US.record(b.get("feature") or "rca", self.model_id, u, user=b.get("user"), seconds=secs, ref=b.get("ref"),
                            settings=self.s)
        except Exception:  # the ledger must never break a diagnosis
            logger.exception("usage record failed")
            rec = {}
        return {"text": text, "model_id": self.model_id, "seconds": secs,
                "input_tokens": u.get("inputTokens"), "output_tokens": u.get("outputTokens"),
                "cache_read_tokens": u.get("cacheReadInputTokens"), "cache_write_tokens": u.get("cacheWriteInputTokens"),
                "usd": rec.get("usd"), "stop_reason": r.get("stopReason"), "prompt_version": PROMPT_VERSION}


class FakeLLM:
    """Offline stand-in: answers from the evidence so the graph can be tested without Bedrock."""

    model_id = "fake"

    def __init__(self, behaviour: str = "good"):
        self.behaviour = behaviour  # good | bad_cause | bad_then_good | not_json
        self.calls = 0

    def complete(self, system: str, prompt: str, image: Optional[bytes]) -> dict:
        self.calls += 1
        causes = [int(m) for m in re.findall(r"\[E-KB-CAUSE-(\d+)\]", prompt)]
        steps = [int(m) for m in re.findall(r"\[E-KB-STEP-(\d+)\]", prompt)]
        thr = None
        m = re.search(r"\[E-KB-RULE\].*?Configured limits: ([^\n]*)", prompt)
        if m:
            nums = re.findall(r"alarm_threshold_[a-z]+=(-?\d+(?:\.\d+)?)", m.group(1))
            thr = float(nums[0]) if nums else None
        bad = self.behaviour == "bad_cause" or (self.behaviour == "bad_then_good" and self.calls == 1)
        if self.behaviour == "not_json":
            return {"text": "I think the spindle is fine.", "model_id": self.model_id}
        ans = {
            "chart_observations": {"what_is_plotted": "signal over time", "abnormal_part": "end of the window",
                                   "when": "last days", "values_read": [], "matches_alarm_rule": "yes" if image else "unclear"},
            "quoted_threshold": thr,
            "cause_id": 999 if bad else (causes[0] if causes else "UNKNOWN"),
            "alternative_cause_ids": causes[1:3] if not bad else [],
            "cause_reason": "matches the first KB cause" if causes else "no KB cause list",
            "claims": [{"text": "The alarm rule was met.", "evidence_ids": ["E-ALARM"] + (["E-KB-RULE"] if thr is not None else [])}],
            "recommended_steps": steps[:2],
            "for_management_summary": "Alarm needs a check.", "what_happened": "The monitored signal moved away from normal.",
            "why_alarm_raised": "The alarm rule was met.", "what_went_wrong": "See the KB cause.",
            "chart_explanation": "The chart shows the signal.", "what_happens_if_not_fixed": "It may get worse.",
            "cross_alarm_note": "None noted.", "failure_mode": "abnormal signal",
        }
        return {"text": json.dumps(ans), "model_id": self.model_id}


def parse_json(text: str) -> dict:
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        a, b = t.find("{"), t.rfind("}")
        if a >= 0 and b > a:
            return json.loads(t[a:b + 1])
        raise
