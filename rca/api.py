"""
/api/v2 routes for the Diagnostic screen (Self Analysis) and the Diagnostics Assistant (chat).

Auth: P2 replaces `current_user` with the Cognito id_token check + platform role "Diagnostics" + shop scope.
Locally the user comes from the X-User-Id header (default 'local-user').
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import service as SV
from .chat_store import LimitError

import logging

router = APIRouter(prefix="/api/v2", tags=["diagnostics-v2"])
logger = logging.getLogger("rca.api")
_CHAT = {"svc": None}


def chat():
    if _CHAT["svc"] is None:
        from .chat import ChatService
        _CHAT["svc"] = ChatService()
    return _CHAT["svc"]


def current_user(x_user_id: Optional[str]) -> str:
    u = (x_user_id or "local-user").strip()
    return "".join(c for c in u if c.isalnum() or c in "-_.@")[:64] or "local-user"


# ── Self Analysis ───────────────────────────────────────────────────────────
class SAFilters(BaseModel):
    shop_id: int = 7
    time_range: str = "last_7_days"
    from_ts: Optional[str] = None
    to_ts: Optional[str] = None
    # Figma custom range ("Time Range: Select"): dates YYYY-MM-DD + shift letter
    from_date: Optional[str] = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    from_shift: Optional[str] = Field(None, max_length=2)
    to_date: Optional[str] = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    to_shift: Optional[str] = Field(None, max_length=2)
    top_n: int = Field(6, ge=1, le=50)
    include_closed: bool = False
    line: Optional[str] = None
    equipment_id: Optional[str] = None


@router.get("/filters")
def get_filters(shop_id: Optional[int] = None):
    return SV.filters(shop_id)


def _eps(f: SAFilters):
    if f.time_range == "custom":
        try:
            fr, to = SV.shift_range(f.from_date or "", f.from_shift or "A", f.to_date or "", f.to_shift or "C")
        except ValueError as e:
            raise HTTPException(400, f"Time range: {e}")
    else:
        fr, to = SV.resolve_range(f.time_range, f.from_ts, f.to_ts)
    try:
        return fr, to, SV.episodes(f.shop_id, fr, to, f.include_closed, f.line, f.equipment_id)
    except Exception as e:
        raise HTTPException(503, f"Alarm data unavailable: {str(e)[:200]}")


@router.post("/selfanalysis/machines")
def sa_machines(f: SAFilters):
    fr, to, eps = _eps(f)
    return {"from_utc": fr, "to_utc": to, **SV.machine_list(eps, f.top_n)}


@router.post("/selfanalysis/alarms")
def sa_alarms(f: SAFilters):
    if not f.equipment_id:
        raise HTTPException(400, "equipment_id is required")
    fr, to, eps = _eps(f)
    return {"from_utc": fr, "to_utc": to, **SV.alarm_list(eps, f.equipment_id)}


class RCAReq(BaseModel):
    inferenceid: int
    force: bool = False


@router.post("/rca")
def rca(req: RCAReq, x_user_id: Optional[str] = Header(None)):
    user = current_user(x_user_id)
    if req.force or not SV.card_for(req.inferenceid):      # a new Opus call: check the AI budget first
        _budget(user)
    return SV.submit_rca(req.inferenceid, user, req.force)


def _budget(user: str):
    from . import usage as US
    from .chat import cfg as chat_cfg
    try:
        US.check_budget(user, chat_cfg().get("budgets") or {}, "report", SV.settings())
    except LimitError as e:
        raise HTTPException(429, str(e))


@router.get("/usage")
def usage(days: int = 1, mine: bool = True, x_user_id: Optional[str] = Header(None)):
    """Tokens and cost (USD, from kb/model_pricing.yaml) of this app's Bedrock calls, from the local ledger."""
    from . import usage as US
    from .chat import cfg as chat_cfg
    user = current_user(x_user_id)
    s = US.summary(max(1, min(days, 31)), user if mine else None, SV.settings())
    s["budgets"] = chat_cfg().get("budgets") or {}
    s["spent_today"] = {"me": US.spent_today(user, SV.settings()), "all": US.spent_today(None, SV.settings())}
    return s


@router.get("/jobs/{job_id}")
def job(job_id: str, x_user_id: Optional[str] = Header(None)):
    try:
        return SV.job_status(job_id, current_user(x_user_id))
    except KeyError:
        raise HTTPException(404, "job not found")


