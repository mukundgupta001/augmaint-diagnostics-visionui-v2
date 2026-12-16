"""Offline tests: chat routing rules, number check, session / cost limits (no AWS)."""
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from rca import chat as C  # noqa: E402
from rca.chat_store import ChatStore, LimitError  # noqa: E402
from rca.config import Settings  # noqa: E402


@pytest.fixture(autouse=True)
def no_rater(monkeypatch):
    # the rater must not be called for rule-matched questions; make it obvious if it is
    monkeypatch.setattr(C, "client", lambda: (_ for _ in ()).throw(AssertionError("rater called")))


@pytest.mark.parametrize("q,level", [
    ("hi", "basic"), ("Thanks!", "basic"), ("how many alarms today in MC-GP5?", "basic"),
    ("what does SPIM mean", "basic"), ("help", "basic"),
    ("Generate a report for my shop for the last 7 days", "needs_report"), ("diagnose this alarm", "needs_report"),
    ("Why did this alarm trigger?", "normal"), ("Do a full 5 Why + 1 How analysis of this alarm", "normal"),
])
def test_rules(q, level):
    r = C.route(q)
    assert r["level"] == level and r["by"] == "rule"


def test_models_follow_the_rule():
    M = C.cfg()["models"]
    assert C.model_for("normal") == M["chat"] and "sonnet-5-5" in M["chat"]
    assert C.model_for("basic") == M["basic"] and "haiku-5-5" in M["basic"]
    assert C.model_for("needs_report") == M["basic"]          # chat only starts the job ...
    assert "opus-5-5" in M["report"]                           # ... the job uses Opus


def test_unknown_question_goes_up_when_rater_fails(monkeypatch):
    monkeypatch.setattr(C, "client", lambda: (_ for _ in ()).throw(RuntimeError("down")))
    assert C.route("tell me about the spindle on that machine")["level"] == "normal"


def test_number_check():
    src = '{"alarms_total": 249, "open": 140, "value": 1.8, "start": "2026-12-11 03:36:11"}'
    assert C.unsupported_numbers("There are 249 alarms, 140 open. Value 1.8 at 2026-12-11 03:36. [alarm list]", src) == []
    assert C.unsupported_numbers("Downtime was 37 hours.", src) == ["37"]
    assert C.unsupported_numbers("Why 3: check step 2 first.", src) == []
    # dates written other ways (and date parts) must not count as invented numbers
    assert C.unsupported_numbers("Started 11 Dec 2026, also Dec 11, 2026 and 11/12/2026; year 2026.", src) == []
    assert C.unsupported_numbers("Started 14 Dec 2026.", src) == []          # day-month text form, not a value
    assert C.unsupported_numbers("Value was 1.8 on 11-12-2026, then 7.5.", src) == ["7.5"]
    # durations derived from two source timestamps are allowed; other durations are not
    s2 = "first low 2026-12-11 03:36:11, last low 2026-12-11 17:42:40, down 2026-12-11 03:35 to 2026-12-11 08:52"
    assert C.unsupported_numbers("It was still low about 14 hours later.", s2) == []
    assert C.unsupported_numbers("The machine was down for 317 minutes (about 5.3 hours).", s2) == []
    assert C.unsupported_numbers("It was low for 20 hours.", s2) == ["20"]


def test_failed_check_escalates_and_retry_is_internal(monkeypatch, tmp_path):
    calls = []

    class Fake:
        def converse(self, modelId, messages, **kw):
            calls.append((modelId, [dict(m) for m in messages]))
            text = "There are 37 alarms." if len(calls) == 1 else "There are 2 alarms."
            return {"output": {"message": {"role": "assistant", "content": [{"text": text}]}},
                    "stopReason": "end_turn", "usage": {}}

    monkeypatch.setattr(C, "client", lambda: Fake())
    monkeypatch.setattr(C, "_rec", lambda *a, **k: {"usd": 0.0})     # keep the real ledger clean
    s = Settings(); s.cache_dir = tmp_path
    g = C.build_chat_graph(ChatStore(C.cfg()["limits"], s))
    out = g.invoke({"user": "u", "sid": "x", "text": "how many alarms today", "ctx": {"shop_id": 7, "open": 2}, "history": []})
    M = C.cfg()["models"]
    assert calls[0][0] == M["basic"] and calls[1][0] == M["chat"]
    assert out["route"]["escalated"] and "37" in out["route"]["escalation_reason"]
    assert out["answer"] == "There are 2 alarms." and out["check"]["ok"]
    retry = calls[1][1]
    assert [m["role"] for m in retry[:3]] == ["user", "assistant", "user"]
    assert retry[0]["content"][0]["text"] == "how many alarms today"      # the user's words are not edited
    assert "Do not mention this check" in retry[2]["content"][0]["text"]


