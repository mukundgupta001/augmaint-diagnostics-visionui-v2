"""
Card store and evidence hash (cache). Local JSON files in P0/P1; DynamoDB in P2 (same interface).

A card is written twice:
  runs_cache/rca/cards/<case_id>.json      the full card (evidence, gates, rules, AI answer, validation)
  rca_output/rca_<machine>_<ts>.json        legacy shape, so report_generator.py keeps working
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .config import PROMPT_VERSION, RULES_VERSION, ROOT, Settings


def evidence_hash(alarm: dict, chart: dict, evidence: list[dict], model_id: str, mode: str) -> str:
    h = hashlib.sha256()
    for part in (
        json.dumps({k: alarm.get(k) for k in sorted(alarm)}, sort_keys=True, default=str),
        chart.get("sha256") or "no-chart",
        json.dumps([(e["id"], e["text"]) for e in evidence], sort_keys=True),
        model_id, mode, PROMPT_VERSION, RULES_VERSION,
    ):
        h.update(str(part).encode("utf-8"))
    return h.hexdigest()


class CardStore:
    def __init__(self, settings: Settings | None = None):
        self.s = settings or Settings()
        self.dir = self.s.cache_dir / "cards"

    def path(self, case_id: str) -> Path:
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in case_id)
        return self.dir / f"{safe}.json"

    def get(self, case_id: str) -> Optional[dict]:
        p = self.path(case_id)
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8"))
        from . import shared_state as state
        c = state.get_json(f"cards/{p.name}")          # made by another Lambda container
        if c:
            self.dir.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(c, ensure_ascii=False, default=str), encoding="utf-8")
        return c

    def put(self, card: dict) -> Path:
        self.dir.mkdir(parents=True, exist_ok=True)
        p = self.path(card["case_id"])
        p.write_text(json.dumps(card, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        from . import shared_state as state
        state.put_json(f"cards/{p.name}", card)
        return p

    def export_legacy(self, card: dict, out_dir: Optional[Path] = None) -> Path:
        """Write the card in the rca_*.json shape report_generator.load_records reads."""
        out_dir = out_dir or self.s.legacy_out_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        a = card.get("alarm") or {}
        machine = (a.get("equipment_name") or a.get("equipment_id") or "unknown").replace("/", "_").replace(" ", "_")
        ts = datetime.now(timezone.utc).replace(tzinfo=None).strftime("%Y%m%d_%H%M%S")
        p = out_dir / f"rca_{machine}_{ts}.json"
        start = str(a.get("anomalystarttimestamp") or "")
        p.write_text(json.dumps({
            "machine_id": machine, "alarm_type": a.get("alarmname"), "alarm_ts": start,
            "date": start[:10] or None, "plant": a.get("plant_name") or "", "alarm_count": 1,
            "case_id": card["case_id"], "badge": card.get("badge"), "rca": card.get("rca", {}),
        }, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        return p
