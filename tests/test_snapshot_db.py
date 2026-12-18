"""Snapshot backend (dev test data): episodes are filtered like the SQL, other queries replay by machine / alarm."""
import json

import pytest

from rca import db as DB
from rca.config import Settings


@pytest.fixture()
def snap(tmp_path, monkeypatch):
    ep = lambda st, last, status: {"equipment_id": "E1", "equipment_name": "JCH_70B", "line_name": "JCH", "alarmname": "Spindle Alignment",
                                   "anomalystarttimestamp": st, "last_detection": last, "status": status, "inferenceid": "11", "shop_id": 7}
    data = {"episodes": [ep("2026-11-25 00:19:36", "2026-12-07 04:11:00", "OPEN"), ep("2026-11-01 10:00:00", "2026-11-02 10:00:00", "CLOSED")],
            "replay": {DB.snapshot_key("ml_inference_by_id", {"inferenceid": 11}): [{"inferenceid": "11", "equipment_id": "E1"}],
                       DB.snapshot_key("alarm_history", {"equipment_id": "E1", "alarmname": "Spindle Alignment"}): [{"kind": "summary", "n": "3"}]}}
    p = tmp_path / "db.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setenv("RCA_SNAPSHOT_URI", str(p))
    monkeypatch.setenv("RCA_DB_BACKEND", "snapshot")
    monkeypatch.delenv("RCA_SNAPSHOT_ANY_SHOP", raising=False)
    DB._SNAP.clear()
    yield DB.ReadOnlyDB(Settings())
    DB._SNAP.clear()


def q(db, **p):
    base = dict(shop_id=7, from_ts="2026-12-01 00:00:00", to_ts="2026-12-10 00:00:00", include_closed=False, line=None, equipment_id=None)
    return db.query("selfanalysis_episodes", **{**base, **p})


def test_open_alarm_in_window(snap):
    assert len(q(snap)) == 1                                  # open, still detected in the window
    assert q(snap, from_ts="2026-12-08 00:00:00") == []       # after the last detection
    assert len(q(snap, from_ts="2026-10-30 00:00:00", include_closed=True)) == 2
    assert q(snap, line="LCH") == [] and len(q(snap, line="JCH")) == 1


def test_shop_filter_and_any_shop(snap, monkeypatch):
    assert q(snap, shop_id=30) == []
    monkeypatch.setenv("RCA_SNAPSHOT_ANY_SHOP", "1")
    assert len(q(snap, shop_id=30)) == 1


def test_replay_ignores_times(snap):
    assert snap.query("ml_inference_by_id", inferenceid=11)[0]["equipment_id"] == "E1"
    h = snap.query("alarm_history", equipment_id="E1", alarmname="Spindle Alignment", anomalytag=None, before_ts="2030-01-01", days=90)
    assert h and h[0]["n"] == "3"
    assert snap.query("cross_alarms_for_machine", equipment_id="E9", at_ts="x", hours=24) == []
