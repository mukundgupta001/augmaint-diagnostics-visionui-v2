"""
Shared service layer for the Diagnostic screen API and the chat tools.

- Filters (shops, lines, machines) from the Equipment Master snapshot (kb/platform/masters/equipment.csv)
- Self Analysis lists: alarm EPISODES (selfanalysis_episodes.sql), grouped per machine / per alarm type,
  with severity and description taken from the grounded RCA card when one exists (rules, never the AI).
- Jobs: RCA (diagnose_alarm graph, Claude Opus 5.5) and reports run in a small thread pool (async submit + poll,
  as on Lambda behind API Gateway).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import yaml

from .config import ROOT, Settings
from .db import ReadOnlyDB
from .naming import present_card, tag_display
from .store import CardStore  # noqa: F401  (also used by api.py as SV.CardStore)

logger = logging.getLogger("rca.service")

SEV_ORDER = {"CRITICAL": 4, "HIGH": 3, "MEDIUM": 2, "LOW": 1}
_settings = Settings()
_settings.bedrock_profile = _settings.bedrock_profile or os.getenv("RCA_BEDROCK_PROFILE") or None
ALLOW_DRAFT = os.getenv("RCA_ALLOW_DRAFT_KB", "true").lower() in ("1", "true", "yes")


def settings() -> Settings:
    return _settings


# ── filters ─────────────────────────────────────────────────────────────────
def filters(shop_id: Optional[int] = None) -> dict:
    import masters_context as mc
    eq = mc._read_csv("equipment")
    shops = {}
    for r in eq:
        try:
            sid = int(r.get("shop_id") or 0)
        except ValueError:
            continue
        shops.setdefault(sid, {"shop_id": sid, "shop_name": r.get("shop_name"), "plant": r.get("plant_name")})
    out = {"shops": sorted(shops.values(), key=lambda x: x["shop_name"] or ""), "shifts": {k: f"{a}-{b}" for k, (a, b) in SHIFTS.items()}, "shifts_confirmed": True}
    if shop_id is not None:
        rows = [r for r in eq if str(r.get("shop_id")) == str(shop_id) and str(r.get("is_active")).lower() not in ("f", "false")]
        out["lines"] = sorted({r.get("line_name") for r in rows if r.get("line_name")})
        out["machines"] = sorted(({"equipment_id": r["equipment_id"], "name": r.get("equipment_name"), "line": r.get("line_name")}
                                  for r in rows), key=lambda x: (x["line"] or "", x["name"] or ""))
    return out


# ── time ranges and shifts (IST) ─────────────────────────────────────────────
IST = timezone(timedelta(hours=5, minutes=30))

# MSIL shifts, confirmed 2026-12-15: A 06:00-15:30, B 15:30-24:00, C 00:00-06:00.
# The production day starts with shift A, so "18/06 Shift C" is the night 19/06 00:00-06:00.
# Override: RCA_SHIFTS="A=06:00-15:30,B=15:30-00:00,C=00:00-06:00"
def _parse_shifts(s: str) -> dict:
    out = {}
    for part in s.split(","):
        name, span = part.split("=")
        a, b = span.split("-")
        out[name.strip()] = (a.strip(), b.strip())
    return out


SHIFTS = _parse_shifts(os.getenv("RCA_SHIFTS", "A=06:00-15:30,B=15:30-00:00,C=00:00-06:00"))
_DAY_START = next(iter(SHIFTS.values()))[0]          # the first shift opens the production day


def _hm(x: str) -> tuple[int, int]:
    h, m = map(int, x.split(":"))
    return h, m


def shift_window(day: str, shift: str) -> tuple[datetime, datetime]:
    """Start and end (IST) of one shift of a production day (YYYY-MM-DD)."""
    if shift not in SHIFTS:
        raise ValueError(f"shift must be one of {list(SHIFTS)}")
    d0 = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=IST)
    a, b = SHIFTS[shift]
    start = d0.replace(hour=_hm(a)[0], minute=_hm(a)[1])
    if _hm(a) < _hm(_DAY_START):                     # after midnight: belongs to the previous production day
        start += timedelta(days=1)
    end = start.replace(hour=_hm(b)[0], minute=_hm(b)[1])
    if end <= start:
        end += timedelta(days=1)
    return start, end


MAX_RANGE_DAYS = 30                                   # custom range (Time Range filter): max 30 days (2026-12-15)


def shift_range(from_date: str, from_shift: str, to_date: str, to_shift: str) -> tuple[str, str]:
    """Figma "From: 18/06/2026 Shift A  To: 18/06/2026 Shift B" -> UTC from/to (start of From, end of To)."""
    fr = shift_window(from_date, from_shift)[0]
    to = shift_window(to_date, to_shift)[1]
    if to <= fr:
        raise ValueError("To must be after From")
    if to - fr > timedelta(days=MAX_RANGE_DAYS):
        raise ValueError(f"Range is limited to {MAX_RANGE_DAYS} days")
    u = lambda x: x.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    return u(fr), u(to)

def resolve_range(rng: str = "last_7_days", from_ts: Optional[str] = None, to_ts: Optional[str] = None):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if from_ts and to_ts:
        return from_ts, to_ts
    spans = {"last_15_min": timedelta(minutes=15), "last_30_min": timedelta(minutes=30), "last_1_hour": timedelta(hours=1),
             "last_day": timedelta(days=1), "last_7_days": timedelta(days=7), "last_15_days": timedelta(days=15),
             "last_30_days": timedelta(days=30)}
    if rng == "current_day":
        ist_now = datetime.now(IST)
        start = ist_now.replace(hour=_hm(_DAY_START)[0], minute=_hm(_DAY_START)[1], second=0, microsecond=0)
        if ist_now < start:
            start -= timedelta(days=1)
        f = start.astimezone(timezone.utc).replace(tzinfo=None)
        return f.strftime("%Y-%m-%d %H:%M:%S"), now.strftime("%Y-%m-%d %H:%M:%S")
    d = spans.get(rng, timedelta(days=7))
    return (now - d).strftime("%Y-%m-%d %H:%M:%S"), now.strftime("%Y-%m-%d %H:%M:%S")


# ── episodes (5 min memory cache: the tunnel query takes ~10 s) ─────────────
_EP_CACHE: dict = {}


def episodes(shop_id: int, from_ts: str, to_ts: str, include_closed: bool = False,
             line: Optional[str] = None, equipment_id: Optional[str] = None) -> list[dict]:
    key = (shop_id, from_ts[:16], to_ts[:16], include_closed, line, equipment_id)
    hit = _EP_CACHE.get(key)
    if hit and time.time() - hit[0] < 300:
        return hit[1]
    rows = ReadOnlyDB(_settings).query("selfanalysis_episodes", shop_id=int(shop_id), from_ts=from_ts, to_ts=to_ts,
                                       include_closed=bool(include_closed), line=line or None,
                                       equipment_id=equipment_id or None)
    _EP_CACHE[key] = (time.time(), rows)
    return rows


# ── descriptions and severity ───────────────────────────────────────────────
_KB_DESC: dict = {}


def usecase_description(alarmname: str) -> str:
    """Fixed plain text from the KB (decided: the list description is NOT written by the AI)."""
    if alarmname in _KB_DESC:
        return _KB_DESC[alarmname]
    from kb_manager import get_manifest
    m = get_manifest()
    code = m.usecase_by_alarm_name(alarmname)
    text = ""
    if code:
        for f in ("model_doc.yaml", "model_doc.generated.yaml"):
            p = ROOT / "kb" / "usecases" / code / f
            if p.exists():
                d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
                text = str(d.get("what_this_monitors") or "").strip().split(". ")[0].strip()
                break
        text = text or m.usecase_meta(code).get("display_name", "")
    _KB_DESC[alarmname] = (text[:150] + ("..." if len(text) > 150 else "")) if text else alarmname
    return _KB_DESC[alarmname]


def card_for(inferenceid) -> Optional[dict]:
    if not inferenceid:
        return None
    try:
        return CardStore(_settings).get(f"inf-{int(float(inferenceid))}")
    except Exception:
        return None


def machines_for(inferenceids: list) -> dict:
    """inferenceid -> equipment_id, from the alarm lists already loaded (5 min cache) or the RCA card.
    An id not found counts as its own machine (safe side for the report limit)."""
    want = {int(float(i)) for i in inferenceids if i not in (None, "")}
    out = {}
    for _, (_, rows) in list(_EP_CACHE.items()):
        for e in rows:
            try:
                k = int(float(e.get("inferenceid")))
            except (TypeError, ValueError):
                continue
            if k in want and k not in out:
                out[k] = e.get("equipment_id")
    for k in want - set(out):
        c = card_for(k)
        out[k] = ((c or {}).get("alarm") or {}).get("equipment_id") or f"unknown:{k}"
    return out


_LEAD = re.compile(r"^(the|a|an)\s+", re.I)
_PLACE = re.compile(r"\s(on|in|at|for)\s[A-Z]")


def plain_phrase(text: str, n: int = 80) -> str:
    """One crisp phrase from a cause / use-case text for the alarm and machine lists (the full text stays in the tooltip):
    no leading article, no bracketed asides when long, cut at the first clause or place name, lower-case start (keeps ATC, CNC)."""
    t = " ".join(str(text or "").split())
    if not t:
        return ""
    if t.lower().startswith("rule does not fit the machine"):
        return "likely false alarm, the rule does not fit this machine"
    t = _LEAD.sub("", t)
    for sep in (": ", "; "):
        i = t.find(sep)
        if i >= 20:
            t = t[:i]
    if len(t) > n:
        t = re.sub(r"\s*\([^)]*\)", "", t)                         # drop bracketed asides
    if len(t) > n:
        m = _PLACE.search(t[20:])
        if m:
            t = t[: 20 + m.start()]
    if len(t) > n:
        t = t[:n].rsplit(" ", 1)[0].rstrip(",;:( ") + "…"
    return t if (len(t) > 1 and t[1].isupper()) else t[:1].lower() + t[1:]


def describe(alarmname: str, card: Optional[dict]) -> tuple[str, str]:
    """(crisp phrase, full text) for an alarm type: the card's likely cause when it is diagnosed, else what the KB says it monitors."""
    full = _short_cause(card) or usecase_description(alarmname)
    return plain_phrase(full), full


