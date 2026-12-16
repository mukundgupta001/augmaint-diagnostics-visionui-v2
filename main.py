"""
AugMaint Diagnostics — FastAPI backend
=======================================
Run with:  uvicorn main:app --reload --port 8000

This exposes the SAME core logic that used to live inside app.py
(Streamlit) as a small set of JSON + file endpoints, so a real
frontend (static/index.html) can drive it instead of Streamlit.

Endpoints
---------
GET  /api/health                         -> sanity check / import status
POST /api/run                            -> run pipeline for one date+plant
GET  /api/pareto/{run_id}                -> pareto table for a finished run
GET  /api/dashboard/{run_id}             -> dashboard PNG
GET  /api/anomaly-image/{run_id}         -> anomaly PNG
GET  /api/rca/{run_id}                   -> RCA json for the primary machine
POST /api/chat/{run_id}                  -> ask a follow-up question (Bedrock)
POST /api/report                         -> generate HTML/PDF report for a date range
GET  /api/report/{report_id}.html        -> fetch generated HTML report
GET  /api/report/{report_id}.pdf         -> fetch generated PDF report
POST /api/backfill                       -> run the pipeline for every day in a range
"""

import io
import json
import uuid
import traceback
from datetime import datetime, date, timedelta
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

# ── Backend imports (unchanged core logic) ───────────────────────────────────
try:
    from machine_rca_pipeline import (
        Config,
        MachineDiagnosticsPipeline,
        get_alarm_display_name,
        get_alarm_pdf,
        get_manifest,
    )
    BACKEND_OK = True
    _IMPORT_ERR = None
except Exception as e:
    BACKEND_OK = False
    _IMPORT_ERR = str(e)

try:
    import report_generator as RPT
    REPORT_OK = True
    _REPORT_ERR = None
except Exception as e:
    REPORT_OK = False
    _REPORT_ERR = str(e)

APP_DIR = Path(__file__).parent
RUNS_DIR = APP_DIR / "runs_cache"
REPORTS_DIR = APP_DIR / "reports_cache"
RUNS_DIR.mkdir(exist_ok=True)
REPORTS_DIR.mkdir(exist_ok=True)

