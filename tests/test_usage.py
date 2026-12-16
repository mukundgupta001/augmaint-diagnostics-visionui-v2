"""Offline tests: token / cost ledger, prices and budget caps (no AWS)."""
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from rca import usage as US  # noqa: E402
from rca import chat as C  # noqa: E402
from rca.chat_store import LimitError  # noqa: E402
from rca.config import Settings  # noqa: E402


def _s(tmp_path):
    s = Settings(); s.cache_dir = tmp_path
    return s


def test_prices_match_aws_price_list():
    # values from AWS Price List API, ap-south-1, global standard, 2026-12-15 (USD per 1M tokens)
    assert US.cost_usd("global.anthropic.claude-opus-5-5", 1_000_000, 1_000_000) == 24.0
    assert US.cost_usd("global.anthropic.claude-sonnet-5-5", 1_000_000, 1_000_000) == 12.0
    assert US.cost_usd("global.anthropic.claude-haiku-5-5", 1_000_000, 1_000_000) == 0.6
    assert US.cost_usd("global.amazon.ergo-1.0", 1_000_000, 1_000_000) == 4.0
    assert US.cost_usd("global.anthropic.claude-sonnet-5-5", cache_read=1_000_000) == 0.1
    assert US.cost_usd("unknown.model", 1_000_000) == 4.0          # unknown -> priced as the dearest


def test_every_configured_model_has_a_price():
    M = C.cfg()["models"]
    for k in ("report", "chat", "basic", "rater"):
        assert M[k] in US.prices()["models"], M[k]


def test_record_and_summary(tmp_path):
    s = _s(tmp_path)
    US.record("chat", "global.anthropic.claude-sonnet-5-5",
              {"inputTokens": 3000, "outputTokens": 500, "cacheReadInputTokens": 2000}, user="u1", settings=s)
    US.record("rater", "global.anthropic.claude-haiku-5-5", {"inputTokens": 100, "outputTokens": 10}, user="u2", settings=s)
    a = US.summary(1, None, s)
    assert a["total"]["calls"] == 2 and a["total"]["input"] == 3100 and a["total"]["cache_read"] == 2000
    # Sonnet: 3000 in x $2 + 500 out x $10 + 2000 cached x $0.10 ; Haiku: 100 x $0.10 + 10 x $0.50 (per 1M)
    assert a["total"]["usd"] == pytest.approx(0.006 + 0.005 + 0.0002 + 0.00001 + 0.000005, abs=1e-6)
    assert set(a["by_feature"]) == {"chat", "rater"} and "Claude Sonnet 5.5" in a["by_model"]
    assert US.summary(1, "u2", s)["total"]["calls"] == 1
    assert a["cache_hit_rate"] == pytest.approx(2000 / 5100, abs=1e-3)


def test_budget_caps(tmp_path):
    s = _s(tmp_path)
    US.record("rca", "global.anthropic.claude-opus-5-5", {"inputTokens": 100_000, "outputTokens": 50_000}, user="u1", settings=s)  # $1.40
    US.check_budget("u1", {"max_usd_per_user_per_day": 2.0}, settings=s)            # under the cap
    with pytest.raises(LimitError):
        US.check_budget("u1", {"max_usd_per_user_per_day": 1.0}, settings=s)
    US.check_budget("u2", {"max_usd_per_user_per_day": 1.0}, settings=s)            # other users are not affected
    with pytest.raises(LimitError):
        US.check_budget("u2", {"max_usd_per_day_total": 1.0}, settings=s)           # ... except by the shared cap
    with pytest.raises(LimitError):
        US.check_budget("u1", {"max_tokens_per_user_per_day": 100_000}, settings=s)


def test_budget_reset_keeps_ledger(tmp_path):
    import time
    s = _s(tmp_path)
    US.record("rca", "global.anthropic.claude-opus-5-5", {"inputTokens": 100_000, "outputTokens": 50_000}, user="u1", settings=s)
    assert US.spent_today("u1", s)["usd"] == pytest.approx(1.4)
    time.sleep(0.01)
    US.reset_budget(None, s)
    assert US.spent_today("u1", s)["usd"] == 0
    assert US.summary(1, "u1", s)["total"]["usd"] == pytest.approx(1.4)          # history kept
    US.record("chat", "global.anthropic.claude-haiku-5-5", {"inputTokens": 1_000_000}, user="u1", settings=s)
    assert US.spent_today("u1", s)["usd"] == pytest.approx(0.1)


def test_cache_point_moves_to_the_last_message():
    msgs = [{"role": "user", "content": [{"text": "a"}, {"cachePoint": {"type": "default"}}]},
            {"role": "assistant", "content": [{"text": "b"}]}, {"role": "user", "content": [{"text": "c"}]}]
    out = C._cache_last(msgs)
    assert sum("cachePoint" in b for m in out for b in m["content"]) == 1
    assert "cachePoint" in out[-1]["content"][-1]
    assert msgs[2]["content"] == [{"text": "c"}]                                  # input not changed