def _sev(card: Optional[dict]) -> Optional[str]:
    return ((card or {}).get("rca") or {}).get("severity") if card else None


def _short_cause(card: Optional[dict]) -> Optional[str]:
    if not card:
        return None
    lc = (card.get("rca") or {}).get("likely_cause") or {}
    return lc.get("cause") if lc.get("kb_cause_id") is not None else None


def machine_list(eps: list[dict], top_n: int = 6) -> dict:
    by = {}
    for e in eps:
        m = by.setdefault(e["equipment_id"], {"equipment_id": e["equipment_id"], "machine": e.get("equipment_name") or e["equipment_id"],
                                              "line": e.get("line_name"), "alarm_types": set(), "alarm_count": 0,
                                              "severity": None, "description": None, "_best": -1, "undiagnosed": 0})
        m["alarm_types"].add(e["alarmname"])
        m["alarm_count"] += 1
        c = card_for(e.get("inferenceid"))
        sv = _sev(c)
        if not sv:
            m["undiagnosed"] += 1
        w = SEV_ORDER.get(sv or "", 0)
        if w > m["_best"]:
            m["_best"], m["severity"] = w, sv
            ph, full = describe(e["alarmname"], present_card(c))
            m["description"] = f"{e['alarmname']}: {ph}" if ph else e["alarmname"]
            m["description_full"] = full
    rows = []
    for m in by.values():
        m["alarm_types"] = len(m["alarm_types"])
        m.pop("_best")
        rows.append(m)
    rows.sort(key=lambda m: (-SEV_ORDER.get(m["severity"] or "", 0), -m["alarm_count"], m["machine"]))
    top = rows[: max(1, int(top_n))]
    sev_counts = {k: 0 for k in ("CRITICAL", "HIGH", "MEDIUM", "LOW", "NOT DIAGNOSED")}
    for e in eps:
        if e["equipment_id"] in {t["equipment_id"] for t in top}:
            sev_counts[_sev(card_for(e.get("inferenceid"))) or "NOT DIAGNOSED"] += 1
    total = sum(t["alarm_count"] for t in top)
    return {"rows": top, "tiles": {"total_alarms": total, "machines": len(top),
                                    "high_critical": sev_counts["CRITICAL"] + sev_counts["HIGH"]},
            "by_criticality": sev_counts, "machines_total": len(rows)}


