"""
Approval inbox for actions that cost money or change masters (Figma flow step 6 and 7).

    kinds: deep_analysis   (Opus 5.5 5-Why + 1-How with tools, on demand)
           threshold_change (Threshold Master change request; nothing is written by this app)

Approval is at USER ROLE level (kb/chat_routing.yaml -> roles): an approved role is approved at once (approve_by_role);
other roles wait for someone with approve rights. Local / trial: one JSON file per request in runs_cache/rca/approvals/.
Phase U5: create -> platform APPROVAL_SQS_QUEUE (same flow as Master File Approval); decision comes back from
the platform inbox; approver role from platform RBAC. The record shape stays the same.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path
from typing import Optional

from .config import Settings

KINDS = ("deep_analysis", "threshold_change")
_LOCK = threading.Lock()


class ApprovalError(Exception):
    pass


class Approvals:
    def __init__(self, settings: Optional[Settings] = None):
        self.dir = (settings or Settings()).cache_dir / "approvals"
        self.dir.mkdir(parents=True, exist_ok=True)

    def _p(self, rid: str) -> Path:
        return self.dir / f"{''.join(c for c in rid if c.isalnum())[:32]}.json"

    def _save(self, r: dict):
        p = self._p(r["id"])
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(r, indent=1, default=str), encoding="utf-8")
        tmp.replace(p)

    def get(self, rid: str) -> dict:
        p = self._p(rid)
        if not p.exists():
            raise KeyError(rid)
        return json.loads(p.read_text(encoding="utf-8"))

    def create(self, kind: str, user: str, payload: dict, title: str) -> dict:
        if kind not in KINDS:
            raise ApprovalError(f"unknown kind {kind}")
        with _LOCK:
            dup = [r for r in self.list() if r["kind"] == kind and r["requested_by"] == user and r["status"] == "pending"
                   and r["payload"].get("inferenceid") == payload.get("inferenceid")
                   and r["payload"].get("parameter") == payload.get("parameter")]
            if dup:
                return dup[0]                      # one open request per item and user
            r = {"id": uuid.uuid4().hex[:12], "kind": kind, "title": title[:200], "requested_by": user,
                 "created": time.time(), "status": "pending", "payload": payload, "decided_by": None,
                 "decided_at": None, "note": None, "result": None}
            self._save(r)
            return r

    def list(self, user: Optional[str] = None, status: Optional[str] = None) -> list[dict]:
        out = []
        for p in self.dir.glob("*.json"):
            try:
                r = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if (user and r["requested_by"] != user) or (status and r["status"] != status):
                continue
            out.append(r)
        return sorted(out, key=lambda r: -r["created"])

    def decide(self, rid: str, approver: str, approve: bool, note: str = "") -> dict:
        with _LOCK:
            r = self.get(rid)
            if r["status"] != "pending":
                raise ApprovalError(f"request is already {r['status']}")
            if r["requested_by"] == approver:
                raise ApprovalError("you cannot approve your own request")
            r.update(status="approved" if approve else "rejected", decided_by=approver, decided_at=time.time(), note=note[:500])
            self._save(r)
            return r

    def approve_by_role(self, rid: str, role: str) -> dict:
        """Approval at user role level: the requester's role already carries the approval."""
        with _LOCK:
            r = self.get(rid)
            if r["status"] != "pending":
                return r
            r.update(status="approved", decided_by=f"role:{role}", decided_at=time.time(), note="approved by user role")
            self._save(r)
            return r

    def update(self, rid: str, **kw) -> dict:
        with _LOCK:
            r = self.get(rid)
            r.update(kw)
            self._save(r)
            return r