def test_session_limits(tmp_path):
    s = Settings(); s.cache_dir = tmp_path
    st = ChatStore({"max_active_sessions_per_user": 3, "session_ttl_hours": 24, "max_messages_per_session": 2,
                    "max_messages_per_user_per_day": 3, "max_report_jobs_per_user_per_day": 1}, s)
    ids = [st.create("u1")["id"] for _ in range(3)]
    with pytest.raises(LimitError):
        st.create("u1")
    st.create("u2")                                   # other users are not affected
    st.delete("u1", ids[0]); st.create("u1")          # closing one frees a slot
    st.check_and_count("u1", ids[1]); st.append("u1", ids[1], {"role": "user", "text": "a"})
    st.check_and_count("u1", ids[1]); st.append("u1", ids[1], {"role": "user", "text": "b"})
    with pytest.raises(LimitError):
        st.check_and_count("u1", ids[1])             # per-session cap
    st.check_and_count("u1", ids[2])
    with pytest.raises(LimitError):
        st.check_and_count("u1", ids[2])             # daily cap (3)
    st.check_and_count("u1", ids[2], "report_job")
    with pytest.raises(LimitError):
        st.check_and_count("u1", ids[2], "report_job")
    with pytest.raises(KeyError):
        st.get("u2", ids[1])                         # cannot read another user's chat


def test_sessions_expire_after_one_day(tmp_path):
    s = Settings(); s.cache_dir = tmp_path
    st = ChatStore({"max_active_sessions_per_user": 3, "session_ttl_hours": 24}, s)
    d = st.create("u1")
    p = st._p(d["id"]); raw = p.read_text(encoding="utf-8").replace(str(d["created"]), str(time.time() - 25 * 3600))
    p.write_text(raw, encoding="utf-8")
    assert st.list_sessions("u1") == []


def test_model_versions_are_not_invented_numbers():
    """'Sonnet 5.5' / 'Haiku 5.5' in an answer about the assistant itself must not fail the number check (it used to,
    which threw the cheap answer away and redid it on Sonnet)."""
    ans = ("I use Claude Haiku 5.5 for simple questions, Sonnet 5.5 for normal chat and Opus 5.5 for reports. "
           "Your daily cap is $6.00 and chats are limited to 3 open at a time.")
    assert C.unsupported_numbers(ans, "") == []
    assert C.unsupported_numbers("Downtime was 37 hours on Sonnet 5.5.", "") == ["37"]         # real values are still caught
    assert C.unsupported_numbers("The load was 7.5 %.", "") == ["7.5"]


def test_off_topic_gets_a_fixed_reply_without_a_model_call(monkeypatch):
    calls = []

    class FakeBedrock:
        def converse(self, **kw):
            calls.append(kw["modelId"])
            return {"output": {"message": {"content": [{"text": '{"level": "off_topic", "confidence": 0.93}'}]}}, "usage": {"inputTokens": 150, "outputTokens": 12}}
    monkeypatch.setattr(C, "client", lambda: FakeBedrock())
    r = C.route("promotion kab guru")
    assert r["level"] == "off_topic" and r["by"] == "haiku_rater"
    assert len(calls) == 1 and "haiku" in calls[0]                               # only the tiny rater call
    # unsure -> Haiku (basic), never Sonnet
    monkeypatch.setattr(C, "client", lambda: type("F", (), {"converse": lambda self, **kw: {"output": {"message": {"content": [
        {"text": '{"level": "off_topic", "confidence": 0.5}'}]}}, "usage": {}}})())
    assert C.route("hmm something odd")["level"] == "basic"
    assert C.model_for("off_topic") == C.cfg()["models"]["basic"]
