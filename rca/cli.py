"""
Command line for the diagnose_alarm graph (local developer machine, read-only data).

  python -m rca.cli diagnose --inferenceid 52339                  grounded RCA for one alarm (DB + S3 + Bedrock)
  python -m rca.cli diagnose --inferenceid 52339 --mode legacy    today's prompt, for comparison (P0)
  python -m rca.cli snapshot --alarmname "Axis Health Alarm" --offline --fake-llm   no AWS at all
  python -m rca.cli golden --per-alarm 2 --days 120 --compare-legacy               evaluation set

Local AWS profiles (see .env.example):
  RCA_BEDROCK_PROFILE  Bedrock account (sandbox: de-opx1-sandbox-awsadministratoraccess)
  RCA_S3_PROFILE       anomaly charts, read only (IoT PROD: de-iot-prod-iot-pm-prod-set)
  DB: rds-tunnel (read-only session) - needs a valid SSO login
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from .config import ROOT, Settings
from .db import ReadOnlyDB
from .graph import build_graph, diagnose
from .llm import FakeLLM

SNAPSHOTS = [ROOT / "_research/raw/modelops_kb/db/q3.csv", ROOT / "_research/raw/glue_streams/db/q3.csv"]


def _settings(a) -> Settings:
    s = Settings()
    if a.bedrock_profile:
        s.bedrock_profile = a.bedrock_profile
    if a.s3_profile:
        s.s3_profile = a.s3_profile
    if a.model:
        s.model_id = a.model
    if a.no_cache:
        s.use_cache = False
    return s


def _graph(a, s, mode=None, offline=False):
    return build_graph(mode or a.mode, settings=s, llm=FakeLLM(a.fake_llm) if a.fake_llm else None,
                       allow_draft_kb=a.draft_kb, offline=offline or getattr(a, "offline", False))


def _brief(out: dict) -> dict:
    c = out.get("card") or {}
    r = c.get("rca") or {}
    ai = c.get("ai") or {}
    return {"case_id": c.get("case_id"), "usecase": (c.get("usecase") or {}).get("code"), "badge": c.get("badge"),
            "severity": r.get("severity"), "priority": r.get("priority_score"),
            "cause": (r.get("likely_cause") or {}).get("cause"), "kb_status": r.get("kb_status"),
            "attempts": ai.get("attempts"), "validation_errors": ai.get("validation_errors"),
            "cached": out.get("cached"), "errors": c.get("errors") or out.get("errors"),
            "summary": r.get("for_management_summary"), "card_file": c.get("legacy_file")}


def cmd_diagnose(a):
    s = _settings(a)
    out = diagnose(_graph(a, s), {"inferenceid": a.inferenceid}, a.mode)
    print(json.dumps(_brief(out) if not a.full else out.get("card"), indent=2, ensure_ascii=False, default=str))


def _snapshot_rows():
    rows = []
    for p in SNAPSHOTS:
        if p.exists():
            with open(p, encoding="utf-8-sig") as f:
                rows += list(csv.DictReader(f))
    return rows


def cmd_snapshot(a):
    s = _settings(a)
    rows = [r for r in _snapshot_rows() if (r.get("alarmname") or "").strip().lower() == a.alarmname.strip().lower()]
    if not rows:
        sys.exit(f"no snapshot row for alarm name {a.alarmname!r}")
    out = diagnose(_graph(a, s), {"alarm": rows[min(a.index, len(rows) - 1)]}, a.mode)
    print(json.dumps(_brief(out) if not a.full else out.get("card"), indent=2, ensure_ascii=False, default=str))


def cmd_golden(a):
    s = _settings(a)
    cases = ReadOnlyDB(s).query("golden_cases", per_alarm=a.per_alarm, days=a.days)
    if a.alarm:
        cases = [c for c in cases if c.get("alarmname") in a.alarm]
    cases = cases[: a.limit]
    out_dir = s.cache_dir / "eval" / datetime.now(timezone.utc).replace(tzinfo=None).strftime("%Y%m%d_%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    g = _graph(a, s, "grounded")
    gl = _graph(a, s, "legacy") if a.compare_legacy else None
    rows = []
    for i, c in enumerate(cases, 1):
        t0 = time.time()
        out = diagnose(g, {"inferenceid": int(c["inferenceid"])}, "grounded")
        b = _brief(out)
        card = out.get("card") or {}
        calls = (card.get("ai") or {}).get("calls") or []
        row = {"inferenceid": c["inferenceid"], "alarmname": c["alarmname"], "equipment_id": c["equipment_id"],
               "technician_comment": c.get("comment"), "marked_false_alarm": c.get("falsealarm"),
               "usecase": b["usecase"], "badge": b["badge"], "severity": b["severity"], "priority": b["priority"],
               "ai_cause": b["cause"], "attempts": b["attempts"],
               "validation_errors": " | ".join(b["validation_errors"] or []),
               "errors": " | ".join(b["errors"] or []), "seconds": round(time.time() - t0, 1),
               "input_tokens": sum(int(x.get("input_tokens") or 0) for x in calls),
               "output_tokens": sum(int(x.get("output_tokens") or 0) for x in calls),
               "ai_summary": b["summary"]}
        if gl is not None:
            lo = diagnose(gl, {"inferenceid": int(c["inferenceid"])}, "legacy")
            lr = (lo.get("card") or {}).get("rca") or {}
            row.update({"legacy_severity": lr.get("severity"), "legacy_confidence": lr.get("confidence"),
                        "legacy_downtime_h": lr.get("estimated_downtime_hours"), "legacy_cause": lr.get("what_went_wrong")})
        rows.append(row)
        print(f"[{i}/{len(cases)}] {c['alarmname']} {c['inferenceid']}: {b['badge']} {b['severity']} "
              f"attempts={b['attempts']} {row['seconds']}s", flush=True)
    if rows:
        with open(out_dir / "results.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
    print(f"results: {out_dir / 'results.csv'}")


def main(argv=None):
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="python -m rca.cli")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp):
        sp.add_argument("--mode", choices=["grounded", "legacy"], default="grounded")
        sp.add_argument("--draft-kb", action="store_true", help="use unreviewed *.generated.yaml KB drafts")
        sp.add_argument("--fake-llm", nargs="?", const="good", default=None,
                        help="offline fake model: good | bad_cause | bad_then_good | not_json")
        sp.add_argument("--bedrock-profile")
        sp.add_argument("--s3-profile")
        sp.add_argument("--model")
        sp.add_argument("--no-cache", action="store_true")
        sp.add_argument("--full", action="store_true", help="print the whole card")

    d = sub.add_parser("diagnose")
    d.add_argument("--inferenceid", type=int, required=True)
    common(d)
    d.set_defaults(fn=cmd_diagnose)

    sn = sub.add_parser("snapshot")
    sn.add_argument("--alarmname", required=True)
    sn.add_argument("--index", type=int, default=0)
    sn.add_argument("--offline", action="store_true", help="no DB context")
    common(sn)
    sn.set_defaults(fn=cmd_snapshot)

    gd = sub.add_parser("golden")
    gd.add_argument("--per-alarm", type=int, default=2)
    gd.add_argument("--days", type=int, default=120)
    gd.add_argument("--limit", type=int, default=30)
    gd.add_argument("--alarm", action="append", help="only these alarm names (repeatable)")
    gd.add_argument("--compare-legacy", action="store_true")
    common(gd)
    gd.set_defaults(fn=cmd_golden)

    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
