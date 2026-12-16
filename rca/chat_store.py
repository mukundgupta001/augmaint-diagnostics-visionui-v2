"""
Chat sessions and cost governance (local file store; DynamoDB with TTL in P2, same interface).

Limits come from kb/chat_routing.yaml:
  max_active_sessions_per_user (3), session_ttl_hours (24 -> deleted after 1 day),
  max_messages_per_session, max_messages_per_user_per_day, max_report_jobs_per_user_per_day.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .config import Settings


class LimitError(Exception):
    """Raised when a governance limit is hit (shown to the user as a plain message)."""


def _now() -> float:
    return time.time()


def _day() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class ChatStore:
    def __init__(self, limits: dict, settings: Settings | None = None):
        s = settings or Settings()
        self.dir = s.cache_dir / "chat"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.L = limits
        self._lock = threading.Lock()

    # ── files ────────────────────────────────────────────────────────────────
    def _p(self, sid: str) -> Path:
        return self.dir / f"{''.join(c for c in sid if c.isalnum() or c in '-_')}.json"

    def _usage_p(self) -> Path:
        return self.dir / "_usage.json"

    def _load(self, p: Path) -> Optional[dict]:
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return None

    def _save(self, p: Path, d: dict):
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, default=str), encoding="utf-8")
        tmp.replace(p)

    # ── retention ────────────────────────────────────────────────────────────
    def purge_expired(self):
        ttl = float(self.L.get("session_ttl_hours", 24)) * 3600
        for p in self.dir.glob("*.json"):
            if p.name.startswith("_"):
                continue
            d = self._load(p)
            if not d or _now() - float(d.get("created", 0)) > ttl:
                p.unlink(missing_ok=True)

    # ── sessions ─────────────────────────────────────────────────────────────
    def list_sessions(self, user: str) -> list[dict]:
        self.purge_expired()
        out = []
        for p in self.dir.glob("*.json"):
            if p.name.startswith("_"):
                continue
            d = self._load(p)
            if d and d.get("user") == user:
                out.append({k: d.get(k) for k in ("id", "title", "created", "updated", "context")} |
                           {"messages": len(d.get("messages", []))})
        return sorted(out, key=lambda x: x["updated"] or 0, reverse=True)

    def create(self, user: str, context: Optional[dict] = None, title: str = "New chat") -> dict:
        with self._lock:
            active = self.list_sessions(user)
            mx = int(self.L.get("max_active_sessions_per_user", 3))
            if len(active) >= mx:
                raise LimitError(f"You already have {len(active)} open chats (limit {mx} during the trial). "
                                 "Close one to start a new chat.")
            sid = uuid.uuid4().hex[:12]
            d = {"id": sid, "user": user, "title": title, "created": _now(), "updated": _now(),
                 "context": context or {}, "messages": []}
            self._save(self._p(sid), d)
            return d

    def get(self, user: str, sid: str) -> dict:
        d = self._load(self._p(sid))
        if not d or d.get("user") != user:
            raise KeyError("chat not found (it may have expired after 1 day)")
        return d

    def delete(self, user: str, sid: str):
        self.get(user, sid)
        self._p(sid).unlink(missing_ok=True)

    def update_context(self, user: str, sid: str, context: dict):
        with self._lock:
            d = self.get(user, sid)
            d["context"] = {**(d.get("context") or {}), **{k: v for k, v in context.items() if v not in (None, "")}}
            self._save(self._p(sid), d)
            return d["context"]

    def append(self, user: str, sid: str, msg: dict, title_from: Optional[str] = None):
        with self._lock:
            d = self.get(user, sid)
            d["messages"].append(msg)
            d["updated"] = _now()
            if title_from and d.get("title") == "New chat":
                d["title"] = title_from[:48]
            self._save(self._p(sid), d)

    # ── per-user daily usage ─────────────────────────────────────────────────
    def check_and_count(self, user: str, sid: str, kind: str = "message"):
        """Raise LimitError when a limit would be exceeded, else count the use."""
        with self._lock:
            d = self.get(user, sid)
            if kind == "message":
                n_user_msgs = sum(1 for m in d["messages"] if m.get("role") == "user")
                if n_user_msgs >= int(self.L.get("max_messages_per_session", 30)):
                    raise LimitError("This chat reached its message limit. Start a new chat.")
            u = self._load(self._usage_p()) or {}
            day = u.setdefault(_day(), {})
            rec = day.setdefault(user, {"message": 0, "report_job": 0})
            cap = int(self.L.get("max_messages_per_user_per_day", 100)) if kind == "message" \
                else int(self.L.get("max_report_jobs_per_user_per_day", 10))
            if rec.get(kind, 0) >= cap:
                raise LimitError(f"Daily limit reached ({cap} {kind.replace('_', ' ')}s per day during the trial).")
            rec[kind] = rec.get(kind, 0) + 1
            for k in list(u):          # keep 7 days of counters
                if k < datetime.fromtimestamp(_now() - 7 * 86400, timezone.utc).strftime("%Y-%m-%d"):
                    u.pop(k, None)
            self._save(self._usage_p(), u)

    def reserve_report_machines(self, user: str, machine_ids: list) -> dict:
        """Report limit: at most N distinct machines per user per day (a machine counts once a day)."""
        cap = int(self.L.get("max_report_machines_per_user_per_day", 30))
        with self._lock:
            u = self._load(self._usage_p()) or {}
            rec = u.setdefault(_day(), {}).setdefault(user, {"message": 0, "report_job": 0})
            done = set(rec.get("report_machines") or [])
            new = {str(m) for m in machine_ids if m} - done
            if len(done) + len(new) > cap:
                left = max(0, cap - len(done))
                raise LimitError(f"Report limit: {cap} machines per day during the trial. You have {left} left today "
                                 f"and this report needs {len(new)} new machine(s). Pick fewer machines (Top N or Line).")
            rec["report_machines"] = sorted(done | new)
            self._save(self._usage_p(), u)
            return {"machines_today": len(rec["report_machines"]), "cap": cap}

    def reset_today(self, user: Optional[str] = None) -> int:
        """Testing / admin: clear today's counters (one user or everyone). Chats are not touched."""
        with self._lock:
            u = self._load(self._usage_p()) or {}
            day = u.get(_day()) or {}
            n = len(day) if user is None else int(user in day)
            if user is None:
                u[_day()] = {}
            else:
                day.pop(user, None)
            self._save(self._usage_p(), u)
            return n

    def usage(self, user: str) -> dict:
        u = self._load(self._usage_p()) or {}
        r = dict((u.get(_day()) or {}).get(user, {"message": 0, "report_job": 0}))
        r["report_machines"] = len(r.get("report_machines") or [])
        return r
