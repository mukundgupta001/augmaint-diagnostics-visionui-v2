"""
Offline tests for the diagnose_alarm graph (no AWS, no DB, no Bedrock).
Run: uv run --with-requirements requirements.txt --with pytest python -m pytest tests/test_rca_graph.py -q
"""

import hashlib
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from rca.config import Settings  # noqa: E402
from rca.graph import build_graph, diagnose  # noqa: E402
from rca.llm import FakeLLM  # noqa: E402
from rca.validate import validate  # noqa: E402

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
       b"\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82")


class StubCharts:
    def __init__(self, found=True):
        self.found = found

    def fetch(self, uri):
        if not self.found:
            return {"found": False, "uri": uri, "reason": "chart could not be read from S3 (NoSuchKey)"}
        return {"found": True, "uri": uri, "bytes": PNG, "sha256": hashlib.sha256(PNG).hexdigest(), "name": "x.png"}


SHM_ROW = {"alarmname": "Spindle Health Monitoring Alarm", "equipment_id": "1KCJCHMAC00100A",
           "anomalystarttimestamp": "2026-12-07 09:57:09", "anomalyendtimestamp": "2026-12-07 14:00:00",
           "anomalyvalue": "14.2", "anomalystatus": "OPEN",
           "anomalygraph": "s3://de-iot-prod-s3-augmaint-anomaly-data/anomaly/SHM_JCH_100A_x_anomaly.png"}
TIEBAR_ROW = {"alarmname": "Tiebar Health Monitoring", "equipment_id": "KC1HPAHPC25002",
              "anomalystarttimestamp": "2026-12-01 00:00:00", "anomalyvalue": "14.5", "anomalystatus": "OPEN",
              "anomalygraph": "s3://de-iot-prod-s3-augmaint-anomaly-data/anomaly/HPDC_B3_x_tiebar_anomaly.png"}


@pytest.fixture()
def settings(tmp_path):
    s = Settings()
    s.cache_dir = tmp_path / "cache"
    s.legacy_out_dir = tmp_path / "legacy"
    return s


def run(settings, row, behaviour="good", found=True, draft=False):
    llm = FakeLLM(behaviour)
    g = build_graph("grounded", settings=settings, llm=llm, charts=StubCharts(found), offline=True, allow_draft_kb=draft)
    return diagnose(g, {"alarm": dict(row)}), llm


def test_kb_backed_happy_path(settings):
    out, llm = run(settings, SHM_ROW)
    card = out["card"]
    assert card["usecase"]["code"] == "SHM"
    assert card["badge"] == "KB-BACKED"
    assert card["ai"]["validation_ok"] is True and llm.calls == 1
    assert card["rca"]["severity"] in ("LOW", "MEDIUM", "HIGH", "CRITICAL")
    assert card["rca"]["likely_cause"]["kb_cause_id"] is not None
    assert "unverified" in card["rca"]["likely_cause"]["label"]
    assert card["rca"]["what_to_do_now"], "checks come from the KB"


def test_no_chart_means_no_ai(settings):
    out, llm = run(settings, SHM_ROW, found=False)
    assert out["card"]["badge"] == "NO EVIDENCE"
    assert llm.calls == 0
    assert out["card"]["rca"]["severity"] in ("LOW", "MEDIUM"), "badge cap"


def test_chart_only_without_reviewed_kb(settings):
    out, _ = run(settings, TIEBAR_ROW, draft=False)
    assert out["card"]["usecase"]["code"] == "TIEBAR"
    assert out["card"]["badge"] == "CHART ONLY"
    assert out["card"]["rca"]["likely_cause"]["kb_cause_id"] is None


def test_draft_kb_enables_causes(settings):
    out, _ = run(settings, TIEBAR_ROW, draft=True)
    assert out["card"]["badge"] == "KB-BACKED"
    assert "DRAFT" in out["card"]["rca"]["kb_source"]


def test_invalid_cause_retried_then_needs_review(settings):
    out, llm = run(settings, SHM_ROW, behaviour="bad_cause")
    assert llm.calls == settings.max_llm_attempts
    assert out["card"]["badge"] == "NEEDS REVIEW"
    assert any("cause_id" in e for e in out["card"]["ai"]["validation_errors"])
    assert out["card"]["rca"]["likely_cause"]["kb_cause_id"] is None, "unvalidated text is not shown"


