"""
Token and cost ledger for every Bedrock call made by this app (chat, rater, RCA / report).

One JSON line per call in runs_cache/rca/usage/<YYYY-MM-DD>.jsonl (UTC day). Cost uses kb/model_pricing.yaml.
Budgets (kb/chat_routing.yaml -> budgets) are checked BEFORE a call; LimitError -> HTTP 429 in the API.
Local / trial store. In AWS this becomes a DynamoDB table (same record shape) or CloudWatch EMF metrics.
"""

from __future__ import annotations

import json
import threading
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Optional

import yaml

from .config import ROOT, Settings

_LOCK = threading.Lock()
_CTX = threading.local()   # who / what a call is for, set by jobs (RCA, report) in their worker thread


def bind(user: Optional[str] = None, ref: Optional[str] = None, feature: Optional[str] = None):
    _CTX.user, _CTX.ref, _CTX.feature = user, ref, feature


def bound() -> dict:
    return {"user": getattr(_CTX, "user", None), "ref": getattr(_CTX, "ref", None), "feature": getattr(_CTX, "feature", None)}


@lru_cache(maxsize=1)
def prices() -> dict:
    return yaml.safe_load((ROOT / "kb" / "model_pricing.yaml").read_text(encoding="utf-8")) or {}


def price_for(model: str) -> dict:
    P = prices()
    return (P.get("models") or {}).get(model) or P.get("fallback") or {}


def cost_usd(model: str, inp: int = 0, out: int = 0, cache_read: int = 0, cache_write: int = 0) -> float:
    p, per = price_for(model), float(prices().get("per", 1_000_000))
    return round((inp * p.get("input", 0) + out * p.get("output", 0) + cache_read * p.get("cache_read", 0)
                  + cache_write * p.get("cache_write", 0)) / per, 6)


def tokens_from(usage: dict) -> dict:
    """Bedrock Converse usage -> our names. inputTokens excludes cached tokens."""
    u = usage or {}
    return {"input": int(u.get("inputTokens") or 0), "output": int(u.get("outputTokens") or 0),
            "cache_read": int(u.get("cacheReadInputTokens") or 0), "cache_write": int(u.get("cacheWriteInputTokens") or 0)}


def _dir(s: Optional[Settings] = None) -> Path:
    d = (s or Settings()).cache_dir / "usage"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _day(ts: Optional[float] = None) -> str:
    return datetime.fromtimestamp(ts or time.time(), timezone.utc).strftime("%Y-%m-%d")


def record(feature: str, model: str, usage: dict, user: Optional[str] = None, seconds: Optional[float] = None,
           ref: Optional[str] = None, settings: Optional[Settings] = None) -> dict:
    """feature: chat | rater | rca | other. Returns the record (with cost)."""
    t = tokens_from(usage)
    rec = {"ts": round(time.time(), 3), "feature": feature, "model": model, "user": user or "-", "ref": ref,
           **t, "seconds": seconds, "usd": cost_usd(model, t["input"], t["output"], t["cache_read"], t["cache_write"])}
    with _LOCK:
        with (_dir(settings) / f"{_day(rec['ts'])}.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
    return rec


def read(days: int = 1, settings: Optional[Settings] = None) -> list[dict]:
    d, out = _dir(settings), []
    today = datetime.now(timezone.utc).date()
    for i in range(max(1, days)):
        p = d / f"{(today - timedelta(days=i)).isoformat()}.jsonl"
        if p.exists():
            out += [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
    return out


def _agg(rows: list[dict], key) -> dict:
    g = defaultdict(lambda: {"calls": 0, "input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "usd": 0.0})
    for r in rows:
        a = g[key(r)]
        a["calls"] += 1
        for k in ("input", "output", "cache_read", "cache_write"):
            a[k] += r.get(k, 0)
        a["usd"] = round(a["usd"] + r.get("usd", 0), 6)
    return dict(g)


def summary(days: int = 1, user: Optional[str] = None, settings: Optional[Settings] = None) -> dict:
    rows = [r for r in read(days, settings) if not user or r.get("user") == user]
    tot = _agg(rows, lambda r: "all").get("all") or {"calls": 0, "input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "usd": 0.0}
    names = {k: v.get("name", k) for k, v in (prices().get("models") or {}).items()}
    by_model = {names.get(k, k): v for k, v in _agg(rows, lambda r: r["model"]).items()}
    prompt_in = tot["input"] + tot["cache_read"] + tot["cache_write"]
    return {"days": days, "user": user, "total": tot,
            "cache_hit_rate": round(tot["cache_read"] / prompt_in, 3) if prompt_in else 0.0,
            "by_model": by_model, "by_feature": _agg(rows, lambda r: r["feature"]),
            "by_day": _agg(rows, lambda r: _day(r["ts"])), "prices_fetched": prices().get("fetched")}


def _reset_p(settings: Optional[Settings] = None) -> Path:
    return _dir(settings) / "_budget_reset.json"


def reset_budget(user: Optional[str] = None, settings: Optional[Settings] = None) -> float:
    """Testing / admin: today's budget counts only calls after now (one user, or '*' = everyone).
    The ledger itself is kept (cost history stays complete)."""
    p = _reset_p(settings)
    with _LOCK:
        d = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        d = {k: v for k, v in d.items() if k == _day()}          # keep today only
        d.setdefault(_day(), {})[user or "*"] = time.time()
        p.write_text(json.dumps(d), encoding="utf-8")
    return d[_day()][user or "*"]


def _reset_ts(user: Optional[str], settings: Optional[Settings]) -> float:
    p = _reset_p(settings)
    if not p.exists():
        return 0.0
    d = (json.loads(p.read_text(encoding="utf-8")) or {}).get(_day()) or {}
    return max(d.get("*", 0.0), d.get(user, 0.0) if user else 0.0)


def spent_today(user: Optional[str] = None, settings: Optional[Settings] = None) -> dict:
    since = _reset_ts(user, settings)
    rows = [r for r in read(1, settings) if _day(r["ts"]) == _day() and r["ts"] > since
            and (not user or r.get("user") == user)]
    return {"usd": round(sum(r.get("usd", 0) for r in rows), 6),
            "tokens": sum(r.get("input", 0) + r.get("output", 0) + r.get("cache_read", 0) + r.get("cache_write", 0) for r in rows)}


def check_budget(user: str, budgets: dict, kind: str = "chat", settings: Optional[Settings] = None):
    """Raise LimitError before a call when today's spend is over a cap. kind: chat | report."""
    from .chat_store import LimitError
    b = budgets or {}
    me, alln = spent_today(user, settings), spent_today(None, settings)
    if b.get("max_usd_per_day_total") is not None and alln["usd"] >= float(b["max_usd_per_day_total"]):
        raise LimitError(f"Today's AI budget for the trial (USD {b['max_usd_per_day_total']}) is used up. It resets at 00:00 UTC.")
    cap = b.get("max_usd_per_user_per_day")
    if cap is not None and me["usd"] >= float(cap):
        raise LimitError(f"Your daily AI budget for the trial (USD {cap}) is used up. It resets at 00:00 UTC.")
    tcap = b.get("max_tokens_per_user_per_day")
    if tcap is not None and me["tokens"] >= int(tcap):
        raise LimitError(f"Your daily token limit for the trial ({int(tcap):,} tokens) is used up. It resets at 00:00 UTC.")
