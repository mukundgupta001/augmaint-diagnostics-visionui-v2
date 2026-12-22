"""Review fixes (Amazon Q on PR #990): non-finite floats are refused, keyword check ignores values, job list stays bounded."""
import math
import time

import pytest

from rca import db as DB
from rca import service as SV


def test_non_finite_float_is_refused():
    for v in (math.inf, -math.inf, math.nan):
        with pytest.raises(DB.DBError):
            DB._literal(v)
    assert DB._literal(1.5) == "1.5"


def test_keyword_inside_a_value_does_not_block_a_read():
    assert "DELETE" in DB.render("select * from t where name = :n", {"n": "DELETE FROM x"})
    with pytest.raises(DB.DBError):
        DB.render("delete from t where id = :i", {"i": 1})


def test_job_records_are_pruned(monkeypatch):
    SV.JOBS.clear()
    monkeypatch.setattr(SV, "JOBS_MAX", 5)
    old = time.time() - SV.JOBS_KEEP_S - 10
    for i in range(3):
        SV.JOBS[f"old{i}"] = {"id": f"old{i}", "created": old, "status": "done"}
    SV.JOBS["running"] = {"id": "running", "created": old, "status": "running"}
    for i in range(6):
        SV._new_job("rca", "u", {})
    assert not any(k.startswith("old") for k in SV.JOBS)
    assert len(SV.JOBS) <= 5
    SV.JOBS.clear()