@router.get("/rca/{case_id}/chart")
def rca_chart(case_id: str):
    p = SV.chart_path(case_id)
    if not p:
        raise HTTPException(404, "chart not available")
    return FileResponse(p, media_type="image/png")


# ── RCA feedback: the closed loop (what was the real cause, what fixed it) ───────────────────────────────
class FeedbackReq(BaseModel):
    verdict: str                                     # correct | partly | wrong | not_checked
    actual_cause: Optional[dict] = None              # {kind: likely|alternative|other|none, kb_cause_id, text}
    action_taken: Optional[str] = Field(None, max_length=1500)
    outcome: str = "unknown"                         # fixed | not_fixed | unknown
    downtime_min: Optional[int] = None
    false_alarm: bool = False
    report_useful: str = "not_seen"                  # yes | no | not_seen
    steps_useful: Optional[dict] = None              # {step number: true / false}
    comment: Optional[str] = Field(None, max_length=1500)


def _fb():
    from .feedback import FeedbackStore
    return FeedbackStore(SV.settings())


def _fb_card(case_id: str) -> dict:
    c = SV.CardStore(SV.settings()).get(case_id)
    if not c:
        raise HTTPException(404, "no RCA card with this id")
    return c


@router.get("/rca/{case_id}/feedback")
def rca_feedback_get(case_id: str, x_user_id: Optional[str] = Header(None)):
    """My latest feedback on this card + the counts of all reports for the same use case (the loop, shown on the card)."""
    c = _fb_card(case_id)
    st, user = _fb(), current_user(x_user_id)
    code = (c.get("usecase") or {}).get("code")
    return {"mine": st.mine(case_id, user), "this_card": st.summary(rows=[r for r in st.all_latest() if r["case_id"] == case_id]),
            "usecase": code, "usecase_summary": st.summary(usecase=code) if code else None}


@router.post("/rca/{case_id}/feedback")
def rca_feedback_post(case_id: str, req: FeedbackReq, x_user_id: Optional[str] = Header(None), x_user_role: Optional[str] = Header(None)):
    c = _fb_card(case_id)
    user, role = current_user(x_user_id), current_role(x_user_role)
    st = _fb()
    try:
        rec = st.add(c, user, role, req.model_dump())
    except ValueError as e:
        raise HTTPException(400, str(e))
    code = (c.get("usecase") or {}).get("code")
    return {"saved": True, "mine": rec, "usecase": code, "usecase_summary": st.summary(usecase=code) if code else None,
            "note": "Thank you. The next diagnosis of this use case will see what you reported; the knowledge base owner reviews it before anything is added to the KB."}


@router.get("/feedback/summary")
def feedback_summary(usecase: Optional[str] = None, x_user_role: Optional[str] = Header(None)):
    """Counts per use case for the KB owner (roles that can approve)."""
    if not _perm(current_role(x_user_role), "approve"):
        raise HTTPException(403, "Only a role that can approve requests may see the feedback summary.")
    st = _fb()
    rows = st.all_latest()
    codes = sorted({r.get("usecase") for r in rows if r.get("usecase")})
    return {"usecases": {k: st.summary(usecase=k, rows=rows) for k in codes if not usecase or k == usecase}}


@router.get("/feedback/export")
def feedback_export(x_user_role: Optional[str] = Header(None)):
    """CSV of all feedback for the KB owner: what to review before changing a knowledge base (roles that can approve)."""
    from fastapi.responses import Response
    if not _perm(current_role(x_user_role), "approve"):
        raise HTTPException(403, "Only a role that can approve requests may export the feedback.")
    return Response(_fb().export_csv(), media_type="text/csv",
                    headers={"Content-Disposition": "attachment; filename=rca_feedback.csv"})


class ReportReq(BaseModel):
    inferenceids: list[int] = Field(min_length=1, max_length=60)
    title: str = "Diagnostics report"
    # False (default): the report uses the RCA cards that exist; nothing is sent to Opus.
    # True: alarms without a card are diagnosed first (Opus 5.5, max 10 new per report). Set only after the user confirms.
    diagnose_missing: bool = False


