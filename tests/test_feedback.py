"""Offline tests of the RCA feedback loop (no AWS, no DB, no Bedrock)."""
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from rca import evidence as EV  # noqa: E402
from rca.config import Settings  # noqa: E402
from rca.feedback import FeedbackStore, clean_text  # noqa: E402
from rca.validate import validate  # noqa: E402


@pytest.fixture()
def st(tmp_path):
    s = Settings()
    s.cache_dir = tmp_path
    return FeedbackStore(s), s


def card(case="inf-100", eq="EQ1", start="2026-12-02 09:55:25", code="SAM", name="TCH_250C"):
    return {"case_id": case, "badge": "KB-BACKED",
            "alarm": {"inferenceid": case.split("-")[1], "equipment_id": eq, "equipment_name": name, "shop_id": "7",
                      "alarmname": "Spindle Alignment", "anomalystarttimestamp": start},
            "usecase": {"code": code}, "rca": {"kb_status": "draft"}}


def body(**kw):
    b = {"verdict": "correct", "actual_cause": {"kind": "likely", "kb_cause_id": 2, "text": "Tool changer arm not aligned"},
         "action_taken": "Re-aligned the ATC arm", "outcome": "fixed", "downtime_min": 45}
    b.update(kw)
    return b


def test_add_validates_and_masks_personal_data(st):
    s, _ = st
    with pytest.raises(ValueError):
        s.add(card(), "u1", "r", {"verdict": "maybe"})
    with pytest.raises(ValueError):
        s.add(card(), "u1", "r", body(actual_cause={"kind": "other", "text": ""}))      # "other" needs words
    with pytest.raises(ValueError):
        s.add(card(), "u1", "r", body(downtime_min="abc"))
    r = s.add(card(), "u1", "r", body(comment="Call Ramesh on 98765 43210 or ramesh.k@maruti.co.in"))
    assert "98765" not in r["comment"] and "@" not in r["comment"] and r["personal_data_masked"] is True
    assert clean_text("a\x00b  c")[0] == "a b c"


def test_latest_per_user_counts_and_history_is_kept(st):
    s, _ = st
    s.add(card(), "u1", "r", body(verdict="wrong", actual_cause={"kind": "other", "text": "Loose cable"}))
    s.add(card(), "u1", "r", body(verdict="correct"))                    # u1 changed their mind
    s.add(card(), "u2", "r", body(verdict="partly"))
    assert len(s.for_case("inf-100")) == 3                                # nothing is overwritten
    sm = s.summary(usecase="SAM")
    assert sm["reports"] == 2 and sm["verdicts"]["correct"] == 1 and sm["verdicts"]["partly"] == 1 and sm["verdicts"]["wrong"] == 0
    assert sm["correct_pct"] == 75 and sm["fixed"] == 2
    assert s.mine("inf-100", "u1")["verdict"] == "correct"
    assert s.summary(usecase="PGAN")["reports"] == 0


def test_causes_and_fixes_are_grouped(st):
    s, _ = st
    for i in range(3):
        s.add(card(case=f"inf-{200 + i}", start=f"2026-12-0{i + 1} 01:00:00"), f"u{i}", "r", body())
    s.add(card(case="inf-210", start="2026-12-09 01:00:00"), "u9", "r", body(verdict="wrong", actual_cause={"kind": "other", "text": "Broken sensor"}, outcome="not_fixed", action_taken="Replaced sensor"))
    sm = s.summary(usecase="SAM")
    assert sm["causes"][0] == {"label": "Tool changer arm not aligned", "n": 3}
    assert sm["fixes"][0]["n"] == 3 and sm["not_fixed"] == 1


def test_the_alarm_being_diagnosed_is_never_fed_back_to_itself(st):
    """Label leak: feedback on THIS alarm must not reach the evidence of its own diagnosis."""
    s, set_ = st
    s.add(card(case="inf-100"), "u1", "r", body())
    assert s.evidence_text("SAM", card()["alarm"], exclude_case="inf-100") is None            # only itself reported
    s.add(card(case="inf-101", start="2026-12-05 03:00:00"), "u2", "r", body(verdict="wrong", actual_cause={"kind": "other", "text": "Cable"}))
    t = s.evidence_text("SAM", card()["alarm"], exclude_case="inf-100")
    assert t and "1 earlier alarm report" in t and "wrong 1 time" in t and "Tool changer" not in t
    # the same episode stored under a legacy case id is excluded as well
    s.add(card(case="inf-100-legacy"), "u3", "r", body())
    assert "2 earlier" not in s.evidence_text("SAM", card()["alarm"], exclude_case="inf-100")


def test_feedback_becomes_evidence_E_FB(st):
    s, settings = st
    s.add(card(case="inf-101", start="2026-12-05 03:00:00"), "u2", "r", body())
    alarm = dict(card()["alarm"], alarmname="Spindle Alignment", anomalyelement="x", anomalytag="y", anomalyendtimestamp="z")
    ev = EV.build_evidence(alarm, {"code": "SAM"}, {"found": False}, {"causes": [], "checking_steps": []}, {"loaded": False}, settings=settings)
    fb = [e for e in ev if e["id"] == "E-FB"]
    assert len(fb) == 1 and fb[0]["kind"] == "feedback" and "technicians" in fb[0]["text"].lower()
    # another use case sees nothing
    ev2 = EV.build_evidence(alarm, {"code": "PGAN"}, {"found": False}, {"causes": [], "checking_steps": []}, {"loaded": False}, settings=settings)
    assert not [e for e in ev2 if e["id"] == "E-FB"]


def test_validator_accepts_E_FB_for_outcome_claims():
    ev = [{"id": "E-ALARM", "kind": "alarm", "text": "x", "numbers": []}, {"id": "E-FB", "kind": "feedback", "text": "x", "numbers": []},
          {"id": "E-KB-CAUSE-1", "kind": "kb_cause", "text": "x", "numbers": []}]
    raw = ('{"cause_id": 1, "alternative_cause_ids": [], "claims": [{"text": "Technicians reported the arm was replaced on earlier alarms.", '
           '"evidence_ids": ["E-FB"]}], "chart_observations": {"values_read": {}}, "recommended_steps": [], "quoted_threshold": null}')
    v = validate(raw, ev, {"causes": [{"id": 1, "cause": "c"}]}, "KB-BACKED")
    assert not [e for e in v.get("errors", []) if "without citing" in e], v


def test_export_csv_has_the_review_columns(st):
    s, _ = st
    s.add(card(), "u1", "r", body(comment="fine"))
    head, row = s.export_csv().splitlines()[:2]
    assert head.startswith("time_utc,case_id,usecase") and "Re-aligned the ATC arm" in row and "fixed" in row
