"""The Lambda entry point for the MSIL backend: path prefix, identity from the token, no data mode, sync jobs."""
import base64
import importlib
import json
import os
import sys
from pathlib import Path

import pytest

pytest.importorskip("mangum")
ROOT = Path(__file__).resolve().parents[1]


def _event(path, method="GET", headers=None, claims=None, body=None):
    return {
        "version": "1.0", "resource": "/{vendor_name}/augmaint/diagnostics/{proxy+}", "path": path, "httpMethod": method,
        "headers": {"host": "x.execute-api.ap-south-1.amazonaws.com", **(headers or {})},
        "multiValueHeaders": {}, "queryStringParameters": None, "multiValueQueryStringParameters": None,
        "requestContext": {"stage": "v2", "path": path, "httpMethod": method, "requestId": "r1",
                           "identity": {"sourceIp": "10.0.0.1"},
                           "authorizer": {"jwt": {"claims": claims or {}, "scopes": None}}},
        "pathParameters": {"vendor_name": "msil", "proxy": "x"}, "stageVariables": None,
        "body": json.dumps(body) if body is not None else None, "isBase64Encoded": False,
    }


class _Ctx:
    function_name, memory_limit_in_mb, invoked_function_arn, aws_request_id = "f", 3008, "arn:aws:lambda:ap-south-1:1:function:f", "r1"


@pytest.fixture()
def lf(monkeypatch, tmp_path):
    monkeypatch.setenv("RCA_CACHE_DIR", str(tmp_path / "rca"))
    monkeypatch.setenv("RCA_DB_BACKEND", "none")
    monkeypatch.delenv("RCA_LOCAL_ROLE", raising=False)
    monkeypatch.syspath_prepend(str(ROOT / "deploy" / "msil_lambda"))
    sys.modules.pop("lambda_function", None)
    saved = dict(os.environ)                      # the entry point sets Lambda defaults (cache dir, KB dir, sync jobs)
    yield importlib.import_module("lambda_function")
    os.environ.clear()
    os.environ.update(saved)


def _call(lf, ev):
    r = lf.lambda_handler(ev, _Ctx())
    body = base64.b64decode(r["body"]) if r.get("isBase64Encoded") else r["body"]
    return r["statusCode"], json.loads(body)


def test_prefix_is_stripped_and_user_comes_from_token(lf):
    code, me = _call(lf, _event("/v2/msil/augmaint/diagnostics/api/v2/me",
                                headers={"X-User-Id": "spoofed", "X-User-Role": "diagnostics_approved"},
                                claims={"cognito:username": "eng1", "sub": "abc"}))
    assert code == 200
    assert me.get("user") == "eng1"                       # not the header the browser sent
    assert me.get("role") == "diagnostics_viewer"         # browser cannot raise its own role


def test_path_without_stage_also_works(lf):
    code, _ = _call(lf, _event("/msil/augmaint/diagnostics/api/v2/me", claims={"sub": "abc"}))
    assert code == 200


def test_sync_jobs_and_no_db_mode(lf, monkeypatch):
    import rca.service as SV
    ran = []
    SV.submit(lambda: ran.append(1))
    assert ran == [1]                                     # RCA_SYNC_JOBS=1 set by the entry point
    from rca.db import ReadOnlyDB
    assert ReadOnlyDB().query("shop_alarms_window", shop_id=7, days=1) == []
