"""
AWS Lambda entry point of the AI Diagnostics API inside the MSIL Augmaint backend (msil-iot-augmaint).

API Gateway (HTTP API, payload 1.0, Cognito JWT authorizer) route:  /{vendor_name}/augmaint/diagnostics/{proxy+}
The browser calls  <APP_HTTP_API>/v2/msil/augmaint/diagnostics/api/v2/...  ->  this function serves /api/v2/...

Identity: the user comes from the verified Cognito token (the authorizer already checked it). X-User-Id and X-User-Role
headers sent by the browser are dropped; the role is RCA_DEFAULT_ROLE until the platform RBAC role is wired in.
"""
import os
import re

# Lambda can only write to /tmp. Jobs run before the response (a frozen container would never finish a thread).
os.environ.setdefault("RCA_CACHE_DIR", "/tmp/rca")
os.environ.setdefault("RCA_LEGACY_OUT", "/tmp/rca_output")
os.environ.setdefault("RCA_SYNC_JOBS", "1")
os.environ.setdefault("MPLCONFIGDIR", "/tmp/mpl")
os.environ.setdefault("KB_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "kb"))

from fastapi import FastAPI  # noqa: E402
from mangum import Mangum  # noqa: E402

from rca.api import router  # noqa: E402

app = FastAPI(title="AugMaint AI Diagnostics", docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(router)

_PREFIX = re.compile(r"^.*?/augmaint/diagnostics(?=/|$)")
_DROP = {b"x-user-id", b"x-user-role"}


def _claims(event: dict) -> dict:
    a = ((event or {}).get("requestContext") or {}).get("authorizer") or {}
    return (a.get("jwt") or {}).get("claims") or a.get("claims") or {}


def user_from_claims(claims: dict) -> str:
    return str(claims.get("cognito:username") or claims.get("email") or claims.get("sub") or "anonymous")[:120]


class _Shell:
    """Strip the API Gateway path prefix and set the user and role headers from the token, not from the browser."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            path = _PREFIX.sub("", scope.get("path") or "") or "/"
            user = user_from_claims(_claims(scope.get("aws.event") or {}))
            role = os.getenv("RCA_DEFAULT_ROLE", "diagnostics_viewer")
            headers = [(k, v) for k, v in scope.get("headers") or [] if k.lower() not in _DROP]
            headers += [(b"x-user-id", user.encode()), (b"x-user-role", role.encode())]
            scope = dict(scope, path=path, raw_path=path.encode(), root_path="", headers=headers)
        await self.inner(scope, receive, send)


_handler = Mangum(_Shell(app), lifespan="off")


def lambda_handler(event, context):
    return _handler(event, context)
