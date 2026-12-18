"""Smoke test of the EXPORTED Lambda folder, run from a clean process: only that folder is on sys.path and the working
directory is elsewhere, like on AWS Lambda. Calls the screen's first-load endpoints through lambda_handler with an
API Gateway (payload 1.0) event. No Bedrock call is made.
  uv run --no-project --with-requirements deploy/msil_lambda/requirements.txt python tools/smoke_msil_lambda.py <lambda folder>
"""
import base64
import json
import os
import sys
import tempfile

folder = os.path.abspath(sys.argv[1])
sys.path[:] = [folder] + [p for p in sys.path if "augmaint-diagnostics-visionui" not in p and p not in ("", ".")]
os.chdir(tempfile.mkdtemp())
os.environ.update(RCA_DB_BACKEND="none", RCA_CACHE_DIR=os.path.join(os.getcwd(), "rca"), RCA_LEGACY_OUT=os.path.join(os.getcwd(), "out"))
import lambda_function as LF  # noqa: E402


def call(method, path, body=None):
    full = "/v2/msil/augmaint/diagnostics/api/v2" + path
    ev = {"version": "1.0", "resource": "/{vendor_name}/augmaint/diagnostics/{proxy+}", "path": full.split("?")[0],
          "httpMethod": method, "headers": {"host": "x.execute-api.ap-south-1.amazonaws.com", "content-type": "application/json"},
          "multiValueHeaders": {}, "multiValueQueryStringParameters": None, "stageVariables": None,
          "queryStringParameters": dict(p.split("=") for p in full.split("?")[1].split("&")) if "?" in full else None,
          "requestContext": {"stage": "v2", "path": full, "httpMethod": method, "requestId": "r", "identity": {"sourceIp": "10.0.0.1"},
                             "authorizer": {"jwt": {"claims": {"cognito:username": "smoke"}, "scopes": None}}},
          "pathParameters": {"vendor_name": "msil", "proxy": "x"}, "body": json.dumps(body) if body is not None else None,
          "isBase64Encoded": False}

    class C:
        function_name, memory_limit_in_mb, invoked_function_arn, aws_request_id = "f", 3008, "arn:aws:lambda:ap-south-1:1:function:f", "r"
    r = LF.lambda_handler(ev, C())
    txt = base64.b64decode(r["body"]).decode() if r.get("isBase64Encoded") else r["body"]
    return r["statusCode"], txt[:160]


checks = [("GET", "/me", None), ("GET", "/filters?shop_id=7", None), ("GET", "/chat/config", None), ("GET", "/chat/sessions", None),
          ("GET", "/usage", None), ("GET", "/approvals", None),
          ("POST", "/selfanalysis/machines", {"shop_id": 7, "from_ts": "2026-12-18T00:30:00", "to_ts": "2026-12-18T11:00:00", "top_n": 6}),
          ("GET", "/parameters/X1", None), ("GET", "/lifecycle/X1", None), ("GET", "/thresholds/X1", None)]
bad = 0
for m, p, b in checks:
    code, txt = call(m, p, b)
    bad += code >= 500
    print(f"{'FAIL' if code >= 500 else 'ok  '} {code} {m} {p}  {txt}")
print("RESULT", "FAIL" if bad else "PASS", f"({bad} server errors)")
sys.exit(1 if bad else 0)