@router.post("/report")
def report(req: ReportReq, x_user_id: Optional[str] = Header(None)):
    user = current_user(x_user_id)
    have = [i for i in req.inferenceids if SV.card_for(i)]
    if not have and not req.diagnose_missing:
        raise HTTPException(400, "None of these alarms has an RCA card yet. A report is built from RCA cards: diagnose the alarms first, "
                                 "or confirm \"diagnose the missing alarms\" (Opus 5.5, about $0.10 each).")
    _budget(user)
    try:
        lim = chat().store.reserve_report_machines(user, list(SV.machines_for(req.inferenceids).values()))
    except LimitError as e:
        raise HTTPException(429, str(e))
    return {**SV.submit_report(user, req.inferenceids, req.title, max_new=10 if req.diagnose_missing else 0),
            "limit": lim, "with_card": len(have), "without_card": len(req.inferenceids) - len(have)}


@router.get("/parameters/{equipment_id}")
def parameters(equipment_id: str, case_id: Optional[str] = None):
    """Parameter selectors of the RCA screen: the signals the alarm's model reads first, then signals that have readings in
    S3, then the rest. has_data = the name matches a column / tag the machine records in S3 (newest file). Signals that S3
    records but the Parameter Master lacks are added (source "s3")."""
    import masters_context as mc
    from .params_data import _match_col
    eq_id = equipment_id.strip().upper()
    rows = mc._by_equipment("parameter").get(eq_id, [])
    eq = next((r for r in mc._read_csv("equipment") if (r.get("equipment_id") or "").upper() == eq_id), None) or {}
    machine = eq.get("equipment_name") or ""
    cols = _s3_signals(eq) if eq else []
    used = set()
    first = []
    if case_id:
        c = SV.CardStore(SV.settings()).get(case_id) or {}
        code = (c.get("usecase") or {}).get("code") or ""
        first = [r.get("parameter_name") for r in mc._match_params(equipment_id, mc._usecase_signals(code), 15)]
    out = []
    for r in rows:
        c = _match_col(cols, r.get("parameter_name") or "", machine) if cols else None
        if c:
            used.add(c)
        out.append({"name": r.get("parameter_name"), "display_name": r.get("display_name"), "uom": r.get("uom"),
                    "model_signal": r.get("parameter_name") in first, "has_data": bool(c) if cols else None, "source": "master"})
    names = {x["name"] for x in out}
    for c in cols:
        if c not in used and c not in names:
            out.append({"name": c, "display_name": _pretty(c, machine), "uom": "", "model_signal": False, "has_data": True, "source": "s3"})
    out.sort(key=lambda x: (not x["model_signal"], x["has_data"] is False, x["display_name"] or ""))
    return {"rows": out[:400], "s3_checked": bool(cols),
            "with_data": sum(1 for x in out if x["has_data"]), "total": len(out)}


class TrendReq(BaseModel):
    params: list[str] = Field(min_length=1, max_length=4)
    from_utc: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$")
    to_utc: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$")


def _s3_signals(eq: dict) -> list[str]:
    """Signal names the machine records in S3 (newest file header + per-tag folders); [] if S3 cannot be read."""
    from .params_data import _s3, available_columns
    try:
        return available_columns(_s3(SV.settings()), eq, SV.settings())
    except Exception as e:                            # S3 down / login expired: the Parameter Master list still works
        logger.warning("S3 signal list for %s: %s", eq.get("equipment_name"), e)
        return []


def _pretty(col: str, machine: str) -> str:
    """NCA_GL3_X_AXIS_POSITION -> X AXIS POSITION (S3 names that are not in the Parameter Master)."""
    import re
    c = re.sub(rf"^{re.escape(machine)}[_ ]?", "", col, flags=re.I) if machine else col
    return re.sub(r"[_]+", " ", c).strip() or col


def _s3_error(e: Exception) -> str:
    """Plain message for a failed raw-data read: a network / proxy drop is not a data problem and a retry usually works."""
    n = type(e).__name__
    if any(k in n for k in ("Proxy", "Connect", "Timeout", "EndpointConnection")):
        return "The raw data could not be reached just now (office network or proxy hiccup, nothing is wrong with the data). Please press GENERATE again."
    return f"Parameter data unavailable: {n}: {str(e)[:200]}"