def alarm_list(eps: list[dict], equipment_id: str) -> dict:
    by = {}
    for e in eps:
        if e["equipment_id"] != equipment_id:
            continue
        a = by.setdefault(e["alarmname"], {"alarm_type": e["alarmname"], "alarm_count": 0, "status": "CLOSED",
                                           "severity": None, "description": None, "episodes": [], "_best": -1})
        a["alarm_count"] += 1
        if e.get("status") == "OPEN":
            a["status"] = "OPEN"
        c = card_for(e.get("inferenceid"))
        sv = _sev(c)
        a["episodes"].append({"inferenceid": e.get("inferenceid"), "start": e.get("anomalystarttimestamp"),
                              "end": e.get("anomalyendtimestamp"), "tag": e.get("anomalytag"), "status": e.get("status"),
                              "signal": tag_display(e["equipment_id"], e.get("anomalytag") or ""),
                              "severity": sv, "diagnosed": bool(c)})
        w = SEV_ORDER.get(sv or "", 0)
        if w > a["_best"]:
            a["_best"], a["severity"] = w, sv
            a["description"], a["description_full"] = describe(e["alarmname"], present_card(c))
    rows = sorted(by.values(), key=lambda a: (-SEV_ORDER.get(a["severity"] or "", 0), -a["alarm_count"]))
    for a in rows:
        a.pop("_best")
    return {"rows": rows, "tiles": {"total_alarms": sum(a["alarm_count"] for a in rows), "alarm_types": len(rows),
                                    "high_critical": sum(1 for a in rows for ep in a["episodes"]
                                                         if ep["severity"] in ("CRITICAL", "HIGH"))}}


