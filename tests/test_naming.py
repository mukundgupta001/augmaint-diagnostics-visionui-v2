"""Operator names: 'axis 0' and raw tags become the names from the Parameter Master (JCH_70B is in the local masters)."""
import pytest

from rca import naming as N

EQ = "1KCJCHMAC00070B"


@pytest.fixture(autouse=True)
def need_master():
    if not N.axis_names(EQ, 1):
        pytest.skip("Parameter Master for JCH_70B not available")


def test_axis_and_tag_names():
    assert N.axis_names(EQ, 1)[0] == "X1" and N.axis_names(EQ, 1)[1] == "Y1" and N.axis_names(EQ, 1)[2] == "Z1"
    assert N.tag_display(EQ, "ServoCurrentPer_0_path1_JCH_70B") == "SERVO LOAD CURRENT (%) X1-AXIS"
    assert N.tag_display(EQ, "NoSuchTag_9") == "NoSuchTag_9"


def test_text_rewrite():
    ax = N.axis_names(EQ, 1)
    t = "Find the panel(s) with red dots: top = axis 0 (usually X), middle = axis 1 (usually Y), bottom = axis 2 (usually Z)."
    assert N.humanize(t, ax) == "Find the panel(s) with red dots: top = X1 axis, middle = Y1 axis, bottom = Z1 axis."
    assert N.humanize("abnormal axis 0 current; an axis-1 current", ax) == "abnormal X1 axis current; the Y1 axis current"
    assert N.humanize("the top panel (axis 0)", ax) == "the top panel (X1 axis)"


def test_card_copy_keeps_ids_and_source():
    card = {"case_id": "inf-1", "alarm": {"equipment_id": EQ, "anomalytag": "ServoCurrentPer_0_path1_JCH_70B"},
            "rca": {"what_happened": "axis 0 current high on ServoCurrentPer_0_path1_JCH_70B", "kb_source": "axis 0 file"},
            "evidence": [{"id": "E-ALARM", "text": "axis 0"}]}
    out = N.present_card(card)
    assert out["rca"]["what_happened"] == "SERVO LOAD CURRENT (%) X1-AXIS high on SERVO LOAD CURRENT (%) X1-AXIS"
    assert out["rca"]["kb_source"] == "axis 0 file" and out["evidence"][0]["text"] == "axis 0"
    assert card["rca"]["what_happened"].startswith("axis 0")          # stored card unchanged
    assert out["signal_names"]["alarm_signal"] == "SERVO LOAD CURRENT (%) X1-AXIS"