def _machine(equipment_id: str):
    import masters_context as mc
    eq_id = equipment_id.strip().upper()
    eq = next((r for r in mc._read_csv("equipment") if (r.get("equipment_id") or "").upper() == eq_id), None)
    if not eq:
        raise HTTPException(404, "machine not in the Equipment Master")
    known = {r.get("parameter_name"): r for r in mc._by_equipment("parameter").get(eq_id, [])}
    # signals recorded in S3 but missing from the Parameter Master can be plotted too (read-only, same files)
    for c in _s3_signals(eq):
        known.setdefault(c, {"parameter_name": c, "display_name": _pretty(c, eq.get("equipment_name") or ""), "uom": "", "source": "s3"})
    return eq_id, eq, known


def _trend_meta(out: dict, eq_id: str, known: dict, params: list[str]) -> dict:
    """Display names + Threshold Master limits for the "Current Threshold" line."""
    ths = SV.thresholds_for(eq_id)
    out["meta"] = {}
    for p in params:
        dn = (known.get(p) or {}).get("display_name") or p
        lim = []
        for t in ths:
            if (t.get("parameter") or "").strip().upper() == dn.strip().upper():
                try:
                    lim.append({"value": float(t["current_value"]), "alert_type": t.get("alert_type"), "element": t.get("element")})
                except (TypeError, ValueError):
                    pass
        out["meta"][p] = {"display_name": dn, "uom": (known.get(p) or {}).get("uom"), "thresholds": lim[:3]}
    return out


@router.post("/parameters/{equipment_id}/trend")
def parameter_trend(equipment_id: str, req: TrendReq):
    """GENERATE on the RCA screen: raw parameter readings from S3 (read-only), window up to 24 h."""
    from .params_data import MAX_SPAN_H, ParamDataError, trend
    eq_id, eq, known = _machine(equipment_id)
    bad = [p for p in req.params if p not in known]
    if bad:
        raise HTTPException(400, f"not a parameter of this machine: {bad}")
    try:
        out = trend(eq, req.params, req.from_utc.replace("T", " "), req.to_utc.replace("T", " "), SV.settings(), max_hours=MAX_SPAN_H)
    except ParamDataError as e:
        raise HTTPException(422, str(e))
    except Exception as e:
        raise HTTPException(503, _s3_error(e))
    return _trend_meta(out, eq_id, known, req.params)


class CycleReq(BaseModel):
    params: list[str] = Field(min_length=1, max_length=4)
    from_utc: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$")
    to_utc: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$")
    focus_utc: Optional[str] = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$")
    max_cycles: int = Field(20, ge=1, le=60)


@router.post("/parameters/{equipment_id}/cycles")
def parameter_cycles(equipment_id: str, req: CycleReq):
    """Cycle view: one trace per machine cycle (window up to 24 h)."""
    from .params_data import ParamDataError, cycles
    eq_id, eq, known = _machine(equipment_id)
    bad = [p for p in req.params if p not in known]
    if bad:
        raise HTTPException(400, f"not a parameter of this machine: {bad}")
    try:
        out = cycles(eq, req.params, req.from_utc.replace("T", " "), req.to_utc.replace("T", " "), SV.settings(),
                     focus_utc=(req.focus_utc or "").replace("T", " ") or None, max_cycles=req.max_cycles)
    except ParamDataError as e:
        raise HTTPException(422, str(e))
    except Exception as e:
        raise HTTPException(503, f"Cycle data unavailable: {type(e).__name__}: {str(e)[:200]}")
    return _trend_meta(out, eq_id, known, req.params)


class ExploreReq(TrendReq):
    focus_utc: Optional[str] = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$")
    max_cycles: int = Field(80, ge=1, le=120)


@router.post("/parameters/{equipment_id}/explore")
def parameter_explore(equipment_id: str, req: ExploreReq):
    """GENERATE: one read of the raw files -> time trend + machine cycles (window <= 48 h) for the Time, Cycles and X-Y views."""
    from .params_data import MAX_SPAN_H, ParamDataError, explore
    eq_id, eq, known = _machine(equipment_id)
    bad = [p for p in req.params if p not in known]
    if bad:
        raise HTTPException(400, f"not a parameter of this machine: {bad}")
    try:
        out = explore(eq, req.params, req.from_utc.replace("T", " "), req.to_utc.replace("T", " "), SV.settings(),
                      focus_utc=(req.focus_utc or "").replace("T", " ") or None, max_cycles=req.max_cycles, max_hours=MAX_SPAN_H)
    except ParamDataError as e:
        raise HTTPException(422, str(e))
    except Exception as e:
        raise HTTPException(503, _s3_error(e))
    return _trend_meta(out, eq_id, known, req.params)


