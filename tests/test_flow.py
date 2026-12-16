"""Offline tests: Figma date + shift range, approval inbox rules (no AWS)."""
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from rca import service as SV  # noqa: E402
from rca.approvals import ApprovalError, Approvals  # noqa: E402
from rca.config import Settings  # noqa: E402


def test_shift_range_ist_to_utc():
    # MSIL shifts: A 06:00-15:30, B 15:30-24:00, C 00:00-06:00 (next calendar day). IST = UTC+5:30
    assert SV.shift_range("2026-06-18", "A", "2026-06-18", "A") == ("2026-06-18 00:30:00", "2026-06-18 10:00:00")
    assert SV.shift_range("2026-06-18", "A", "2026-06-18", "B") == ("2026-06-18 00:30:00", "2026-06-18 18:30:00")
    # Shift C of 18/06 is the night 19/06 00:00-06:00 IST
    assert SV.shift_range("2026-06-18", "C", "2026-06-18", "C") == ("2026-06-18 18:30:00", "2026-06-19 00:30:00")
    # a whole production day = A start to C end = 24 h
    assert SV.shift_range("2026-06-18", "A", "2026-06-18", "C") == ("2026-06-18 00:30:00", "2026-06-19 00:30:00")
    with pytest.raises(ValueError):
        SV.shift_range("2026-06-18", "B", "2026-06-18", "A")       # To before From
    with pytest.raises(ValueError):
        SV.shift_range("2026-06-18", "X", "2026-06-18", "A")
    with pytest.raises(ValueError):
        SV.shift_range("2026-01-01", "A", "2026-06-18", "A")       # over 92 days


def test_custom_range_limit_30_days_and_15_day_preset():
    assert SV.shift_range("2026-06-01", "A", "2026-06-30", "C")                 # exactly 30 days is allowed
    with pytest.raises(ValueError, match="30 days"):
        SV.shift_range("2026-06-01", "A", "2026-07-01", "A")                    # 30 days + 9.5 h is not
    f, t = SV.resolve_range("last_15_days")
    from datetime import datetime as D
    assert (D.strptime(t, "%Y-%m-%d %H:%M:%S") - D.strptime(f, "%Y-%m-%d %H:%M:%S")).days == 15


def test_role_approval(tmp_path):
    s = Settings(); s.cache_dir = tmp_path
    A = Approvals(s)
    r = A.create("deep_analysis", "tech1", {"inferenceid": 5}, "Deep analysis 5")
    d = A.approve_by_role(r["id"], "diagnostics_approved")
    assert d["status"] == "approved" and d["decided_by"] == "role:diagnostics_approved"
    assert A.approve_by_role(r["id"], "x")["decided_by"] == "role:diagnostics_approved"   # no second decision


def test_roles_config():
    from rca.api import current_role, _perm
    assert current_role(None) == "diagnostics_approved"                 # local default = approved user role
    assert current_role("approver") == "diagnostics_approved"           # old alias
    assert current_role("diagnostics_viewer") == "diagnostics_viewer"
    assert current_role("made-up") == "diagnostics_approved"            # unknown header -> local default
    assert _perm("diagnostics_approved", "deep_analysis") == "run"
    assert _perm("diagnostics_viewer", "deep_analysis") == "request" and not _perm("diagnostics_viewer", "approve")


def test_report_machine_limit(tmp_path):
    from rca.chat_store import ChatStore, LimitError
    s = Settings(); s.cache_dir = tmp_path
    st = ChatStore({"max_report_machines_per_user_per_day": 30}, s)
    assert st.reserve_report_machines("u1", [f"M{i}" for i in range(25)])["machines_today"] == 25
    assert st.reserve_report_machines("u1", ["M1", "M2", "M3"])["machines_today"] == 25    # same machines: free
    st.reserve_report_machines("u1", [f"N{i}" for i in range(5)])                           # 30 exactly
    with pytest.raises(LimitError):
        st.reserve_report_machines("u1", ["Z1"])
    st.reserve_report_machines("u2", ["Z1"])                                                # per user
    assert st.reset_today("u1") == 1
    assert st.reserve_report_machines("u1", ["Z1"])["machines_today"] == 1

def test_approvals(tmp_path):
    s = Settings(); s.cache_dir = tmp_path
    A = Approvals(s)
    r = A.create("deep_analysis", "tech1", {"inferenceid": 1}, "Deep analysis 1")
    assert r["status"] == "pending"
    assert A.create("deep_analysis", "tech1", {"inferenceid": 1}, "again")["id"] == r["id"]   # no duplicates
    with pytest.raises(ApprovalError):
        A.decide(r["id"], "tech1", True)                     # no self-approval
    d = A.decide(r["id"], "lead1", True, "ok")
    assert d["status"] == "approved" and d["decided_by"] == "lead1"
    with pytest.raises(ApprovalError):
        A.decide(r["id"], "lead2", False)                    # decided once
    assert [x["id"] for x in A.list("tech1")] == [r["id"]] and A.list("someone") == []
    with pytest.raises(ApprovalError):
        A.create("delete_everything", "tech1", {}, "x")