# ── jobs (RCA = Opus 5.5 graph; reports) ────────────────────────────────────
_POOL = ThreadPoolExecutor(max_workers=int(os.getenv("RCA_JOB_WORKERS", "2")))
JOBS: dict = {}


def submit(fn) -> None:
    """Start a job. On AWS Lambda (RCA_SYNC_JOBS=1) the job runs before the response is sent: Lambda freezes the
    container after the response, so a background thread would never finish. Each job records its own errors."""
    if os.getenv("RCA_SYNC_JOBS") == "1":
        fn()
        return
    _POOL.submit(fn)
_GRAPH = {"g": None}
_GLOCK = threading.Lock()


def _graph():
    with _GLOCK:
        if _GRAPH["g"] is None:
            from .graph import build_graph
            _GRAPH["g"] = build_graph("grounded", settings=_settings, allow_draft_kb=ALLOW_DRAFT, export_legacy=True)
        return _GRAPH["g"]


JOBS_KEEP_S, JOBS_MAX = 6 * 3600, 500                   # in-memory job records: the shared copy is on S3 (shared_state)


def _prune_jobs() -> None:
    cut = time.time() - JOBS_KEEP_S
    for k in [k for k, j in list(JOBS.items()) if j.get("created", 0) < cut and j.get("status") in ("done", "failed")]:
        JOBS.pop(k, None)
    if len(JOBS) >= JOBS_MAX:                          # room for the job about to be added
        for k in sorted(JOBS, key=lambda k: JOBS[k].get("created", 0))[: len(JOBS) - JOBS_MAX + 1]:
            JOBS.pop(k, None)