class CustomTrendReq(BaseModel):
    inferenceid: int
    question: Optional[str] = Field(None, max_length=800)
    case_id: Optional[str] = Field(None, max_length=40)
    # the window currently chosen on the screen: used when the question names no time span
    default_hours_before: Optional[float] = Field(None, ge=0, le=720)
    default_hours_after: Optional[float] = Field(None, ge=0, le=720)
    selected: list[str] = Field(default_factory=list, max_length=4)       # the parameters chosen on the screen = context of the query


@router.post("/parameters/{equipment_id}/custom-trend")
def custom_trend(equipment_id: str, req: CustomTrendReq, x_user_id: Optional[str] = Header(None), x_user_role: Optional[str] = Header(None)):
    """Opus 5.5 picks parameters + window (up to 10 days before the alarm) and explains the trend.
    Only for roles where deep analysis runs at once (approval at user role level)."""
    user, role = current_user(x_user_id), current_role(x_user_role)
    if _perm(role, "deep_analysis") != "run":
        raise HTTPException(403, "The custom trend (Opus 5.5) needs a role with deep analysis.")
    _budget(user)
    eq_id, eq, known = _machine(equipment_id)
    ep = next((e for (_, rows) in list(SV._EP_CACHE.values()) for e in rows
               if str(e.get("inferenceid")).split(".")[0] == str(req.inferenceid)), None)
    c = SV.card_for(req.inferenceid)
    alarm = {"inferenceid": req.inferenceid,
             "alarmname": (ep or {}).get("alarmname") or ((c or {}).get("alarm") or {}).get("alarmname"),
             "start_utc": (ep or {}).get("anomalystarttimestamp") or ((c or {}).get("alarm") or {}).get("anomalystarttimestamp")}
    if not alarm["start_utc"]:
        raise HTTPException(400, "Alarm trigger time not known. Open the alarm from the list first.")
    plist = parameters(equipment_id, req.case_id or (c or {}).get("case_id"))["rows"]
    job = SV._new_job("custom_trend", user, {"inferenceid": req.inferenceid})

    def run():
        from . import usage as US
        from .chat import cfg as chat_cfg
        from .custom_trend import plan_and_run
        from .params_data import ParamDataError
        job["status"] = "running"
        US.bind(user=user, ref=f"trend:{req.inferenceid}", feature="custom_trend")
        try:
            out = plan_and_run(eq, plist, alarm, req.question or "", user, chat_cfg().get("budgets") or {}, SV.settings(),
                               progress=lambda m: job.__setitem__("progress", m),
                               defaults=(req.default_hours_before, req.default_hours_after), selected=req.selected)
            job["result"] = _trend_meta(out, eq_id, known, out["custom"]["spec"]["params"])
            job["status"] = "done"
        except (ParamDataError, LimitError) as e:
            job["status"], job["error"] = "failed", str(e)
        except Exception as e:
            job["status"], job["error"] = "failed", f"{type(e).__name__}: {str(e)[:300]}"
    SV._POOL.submit(run)
    return {"status": "queued", "job_id": job["id"], "model": "Claude Opus 5.5"}

@router.get("/lifecycle/{equipment_id}")
def lifecycle(equipment_id: str, case_id: Optional[str] = None):
    """Spare parts / life-cycle items for the RCA panel (Life Cycle Master); empty -> 'not in data'."""
    import masters_context as mc
    subs = []
    if case_id:
        from kb_manager import get_manifest
        c = SV.CardStore(SV.settings()).get(case_id) or {}
        subs = get_manifest().usecase_meta((c.get("usecase") or {}).get("code") or "").get("subsystems", [])
    m = mc.for_alarm(equipment_id, "", subs)
    return {"available": bool(mc._read_csv("lifecycle")),
            "rows": [{"family": r.get("component_family_name"), "component": r.get("component_name"),
                      "item_code": r.get("item_code")} for r in m.get("lifecycle") or []]}


@router.get("/thresholds/{equipment_id}")
def thresholds(equipment_id: str, element: Optional[str] = None):
    return {"rows": SV.thresholds_for(equipment_id, element)}


