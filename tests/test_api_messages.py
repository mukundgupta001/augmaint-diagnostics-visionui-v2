"""Offline: plain messages for a failed raw-data read."""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from rca import api as A  # noqa: E402


def test_network_hiccup_gets_a_plain_message_and_other_errors_keep_their_name():
    for name in ("ProxyConnectionError", "EndpointConnectionError", "ConnectTimeoutError", "ReadTimeoutError"):
        msg = A._s3_error(type(name, (Exception,), {})("x"))
        assert "press GENERATE again" in msg and "nothing is wrong with the data" in msg, name
    assert A._s3_error(KeyError("k")).startswith("Parameter data unavailable: KeyError")