def _new_job(kind: str, user: str, meta: dict) -> dict:
    _prune_jobs()
    jid = uuid.uuid4().hex[:12]
    JOBS[jid] = {"id": jid, "kind": kind, "user": user, "status": "queued", "created": time.time(), "meta": meta,
                 "result": None, "error": None, "progress": ""}
    return JOBS[jid]


def submit_rca(inferenceid: int, user: str, force: bool = False) -> dict:
    """Return the cached card at once, or start an Opus job."""
    if not force:
        c = card_for(inferenceid)
        if c:
            return {"status": "done", "card": present_card(c), "cached": True}
    job = _new_job("rca", user, {"inferenceid": int(inferenceid)})
    if _invoke_worker({"kind": "rca", "job": job}):       # AWS Lambda: a second invocation runs it (no 30 s limit)
        return {"status": "queued", "job_id": job["id"]}
    submit(lambda: run_rca_job(job))
    return {"status": "queued", "job_id": job["id"]}


def run_rca_job(job: dict) -> None:
    from . import shared_state as state
    iid, user = int(job["meta"]["inferenceid"]), job["user"]
    JOBS[job["id"]] = job
    job["status"] = "running"
    state.put_json(f"jobs/{job['id']}.json", job)
    try:
        from . import usage as US
        US.bind(user=user, ref=f"rca:{iid}", feature="rca")
        from .graph import diagnose
        out = diagnose(_graph(), {"inferenceid": iid})
        job["result"] = {"case_id": out["card"]["case_id"]}
        job["status"] = "done"
    except Exception as e:
        logger.exception("rca job failed")
        job["status"], job["error"] = "failed", f"{type(e).__name__}: {str(e)[:300]}"
    state.put_json(f"jobs/{job['id']}.json", job)


def _invoke_worker(payload: dict) -> bool:
    """On AWS Lambda (RCA_ASYNC_INVOKE=1): save the job and start this function again, asynchronously, to run it.
    The API answers at once; the browser polls /jobs/{id}, which reads the job from the shared state."""
    if os.getenv("RCA_ASYNC_INVOKE") != "1" or not os.getenv("AWS_LAMBDA_FUNCTION_NAME"):
        return False
    import json

    import boto3

    from . import shared_state as state
    state.put_json(f"jobs/{payload['job']['id']}.json", payload["job"])
    boto3.client("lambda").invoke(FunctionName=os.environ["AWS_LAMBDA_FUNCTION_NAME"], InvocationType="Event",
                                  Payload=json.dumps({"rca_worker": payload}, default=str).encode())
    return True


def _budgets() -> dict:
    from .chat import cfg as chat_cfg
    return chat_cfg().get("budgets") or {}


