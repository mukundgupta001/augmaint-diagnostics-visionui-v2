"""On AWS Lambda a diagnosis runs in a second invocation; job and card are shared through state (S3), not memory."""
import json
import sys
import types

import pytest

from rca import service as SV
from rca import shared_state as state
from rca.store import CardStore


@pytest.fixture()
def shared(monkeypatch, tmp_path):
    bucket = {}
    monkeypatch.setenv("RCA_STATE_URI", "s3://b/state/")
    monkeypatch.setattr(state, "put_json", lambda rel, obj: bucket.__setitem__(rel, json.loads(json.dumps(obj, default=str))))
    monkeypatch.setattr(state, "get_json", lambda rel: bucket.get(rel))
    monkeypatch.setattr(SV._settings, "cache_dir", tmp_path / "a")
    return bucket


def test_rca_is_handed_to_a_worker_and_status_comes_from_state(shared, monkeypatch):
    sent = []
    fake = types.SimpleNamespace(client=lambda name: types.SimpleNamespace(invoke=lambda **kw: sent.append(kw)))
    monkeypatch.setitem(sys.modules, "boto3", fake)
    monkeypatch.setenv("RCA_ASYNC_INVOKE", "1")
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "fn")
    r = SV.submit_rca(54486, "eng1", force=True)
    assert r["status"] == "queued" and sent and sent[0]["InvocationType"] == "Event"
    payload = json.loads(sent[0]["Payload"])["rca_worker"]
    jid = r["job_id"]
    SV.JOBS.clear()                                   # the poll lands in another container
    assert SV.job_status(jid, "eng1")["status"] == "queued"

    # the worker container runs the job
    monkeypatch.setattr(SV, "_graph", lambda: None)
    card = {"case_id": "inf-54486", "rca": {}, "alarm": {}}
    monkeypatch.setitem(sys.modules, "rca.graph", types.SimpleNamespace(diagnose=lambda g, req: (CardStore(SV._settings).put(card), {"card": card})[1]))
    SV.run_rca_job(payload["job"])
    SV.JOBS.clear()
    st = SV.job_status(jid, "eng1")
    assert st["status"] == "done" and st["card"]["case_id"] == "inf-54486"


def test_card_from_another_container(shared, monkeypatch, tmp_path):
    CardStore(SV._settings).put({"case_id": "inf-1", "rca": {}})
    monkeypatch.setattr(SV._settings, "cache_dir", tmp_path / "other")   # empty /tmp of a new container
    assert SV.card_for(1)["case_id"] == "inf-1"
