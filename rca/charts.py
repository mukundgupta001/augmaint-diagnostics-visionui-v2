"""Fetch the anomaly chart at the exact S3 location stored in ml.mlinference.anomalygraph (read only)."""

from __future__ import annotations

import hashlib
import logging
import re
from pathlib import Path

from .config import Settings

logger = logging.getLogger("rca.charts")

_S3 = re.compile(r"^s3://([^/]+)/(.+)$")
MAX_BYTES = 3_500_000  # Bedrock image limit is ~3.75 MB


class ChartFetcher:
    def __init__(self, settings: Settings | None = None):
        self.s = settings or Settings()
        self._client = None
        self.dir = self.s.cache_dir / "charts"

    def _s3(self):
        if self._client is None:
            import boto3
            sess = boto3.Session(profile_name=self.s.s3_profile, region_name=self.s.region) if self.s.s3_profile \
                else boto3.Session(region_name=self.s.region)
            self._client = sess.client("s3")
        return self._client

    def fetch(self, uri: str | None) -> dict:
        """Returns {found, uri, bytes, sha256, reason}. Never guesses another key."""
        if not uri:
            return {"found": False, "uri": uri, "reason": "alarm row has no chart link (anomalygraph empty)"}
        m = _S3.match(uri.strip())
        if not m:
            return {"found": False, "uri": uri, "reason": "chart link is not an s3:// URI"}
        bucket, key = m.group(1), m.group(2)
        cache = self.dir / (hashlib.sha256(uri.encode()).hexdigest()[:32] + ".png")
        if cache.exists() and cache.stat().st_size > 0:
            data = cache.read_bytes()
        else:
            try:
                data = self._s3().get_object(Bucket=bucket, Key=key)["Body"].read()
            except Exception as e:  # NoSuchKey, AccessDenied, expired SSO ...
                code = type(e).__name__
                resp = getattr(e, "response", None)
                if isinstance(resp, dict):
                    code = resp.get("Error", {}).get("Code", code)
                return {"found": False, "uri": uri, "reason": f"chart could not be read from S3 ({code})"}
            self.dir.mkdir(parents=True, exist_ok=True)
            cache.write_bytes(data)
        data = _shrink(data)
        return {"found": True, "uri": uri, "bytes": data, "sha256": hashlib.sha256(data).hexdigest(),
                "name": key.rsplit("/", 1)[-1]}


def _shrink(data: bytes) -> bytes:
    if len(data) <= MAX_BYTES:
        return data
    from io import BytesIO
    from PIL import Image

    im = Image.open(BytesIO(data))
    im.thumbnail((1600, 1600))
    buf = BytesIO()
    im.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