class ThresholdChange(BaseModel):
    equipment_id: str
    parameter: str
    current_value: Optional[float] = None
    new_value: float
    reason: Optional[str] = None


@router.post("/threshold-change-request")
def threshold_change(req: ThresholdChange, x_user_id: Optional[str] = Header(None), x_user_role: Optional[str] = Header(None)):
    # Approval comes from the user role. Nothing is written to the Threshold Master by this app, even when approved:
    # U5 hands the approved request to the platform (APPROVAL_SQS_QUEUE, same flow as Master File Approval).
    user, role = current_user(x_user_id), current_role(x_user_role)
    A = _approvals()
    r = A.create("threshold_change", user, req.model_dump(),
                 f"Threshold change {req.parameter} on {req.equipment_id}: {req.current_value} -> {req.new_value}")
    if r["status"] == "pending" and _perm(role, "threshold_change") == "approved":
        r = A.approve_by_role(r["id"], role)
        r = A.update(r["id"], run_status="waiting_platform",
                     result={"note": "Approved by your role. The Threshold Master write is done by the platform (phase U5); this app changed nothing."})
        return {"status": r["status"], "approval": r,
                "note": f"Approved by your role ({role}). The Threshold Master is updated by the platform (phase U5); nothing was changed here."}
    return {"status": r["status"], "approval": r,
            "note": "Sent to the approval inbox. The Threshold Master changes only after approval (platform phase U5)."}


# ── Roles and approvals (deep analysis on demand, threshold changes) ──────────
_APPR = {"a": None}


def _approvals():
    if _APPR["a"] is None:
        from .approvals import Approvals
        _APPR["a"] = Approvals(SV.settings())
    return _APPR["a"]


def _roles() -> dict:
    from .chat import cfg as chat_cfg
    return chat_cfg().get("roles") or {}


def current_role(x_user_role: Optional[str]) -> str:
    """Local / trial: header (testing) -> env RCA_LOCAL_ROLE -> roles.local_default. P2: platform RBAC role from the token."""
    import os
    R = _roles()
    for cand in ((x_user_role or "").strip().lower(), os.getenv("RCA_LOCAL_ROLE", "").strip().lower(), R.get("local_default", "")):
        if cand == "approver":                      # old local alias
            cand = "diagnostics_approved"
        if cand and isinstance(R.get(cand), dict):
            return cand
    return "diagnostics_viewer"


def _perm(role: str, what: str):
    return (_roles().get(role) or {}).get(what)


def _start_deep(rid: str):
    A = _approvals()
    r = A.update(rid, run_status="queued")

    def run():
        try:
            A.update(rid, run_status="running")
            msg = chat().run_deep_analysis(r)
            A.update(rid, run_status="done", result={k: msg.get(k) for k in ("text", "model", "check", "seconds", "usage")})
        except Exception as e:
            A.update(rid, run_status="failed", result={"error": f"{type(e).__name__}: {str(e)[:300]}"})
    SV._POOL.submit(run)
    return A.get(rid)


@router.get("/me")
def me(x_user_id: Optional[str] = Header(None), x_user_role: Optional[str] = Header(None)):
    role = current_role(x_user_role)
    return {"user": current_user(x_user_id), "role": role, "permissions": _roles().get(role) or {}}


class DeepReq(BaseModel):
    inferenceid: int
    session_id: Optional[str] = Field(None, max_length=32)
    question: Optional[str] = Field(None, max_length=1000)
    context: Optional[dict] = None


@router.post("/deep-analysis-request")
def deep_request(req: DeepReq, x_user_id: Optional[str] = Header(None), x_user_role: Optional[str] = Header(None)):
    user, role = current_user(x_user_id), current_role(x_user_role)
    perm = _perm(role, "deep_analysis")
    if perm not in ("run", "request"):
        raise HTTPException(403, "Your role cannot start a deep analysis.")
    _budget(user)
    c = SV.card_for(req.inferenceid)
    title = f"Deep analysis (Opus 5.5) of alarm {req.inferenceid}" + (f" {c['alarm'].get('alarmname')} on {c['alarm'].get('equipment_name')}" if c else "")
    ctx = {k: v for k, v in (req.context or {}).items() if k in ("shop_id", "machine", "equipment_id", "alarmname", "inferenceid")}
    ctx["inferenceid"] = req.inferenceid
    A = _approvals()
    r = A.create("deep_analysis", user, {"inferenceid": req.inferenceid, "session_id": req.session_id,
                                         "question": req.question, "context": ctx}, title)
    if r["status"] == "pending" and perm == "run":
        A.approve_by_role(r["id"], role)
        r = _start_deep(r["id"])
        return {"approval": r, "note": f"Approved by your role ({role}). Running on Claude Opus 5.5 now; the answer appears in your chat."}
    return {"approval": r, "note": "Sent for approval. The deep analysis runs on Claude Opus 5.5 after it is approved."}