def submit_report(user: str, inferenceids: list, title: str, max_new: int = 10) -> dict:
    job = _new_job("report", user, {"count": len(inferenceids), "title": title})

    def run():
        job["status"] = "running"
        try:
            from datetime import date
            from . import usage as US
            US.bind(user=user, ref=f"report:{job['id']}", feature="report")
            import report_generator as RPT
            from .graph import diagnose
            store = CardStore(_settings)
            rid = job["id"]
            src = ROOT / "reports_cache" / f"v2_{rid}_src"
            src.mkdir(parents=True, exist_ok=True)
            new = 0
            for i, iid in enumerate(inferenceids, 1):
                job["progress"] = f"{i}/{len(inferenceids)}"
                c = card_for(iid)
                if not c:
                    if new >= max_new:
                        continue
                    try:                                   # stop new Opus calls once the daily cap is reached
                        US.check_budget(user, _budgets(), "report", _settings)
                    except Exception:
                        job["budget_stop"] = True
                        continue
                    c = diagnose(_graph(), {"inferenceid": int(float(iid))})["card"]
                    new += 1
                p = store.export_legacy(c, src)
                p2 = p.with_name(p.stem + "_" + c["case_id"] + ".json")
                p.rename(p2)
                uri = (c.get("chart") or {}).get("uri") or ""
                png = _settings.cache_dir / "charts" / (hashlib.sha256(uri.encode()).hexdigest()[:32] + ".png")
                if png.exists():
                    shutil.copy(png, str(p2)[:-5] + ".png")
            records = RPT.load_records(src)
            ds = [r["date"] for r in records if r["date"]]
            start, end = (min(ds), max(ds)) if ds else (date.today(), date.today())
            records, agg, charts, meta = RPT.generate_iterative(src, start, end, None)
            out = ROOT / "reports_cache"
            (out / f"{rid}.html").write_text(RPT.build_html(records, agg, charts, meta), encoding="utf-8")
            if RPT.pdf_available():
                (out / f"{rid}.pdf").write_bytes(RPT.build_pdf(records, agg, charts, meta))
            job["result"] = {"report_id": rid, "html": f"/api/report/{rid}.html", "pdf": f"/api/report/{rid}.pdf",
                             "incidents": len(records), "new_diagnoses": new,
                             "skipped_over_cap": max(0, sum(1 for x in inferenceids if not card_for(x))),
                             "stopped_by_budget": bool(job.get("budget_stop"))}
            job["status"] = "done"
        except Exception as e:
            logger.exception("report job failed")
            job["status"], job["error"] = "failed", f"{type(e).__name__}: {str(e)[:300]}"
    submit(run)
    return {"status": "queued", "job_id": job["id"]}


def job_status(jid: str, user: str) -> dict:
    from . import shared_state as state
    j = JOBS.get(jid)
    if state.enabled() and (not j or j.get("status") in ("queued", "running")):
        j = state.get_json(f"jobs/{''.join(c for c in jid if c.isalnum())}.json") or j   # may run in another container
    if not j or j["user"] != user:
        raise KeyError("job not found")
    out = {k: j[k] for k in ("id", "kind", "status", "progress", "error", "result")}
    if j["kind"] == "rca" and j["status"] == "done":
        out["card"] = present_card(CardStore(_settings).get(j["result"]["case_id"]))
    return out


def chart_path(case_id: str) -> Optional[Path]:
    c = CardStore(_settings).get(case_id)
    if not c:
        return None
    uri = (c.get("chart") or {}).get("uri") or ""
    p = _settings.cache_dir / "charts" / (hashlib.sha256(uri.encode()).hexdigest()[:32] + ".png")
    if not p.exists() and uri:
        # the diagnosis may have run in another container (AWS Lambda): read the chart again from S3 (same link)
        from .charts import ChartFetcher
        ChartFetcher(_settings).fetch(uri)
    return p if p.exists() else None


def thresholds_for(equipment_id: str, element_hint: Optional[str] = None) -> list[dict]:
    """Threshold Master rows of a machine (for the Update Threshold popup), optionally filtered by element."""
    import masters_context as mc
    rows = mc._by_equipment("threshold").get((equipment_id or "").strip().upper(), [])
    out, seen = [], set()
    for r in rows:
        key = (r.get("parameter_display_name"), r.get("alert_type"), r.get("value_of_parameter"))
        if key in seen:
            continue
        seen.add(key)
        if element_hint and element_hint.upper() not in f"{r.get('element')} {r.get('parameter_display_name')}".upper():
            continue
        out.append({"parameter": r.get("parameter_display_name"), "element": r.get("element"),
                    "alert_type": r.get("alert_type"), "current_value": r.get("value_of_parameter"),
                    "delay_or_frequency": f"{r.get('frequency_or_delay')} {r.get('value')}"})
    return out[:200]