def test_retry_fixes_answer(settings):
    out, llm = run(settings, SHM_ROW, behaviour="bad_then_good")
    assert llm.calls == 2
    assert out["card"]["badge"] == "KB-BACKED"


def test_not_json_needs_review(settings):
    out, _ = run(settings, SHM_ROW, behaviour="not_json")
    assert out["card"]["badge"] == "NEEDS REVIEW"


def test_unknown_alarm_is_facts_only(settings):
    # unknown alarm name AND a chart named after the machine (no use-case prefix) -> nothing to route on
    out, llm = run(settings, dict(SHM_ROW, alarmname="Some New Alarm Type",
                                  anomalygraph="s3://bucket/anomaly/HPDC_B9_2026-12-01_anomaly.png"))
    assert out["card"]["badge"] == "FACTS ONLY"
    assert llm.calls == 0


def test_cache_hit_skips_ai(settings):
    llm = FakeLLM("good")
    g = build_graph("grounded", settings=settings, llm=llm, charts=StubCharts(), offline=True)
    diagnose(g, {"alarm": dict(SHM_ROW)})
    out = diagnose(g, {"alarm": dict(SHM_ROW)})
    assert out.get("cached") is True and llm.calls == 1


def test_validator_rejects_wrong_threshold_and_unknown_evidence():
    ev = [{"id": "E-ALARM", "numbers": [14.2]}, {"id": "E-KB-RULE", "numbers": [10.0, 5.0]}]
    kb = {"causes": [{"id": 1}], "checking_steps": [{"step": 1}], "threshold_primary": 10.0}
    ans = ('{"chart_observations": {"what_is_plotted": "x", "abnormal_part": "y", "values_read": [], '
           '"matches_alarm_rule": "yes"}, "quoted_threshold": 35, "cause_id": 1, "cause_reason": "r", '
           '"claims": [{"text": "load is 38% above normal", "evidence_ids": ["E-NOPE"]}], "recommended_steps": [7], '
           '"for_management_summary": "a", "what_happened": "b", "why_alarm_raised": "c", "what_went_wrong": "d", '
           '"chart_explanation": "e", "what_happens_if_not_fixed": "f", "cross_alarm_note": "g", "failure_mode": "h"}')
    v = validate(ans, ev, kb, "KB-BACKED")
    text = " ".join(v["errors"])
    assert not v["ok"]
    assert "quoted_threshold 35" in text
    assert "E-NOPE" in text
    assert "recommended_steps [7]" in text
    assert "38%" in text


def test_kb_redaction_removes_this_machine():
    from rca.evidence import redact_kb
    alarm = {"equipment_name": "HPDC_B3", "equipment_id": "KC1HPAHPC25002"}
    txt = "Lasting imbalance is a set-up fault. On HPDC_B3 OP_LW was 14 points low. 2026-09-05: technician comment safety hook."
    out = redact_kb(txt, alarm)
    assert "HPDC_B3" not in out and "safety hook" not in out and "set-up fault" in out


def test_validator_rejects_hedging_and_invented_action():
    ev = [{"id": "E-ALARM", "numbers": []}, {"id": "E-CHART", "numbers": []}]
    kb = {"causes": [{"id": 1}, {"id": 2}], "checking_steps": [], "threshold_primary": None}
    base = ('{"chart_observations": {"what_is_plotted": "x", "abnormal_part": "y", "values_read": [], "matches_alarm_rule": "yes"}, '
            '"quoted_threshold": null, "cause_id": %s, "alternative_cause_ids": [], "cause_reason": "r", '
            '"claims": [{"text": "%s", "evidence_ids": ["E-CHART"]}], "recommended_steps": [], '
            '"for_management_summary": "a", "what_happened": "b", "why_alarm_raised": "c", "what_went_wrong": "%s", '
            '"chart_explanation": "e", "what_happens_if_not_fixed": "f", "cross_alarm_note": "g", "failure_mode": "h"}')
    v = validate(base % ('"UNKNOWN"', "ok", "not enough information"), ev, kb, "KB-BACKED")
    msg = " ".join(v["errors"])
    assert "not UNKNOWN" in msg and "filler" in msg
    v = validate(base % ("1", "The track was cleaned", "door drag"), ev, kb, "KB-BACKED")
    assert any("E-HIST" in e for e in v["errors"])
    v = validate(base % ("1", "The door drags in one zone", "door drag"), ev, kb, "KB-BACKED")
    assert v["ok"], v["errors"]