@router.get("/approvals")
def approvals(status: Optional[str] = None, x_user_id: Optional[str] = Header(None), x_user_role: Optional[str] = Header(None)):
    user, can = current_user(x_user_id), bool(_perm(current_role(x_user_role), "approve"))
    rows = _approvals().list(None if can else user, status)
    return {"approver": can, "rows": rows[:100]}


@router.get("/approvals/{rid}")
def approval(rid: str, x_user_id: Optional[str] = Header(None), x_user_role: Optional[str] = Header(None)):
    try:
        r = _approvals().get(rid)
    except KeyError:
        raise HTTPException(404, "not found")
    if r["requested_by"] != current_user(x_user_id) and not _perm(current_role(x_user_role), "approve"):
        raise HTTPException(404, "not found")
    return r


class Decision(BaseModel):
    approve: bool
    note: str = Field("", max_length=500)


@router.post("/approvals/{rid}/decision")
def decide(rid: str, d: Decision, x_user_id: Optional[str] = Header(None), x_user_role: Optional[str] = Header(None)):
    """For requests from roles without approval rights (diagnostics_viewer)."""
    from .approvals import ApprovalError
    if not _perm(current_role(x_user_role), "approve"):
        raise HTTPException(403, "Only an approved role can decide.")
    A = _approvals()
    try:
        r = A.decide(rid, current_user(x_user_id), d.approve, d.note)
    except KeyError:
        raise HTTPException(404, "not found")
    except ApprovalError as e:
        raise HTTPException(409, str(e))
    if r["status"] == "approved" and r["kind"] == "deep_analysis":
        _start_deep(rid)
    if r["status"] == "approved" and r["kind"] == "threshold_change":
        A.update(rid, run_status="waiting_platform",
                 result={"note": "Approved. The Threshold Master write is done by the platform (phase U5); this app changed nothing."})
    return A.get(rid)

# ── Chat ────────────────────────────────────────────────────────────────────
class NewChat(BaseModel):
    context: Optional[dict] = None


class ChatMsg(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    context: Optional[dict] = None


@router.get("/chat/config")
def chat_config(x_user_id: Optional[str] = Header(None)):
    c = chat()
    return {**c.config(), "usage_today": c.store.usage(current_user(x_user_id))}


@router.get("/chat/sessions")
def chat_sessions(x_user_id: Optional[str] = Header(None)):
    return {"sessions": chat().store.list_sessions(current_user(x_user_id))}


@router.post("/chat/sessions")
def chat_new(req: NewChat, x_user_id: Optional[str] = Header(None)):
    try:
        d = chat().store.create(current_user(x_user_id), req.context)
        return {k: d[k] for k in ("id", "title", "created", "context")}
    except LimitError as e:
        raise HTTPException(429, str(e))


@router.get("/chat/sessions/{sid}")
def chat_get(sid: str, x_user_id: Optional[str] = Header(None)):
    try:
        d = chat().store.get(current_user(x_user_id), sid)
        return {k: d[k] for k in ("id", "title", "created", "context", "messages")}
    except KeyError as e:
        raise HTTPException(404, str(e))


@router.delete("/chat/sessions/{sid}")
def chat_delete(sid: str, x_user_id: Optional[str] = Header(None)):
    try:
        chat().store.delete(current_user(x_user_id), sid)
        return {"deleted": sid}
    except KeyError as e:
        raise HTTPException(404, str(e))


@router.post("/chat/sessions/{sid}/messages")
def chat_send(sid: str, req: ChatMsg, x_user_id: Optional[str] = Header(None)):
    try:
        return chat().send(current_user(x_user_id), sid, req.text, req.context)
    except LimitError as e:
        raise HTTPException(429, str(e))
    except KeyError as e:
        raise HTTPException(404, str(e))
