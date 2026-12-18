"""Shared state on S3 (rca.shared_state) for AWS Lambda, where every request can land in a different container with its own /tmp.

RCA_STATE_URI = s3://bucket/prefix/   (unset = local files only, as on a developer machine)
Holds RCA cards and job records, so a diagnosis that ran in one container is visible to the next request.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Optional

logger = logging.getLogger("rca.state")
_C = {"s3": None}


def enabled() -> bool:
    return os.getenv("RCA_STATE_URI", "").startswith("s3://")


def _loc(rel: str) -> tuple[str, str]:
    b, p = os.environ["RCA_STATE_URI"][5:].split("/", 1)
    return b, (p.rstrip("/") + "/" + rel.lstrip("/")) if p else rel


def _s3():
    if _C["s3"] is None:
        import boto3
        _C["s3"] = boto3.client("s3")
    return _C["s3"]


def put_json(rel: str, obj) -> None:
    if not enabled():
        return
    b, k = _loc(rel)
    try:
        _s3().put_object(Bucket=b, Key=k, Body=json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"),
                         ContentType="application/json")
    except Exception as e:                       # state must never break the request
        logger.warning("state put %s: %s", rel, e)


def get_json(rel: str) -> Optional[dict]:
    if not enabled():
        return None
    b, k = _loc(rel)
    try:
        return json.loads(_s3().get_object(Bucket=b, Key=k)["Body"].read())
    except Exception as e:
        code = (getattr(e, "response", None) or {}).get("Error", {}).get("Code", "")
        if code not in ("NoSuchKey", "404"):
            logger.warning("state get %s: %s", rel, e)
        return None