app = FastAPI(title="AugMaint Diagnostics API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# In-memory registry of finished runs: run_id -> result dict (+ file paths)
RUN_STORE: dict[str, dict] = {}


# ─────────────────────────────────────────────────────────────────────────────
# Schemas
# ─────────────────────────────────────────────────────────────────────────────
class RunRequest(BaseModel):
    target_date: str                        # "YYYY-MM-DD" (start date in range mode)
    target_date_end: Optional[str] = None   # "YYYY-MM-DD" -> if set and != target_date, RANGE mode
    plant: str
    top_n: int = 6


class ChatRequest(BaseModel):
    message: str
    lang: str = "EN"


class ReportRequest(BaseModel):
    start: str
    end: Optional[str] = None    # omit / == start -> single-day report
    plant: Optional[str] = None


class BackfillRequest(BaseModel):
    start: str
    end: Optional[str] = None    # omit / == start -> backfill just one day
    plant: str
    top_n: int = 6


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────
def _require_backend():
    if not BACKEND_OK:
        raise HTTPException(500, f"Backend import failed: {_IMPORT_ERR}")


def _pil_to_png_bytes(img) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _serialize_top_counts(top_counts):
    """pandas DataFrame -> list[dict] the frontend can render as a table."""
    cols = [c for c in top_counts.columns if c not in ("timestamp", "raw_timestamp")]
    out = []
    for _, row in top_counts.iterrows():
        rec = {c: (None if row[c] != row[c] else row[c]) for c in cols}  # NaN-safe
        rec["display_alarm"] = get_alarm_display_name(str(row.get("error_code", "")))
        # Frontend reads `machine` (see other endpoints in this file that already
        # alias target_machine -> machine, e.g. lines ~234 and ~503). The Pareto
        # DataFrame column here is named `machine_id`, so without this alias the
        # frontend was getting `undefined`/"—" for the machine column and chart labels.
        rec["machine"] = rec.get("machine_id")
        out.append(rec)
    return out


def _rca_summary(result: dict) -> dict:
    rca = result.get("rca") or {}
    return {
        "run_id": result["run_id"],
        "requested_date": result["requested_date"],
        "resolved_date": result["resolved_date"],
        "date_fallback": result["date_fallback"],
        "plant": result["plant"],
        "target_machine": result["target_machine"],
        "alarm_type": result["alarm_type"],
        "alarm_display": get_alarm_display_name(result["alarm_type"]),
        "alarm_count": result["alarm_count"],
        "alarm_ts": result["alarm_ts"].isoformat() if isinstance(result["alarm_ts"], datetime) else result["alarm_ts"],
        "image_key": result.get("image_key"),
        # kb_source now comes from the RCA itself (v3) e.g. "SHM/model_doc.yaml"
        "kb_source": rca.get("kb_source") or get_alarm_pdf(result["alarm_type"]),
        "usecase": rca.get("usecase", ""),
        "usecase_id": rca.get("usecase_id", ""),
        "machine_type": rca.get("machine_type", ""),
        "cluster_id": rca.get("cluster_id", ""),
        "model_algorithm": rca.get("model_algorithm", ""),
        "priority_score": rca.get("priority_score"),
        # Convenience top-level plain-language fields (full detail still in rca)
        "management_summary": rca.get("for_management_summary", ""),
        "correlated_alarms": rca.get("correlated_alarms", []),
        "top_counts": _serialize_top_counts(result["top_counts"]),
        "machine_breakdown": result.get("machine_breakdown", {}),
        "rca": rca,
        "has_dashboard": bool(result.get("dashboard_path")),
        "has_image": result.get("anomaly_image") is not None,
        # Range-mode fields (empty/False for a plain single-day run)
        "is_range_result": result.get("is_range_result", False),
        "range_breakdown": result.get("range_breakdown", []),
        "range_summary": result.get("range_summary"),
    }


# ─────────────────────────────────────────────────────────────────────────────
# Health
# ─────────────────────────────────────────────────────────────────────────────
@app.get("/api/health")
def health():
    return {
        "backend_ok": BACKEND_OK,
        "backend_error": _IMPORT_ERR,
        "report_ok": REPORT_OK,
        "report_error": _REPORT_ERR,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Knowledge Base status
# ─────────────────────────────────────────────────────────────────────────────
@app.get("/api/kb/status")
def kb_status():
    """
    KB coverage summary for the sidebar indicator: which analytical use-cases
    have full KB content, how many clusters and machines are mapped.
    """
    _require_backend()
    try:
        return get_manifest().status()
    except Exception as e:
        raise HTTPException(500, f"KB status failed: {e}")


@app.get("/api/kb/machine/{machine}")
def kb_machine(machine: str):
    """
    Resolve a machine (id or short name like FCB_050) to its machine type,
    cluster, and the analytical use-cases that apply to it.
    """
    _require_backend()
    try:
        resolved = get_manifest().resolve_machine(machine)
        resolved["machine_query"] = machine
        return resolved
    except Exception as e:
        raise HTTPException(500, f"KB machine lookup failed: {e}")


# ─────────────────────────────────────────────────────────────────────────────
# Run pipeline
# ─────────────────────────────────────────────────────────────────────────────
@app.post("/api/run")
def run_pipeline(req: RunRequest):
    """
    Single-day mode:  target_date_end omitted (or == target_date)
                       -> pipeline.run() for that one date, exactly as before.

    Range mode:        target_date_end set and != target_date
                       -> pipeline.run_range(), the SAME day-by-day engine
                          backfill uses. Each day in the range gets its own
                          independent Pareto/RCA (own JSON saved to disk),
                          then we pick whichever day had the highest alarm
                          count as the "headline" incident for the main
                          dashboard, and return a per-day breakdown
                          alongside it (range_breakdown) so the frontend can
                          render the same per-day table/graphs the old
                          Streamlit UI showed.

    NOTE: we deliberately do NOT merge the whole range into one combined
    Pareto count — that hides per-day variation (see app.py comments this
    was ported from). Routing range requests through run_range() keeps
    per-day results distinct.
    """
    _require_backend()
    if not req.plant.strip():
        raise HTTPException(400, "Plant ID cannot be empty.")

    is_range = bool(req.target_date_end and req.target_date_end != req.target_date)

    pipeline = MachineDiagnosticsPipeline()
    range_breakdown: list = []
    range_summary: Optional[dict] = None

    try:
        if is_range:
            summary = pipeline.run_range(
                start_date=req.target_date,
                end_date=req.target_date_end,
                target_plant=req.plant,
                top_n=req.top_n,
            )
            day_results = summary.get("results", {})
            if not day_results:
                raise RuntimeError(
                    f"No day in {req.target_date} → {req.target_date_end} produced any "
                    f"result. Errors: {summary.get('errors')}"
                )

            # Headline day = highest alarm count, tie-break = most recent date.
            best_date_str, result = max(
                day_results.items(),
                key=lambda kv: (kv[1]["alarm_count"], kv[0]),
            )
            result = dict(result)  # don't mutate the cached day-result
            result["resolved_date"] = f"{req.target_date} → {req.target_date_end}"
            result["date_fallback"] = bool(result.get("date_fallback"))

            range_breakdown = [
                {
                    "date": d,
                    "machine": r["target_machine"],
                    "alarm_type": r["alarm_type"],
                    "alarm_display": get_alarm_display_name(r["alarm_type"]),
                    "alarm_count": r["alarm_count"],
                    "is_headline": d == best_date_str,
                }
                for d, r in sorted(day_results.items())
            ]
            range_summary = {
                "start_date": req.target_date,
                "end_date": req.target_date_end,
                "days_total": summary["days_total"],
                "days_ok": summary["days_ok"],
                "days_skipped": summary["days_skipped"],
                "headline_date": best_date_str,
                "errors": summary.get("errors", {}),
            }
        else:
            result = pipeline.run(
                target_date=req.target_date,
                target_plant=req.plant,
                top_n=req.top_n,
            )
    except Exception as e:
        raise HTTPException(500, f"Pipeline failed: {e}\n{traceback.format_exc()[-800:]}")

    run_id = uuid.uuid4().hex[:12]
    result["run_id"] = run_id
    result["plant"] = req.plant
    result["is_range_result"] = is_range
    result["range_breakdown"] = range_breakdown
    result["range_summary"] = range_summary

    # Persist images to disk so they can be served back over HTTP.
    if result.get("dashboard_path"):
        dash_out = RUNS_DIR / f"{run_id}_dashboard.png"
        try:
            Path(result["dashboard_path"]).replace(dash_out)
        except Exception:
            # dashboard_path might already be a saved matplotlib file path elsewhere
            dash_out = Path(result["dashboard_path"])
        result["dashboard_file"] = str(dash_out)

    if result.get("anomaly_image") is not None:
        img_out = RUNS_DIR / f"{run_id}_anomaly.png"
        result["anomaly_image"].save(img_out)
        result["anomaly_file"] = str(img_out)

    RUN_STORE[run_id] = result
    return _rca_summary(result)


@app.get("/api/pareto/{run_id}")
def get_pareto(run_id: str):
    result = RUN_STORE.get(run_id)
    if not result:
        raise HTTPException(404, "Unknown run_id")
    return {
        "top_counts": _serialize_top_counts(result["top_counts"]),
        "machine_breakdown": result.get("machine_breakdown", {}),
    }


@app.get("/api/rca/{run_id}")
def get_rca(run_id: str):
    result = RUN_STORE.get(run_id)
    if not result:
        raise HTTPException(404, "Unknown run_id")
    return _rca_summary(result)


@app.get("/api/dashboard/{run_id}")
def get_dashboard(run_id: str):
    result = RUN_STORE.get(run_id)
    if not result or not result.get("dashboard_file"):
        raise HTTPException(404, "No dashboard for this run")
    return FileResponse(result["dashboard_file"], media_type="image/png")


@app.get("/api/anomaly-image/{run_id}")
def get_anomaly_image(run_id: str):
    result = RUN_STORE.get(run_id)
    if not result or not result.get("anomaly_file"):
        raise HTTPException(404, "No anomaly image for this run")
    return FileResponse(result["anomaly_file"], media_type="image/png")


@app.get("/api/rca-download/{run_id}")
def download_rca_json(run_id: str):
    result = RUN_STORE.get(run_id)
    if not result or not result.get("rca_json_path"):
        raise HTTPException(404, "No RCA json for this run")
    path = Path(result["rca_json_path"])
    if not path.exists():
        raise HTTPException(404, "RCA json file missing on disk")
    return FileResponse(path, media_type="application/json", filename=path.name)


# ─────────────────────────────────────────────────────────────────────────────
# Chat (Bedrock follow-up questions, same prompt logic as the old Streamlit tab)
# ─────────────────────────────────────────────────────────────────────────────
@app.post("/api/chat/{run_id}")
def chat(run_id: str, req: ChatRequest):
    _require_backend()
    result = RUN_STORE.get(run_id)
    if not result:
        raise HTTPException(404, "Unknown run_id")

    rca = result.get("rca") or {}
    context_parts = [
        f"Date    : {result['resolved_date']}",
        f"Plant   : {result['plant']}",
        f"Machine : {result['target_machine']}",
        f"Alarm   : {get_alarm_display_name(result['alarm_type'])} (raw: {result['alarm_type']})",
        f"Count   : {result['alarm_count']}",
    ]
    if "root_cause_summary" in rca:
        context_parts.append(f"RCA Summary  : {rca.get('root_cause_summary', '')}")
        context_parts.append(f"Failure Mode : {rca.get('failure_mode', '')}")
        context_parts.append(f"Severity     : {rca.get('severity', '')}")
        acts = rca.get("immediate_actions", [])
        if acts:
            context_parts.append("Immediate Actions:\n" + "\n".join(f"  {a}" for a in acts))
    context_str = "\n".join(context_parts)

    lang_instruction = {
        "EN": "Respond in English.",
        "HI": "हिंदी में जवाब दें।",
        "JA": "日本語で回答してください。",
    }.get(req.lang, "Respond in English.")

    try:
        import boto3
        cfg = Config()
        kwargs = dict(region_name=cfg.AWS_REGION)
        if cfg.ACC_B_KEY:
            kwargs["aws_access_key_id"] = cfg.ACC_B_KEY
            kwargs["aws_secret_access_key"] = cfg.ACC_B_SECRET
        if cfg.ACC_B_TOKEN:
            kwargs["aws_session_token"] = cfg.ACC_B_TOKEN

        br = boto3.client("bedrock-runtime", **kwargs)
        full_prompt = (
            f"You are an expert industrial maintenance AI assistant for AugMaint. "
            f"{lang_instruction} Answer concisely and practically. "
            f"Use bullet points where helpful.\n\n"
            f"Current Diagnosis Context:\n{context_str}\n\n"
            f"Question: {req.message}"
        )
        resp = br.converse(
            modelId=cfg.BEDROCK_MODEL_ID,
            system=[{"text": "You are an expert industrial maintenance AI assistant."}],
            messages=[{"role": "user", "content": [{"text": full_prompt}]}],
            inferenceConfig={"maxTokens": 800, "temperature": 0.3},
        )
        answer = resp["output"]["message"]["content"][0]["text"].strip()
    except Exception as e:
        answer = f"⚠️ AI unavailable: {str(e)[:200]}"

    return {"answer": answer}


# ─────────────────────────────────────────────────────────────────────────────
# Reports
# ─────────────────────────────────────────────────────────────────────────────
@app.post("/api/report")
def generate_report(req: ReportRequest):
    """
    Same single-day/range toggle logic as /api/run and /api/backfill:
    if `end` is omitted or equal to `start`, this is a single-day report.
    Otherwise it's a range.

    Either way, this now walks the range DAY BY DAY via
    report_generator.generate_iterative() — mirroring
    MachineDiagnosticsPipeline.run_range()'s loop — instead of doing one
    bulk filter over the whole range. That gives an explicit
    day_breakdown + missing_dates list (which days had no RCA data),
    so a report over a range that was never fully backfilled tells you
    exactly which days are missing instead of silently looking complete.
    """
    if not REPORT_OK:
        raise HTTPException(500, f"report_generator import failed: {_REPORT_ERR}")
    _require_backend()
    try:
        start = datetime.strptime(req.start, "%Y-%m-%d").date()
        end = datetime.strptime(req.end, "%Y-%m-%d").date() if req.end else start
        records, agg, charts, meta = RPT.generate_iterative(Config.OUTPUT_DIR, start, end, req.plant)
    except Exception as e:
        raise HTTPException(500, f"Report generation failed: {e}\n{traceback.format_exc()[-800:]}")

    if not records:
        return {
            "empty": True,
            "message": "No incidents found in this date range.",
            "missing_dates": meta.get("missing_dates", []),
            "coverage": meta.get("coverage"),
        }

    report_id = uuid.uuid4().hex[:12]
    html = RPT.build_html(records, agg, charts, meta)
    (REPORTS_DIR / f"{report_id}.html").write_text(html, encoding="utf-8")

    pdf_ready = False
    if RPT.pdf_available():
        try:
            pdf_bytes = RPT.build_pdf(records, agg, charts, meta)
            (REPORTS_DIR / f"{report_id}.pdf").write_bytes(pdf_bytes)
            pdf_ready = True
        except Exception:
            pdf_ready = False

    return {
        "empty": False,
        "report_id": report_id,
        "incident_count": len(records),
        "html_url": f"/api/report/{report_id}.html",
        "pdf_url": f"/api/report/{report_id}.pdf" if pdf_ready else None,
        "day_breakdown": meta.get("day_breakdown", []),
        "missing_dates": meta.get("missing_dates", []),
        "coverage": meta.get("coverage"),
    }


@app.get("/api/report/{report_id}.html")
def get_report_html(report_id: str):
    path = REPORTS_DIR / f"{report_id}.html"
    if not path.exists():
        raise HTTPException(404, "Report not found")
    return FileResponse(path, media_type="text/html")


@app.get("/api/report/{report_id}.pdf")
def get_report_pdf(report_id: str):
    path = REPORTS_DIR / f"{report_id}.pdf"
    if not path.exists():
        raise HTTPException(404, "PDF report not available")
    return FileResponse(path, media_type="application/pdf", filename=f"maintenance_report_{report_id}.pdf")


# ─────────────────────────────────────────────────────────────────────────────
# Per-machine downloadable report (hand to the line technician)
# ─────────────────────────────────────────────────────────────────────────────
@app.get("/api/incident-report/{machine}.html")
def incident_report_html(machine: str, date: Optional[str] = None):
    """
    Standalone plain-language report for a single machine, ready to print and
    hand to the technician at the line. `date` (YYYY-MM-DD) is optional; if
    omitted the most recent incident for that machine is used.
    """
    if not REPORT_OK:
        raise HTTPException(500, f"report_generator import failed: {_REPORT_ERR}")
    record = RPT.find_record(Config.OUTPUT_DIR, machine, date)
    if not record:
        raise HTTPException(404, f"No incident found for machine '{machine}'")
    html = RPT.build_incident_html(record)
    return HTMLResponse(content=html)


@app.get("/api/incident-report/{machine}.pdf")
def incident_report_pdf(machine: str, date: Optional[str] = None):
    if not REPORT_OK:
        raise HTTPException(500, f"report_generator import failed: {_REPORT_ERR}")
    if not RPT.pdf_available():
        raise HTTPException(400, "PDF export not available (reportlab not installed)")
    record = RPT.find_record(Config.OUTPUT_DIR, machine, date)
    if not record:
        raise HTTPException(404, f"No incident found for machine '{machine}'")
    try:
        pdf_bytes = RPT.build_incident_pdf(record)
    except Exception as e:
        raise HTTPException(500, f"PDF generation failed: {e}")
    safe = str(machine).replace("/", "_").replace("\\", "_")
    return StreamingResponse(
        io.BytesIO(pdf_bytes),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="report_{safe}.pdf"'},
    )


# ─────────────────────────────────────────────────────────────────────────────
# Backfill (multi-day run)
# ─────────────────────────────────────────────────────────────────────────────
@app.post("/api/backfill")
def backfill(req: BackfillRequest):
    """
    Fills in every day in [start, end] in one call by delegating straight to
    MachineDiagnosticsPipeline.run_range() — the SAME engine range-mode
    /api/run uses and the SAME one app.py's backfill button used. This is
    the fix for backfilled data not showing up correctly in reports: the
    old version here re-implemented its own day-by-day loop calling
    pipeline.run() directly, which duplicated (and could drift from)
    run_range()'s own retry/skip/logging behaviour. Now there is exactly
    one place that owns "iterate over a date range" logic.
    """
    _require_backend()
    if not req.plant.strip():
        raise HTTPException(400, "Plant ID cannot be empty.")

    start = datetime.strptime(req.start, "%Y-%m-%d").date()
    end = datetime.strptime(req.end, "%Y-%m-%d").date() if req.end else start
    if start > end:
        start, end = end, start

    pipeline = MachineDiagnosticsPipeline()
    summary = pipeline.run_range(
        start_date=start.strftime("%Y-%m-%d"),
        end_date=end.strftime("%Y-%m-%d"),
        target_plant=req.plant,
        top_n=req.top_n,
    )

    days = [
        {"date": d, "status": "ok", "machine": r["target_machine"],
         "alarm_type": get_alarm_display_name(r["alarm_type"]), "alarm_count": r["alarm_count"]}
        for d, r in sorted(summary["results"].items())
    ] + [
        {"date": d, "status": "skipped", "error": err[:200]}
        for d, err in sorted(summary["errors"].items())
    ]
    days.sort(key=lambda x: x["date"])

    return {
        "ok": summary["days_ok"],
        "skipped": summary["days_skipped"],
        "total": summary["days_total"],
        "days": days,
        # Points the frontend straight at the report for the range just
        # backfilled, mirroring app.py's auto-jump-to-report behaviour.
        "report_start": start.isoformat(),
        "report_end": end.isoformat(),
        "plant": req.plant,
    }


# ─────────────────────────────────────────────────────────────────────────────
# v2: Diagnostic screen (Self Analysis) + Diagnostics Assistant chat (rca/ LangGraph engine)
# ─────────────────────────────────────────────────────────────────────────────
try:
    from rca.api import router as _v2_router
    app.include_router(_v2_router)
except Exception as _e:  # keep the v1 app running if v2 deps are missing
    print(f"[v2] diagnostics API not loaded: {_e}")

# React build of the Diagnostic screen + chat overlay (ui/ -> ui/dist), served at /diagnostics
_UI_DIST = APP_DIR / "ui" / "dist"
if _UI_DIST.exists():
    app.mount("/diagnostics", StaticFiles(directory=str(_UI_DIST), html=True), name="diagnostics-ui")


@app.middleware("http")
async def _ui_cache_headers(request, call_next):
    """The page itself must never be cached (a new build changes the file names it loads); the hashed files in
    /assets never change, so they can be cached for good."""
    resp = await call_next(request)
    path = request.url.path
    if path.startswith("/diagnostics"):
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable" if "/assets/" in path else "no-cache, must-revalidate"
    return resp

# ─────────────────────────────────────────────────────────────────────────────
# Static frontend (serve the new UI)
# ─────────────────────────────────────────────────────────────────────────────
app.mount("/", StaticFiles(directory=str(APP_DIR / "static"), html=True), name="static")