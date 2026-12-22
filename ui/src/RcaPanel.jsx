import React, { useEffect, useState } from "react";
import { api, openChat, getMe, currentChat } from "./api.js";
import BotIcon from "./BotIcon.jsx";
import AuthImg from "./AuthImg.jsx";
import Feedback from "./Feedback.jsx";
import { istText, minutesText, sentence, splitCause, stepDetail, stepTitle } from "./cardText.js";

// Figma step 4 (normal: Anomaly Graph card + Immediate actions card) and step 5/6 (⇤ expands the panel). Expanded, the
// anomaly graph sits full width ABOVE the RCA text (user feedback 2026-12-16: side by side left too much free space and
// squeezed the graph); the RCA text then uses two columns when there is room.
export default function RcaPanel({ card, episode, equipmentId, alarm, machine, wide, onToggleWide, onDiagnose, busy, footer }) {
  const [parts, setParts] = useState(null);
  useEffect(() => {
    setParts(null);
    if (card) api.lifecycle(equipmentId, card.case_id).then(setParts).catch(() => setParts({ rows: [] }));
  }, [card?.case_id, equipmentId]);

  const head = (
    <div className="rca-title">
      <button type="button" className="exp" onClick={onToggleWide} title={wide ? "Shrink the RCA panel" : "Expand the RCA panel (graph on top, RCA below)"}
        aria-label={wide ? "Shrink the RCA panel" : "Expand the RCA panel"} aria-expanded={!!wide}>{wide ? "⇥" : "⇤"}</button><span>RCA</span>
      {card && <span className={`badge b-${(card.badge || "").replace(/\s/g, "")}`}>{card.badge}</span>}
      {card?.rca?.kb_status === "draft" && <span className="badge draft">Draft KB</span>}
      {card && <span className={`sev s-${card.rca?.severity}`}>{card.rca?.severity}</span>}
    </div>
  );

  if (!card) {
    return (
      <div className="rca-panel">
        {head}
        <div className="rca-box grow"><p className="muted">This alarm has no RCA card yet.</p>
          <button className="btn primary" disabled={busy || !episode?.inferenceid} onClick={() => onDiagnose(false)}>
            Diagnose (Claude Opus 5.5, about 1 minute)</button></div>
        <Agent episode={episode} alarm={alarm} machine={machine} />
        {footer}
      </div>
    );
  }
  const r = card.rca || {};
  const graph = (
    <div className={`rca-box graph ${wide ? "big" : ""}`}>
      {wide ? null : <h4>Anomaly Graph</h4>}
      {card.chart?.found ? <AuthImg className="anom" src={api.chartUrl(card.case_id)} path={`/api/v2/rca/${card.case_id}/chart`} alt="anomaly chart" />
        : <p className="muted">No chart for this alarm ({card.chart?.reason || "missing"}).</p>}
    </div>
  );
  const actions = <Actions r={r} card={card} parts={parts} full={wide} onDiagnose={onDiagnose} />;

  if (!wide) {
    return (
      <div className="rca-panel">
        {head}
        {graph}
        <div className="rca-box scroll">{actions}</div>
        <Agent episode={episode} alarm={alarm} machine={machine} compact />
        {footer}
        <Feedback card={card} hasReport={!!footer} />
      </div>
    );
  }
  return (
    <div className="rca-panel wide">
      {head}
      <h4 className="ag">Anomaly Graph</h4>
      {graph}
      <div className="rca-box scroll wide-text">{actions}</div>
      <Agent episode={episode} alarm={alarm} machine={machine} />
      {footer}
      <Feedback card={card} hasReport={!!footer} />
    </div>
  );
}

const FIRST = 4;                                                 // the short list: the first checks, in order

function Actions({ r, card, parts, full, onDiagnose }) {
  const lc = r.likely_cause || {};
  const [open, setOpen] = useState(false);
  const steps = r.what_to_do_now || [];
  const shown = open ? steps : steps.slice(0, FIRST);
  const total = steps.reduce((a, s) => a + (Number(s.time_minutes) || 0), 0);
  const cause = splitCause(lc.cause);
  const pm = r.preventive_maintenance || [];
  const noFreq = pm.some((p) => !p.frequency || /unknown/i.test(p.frequency));
  const draft = /draft/i.test(r.kb_source || "") || r.kb_status === "draft";
  const toggle = (e) => { if (!e.key || e.key === "Enter" || e.key === " ") { e.preventDefault?.(); setOpen(!open); } };
  return (
    <>
      {(r.what_happened || r.chart_explanation) && (
        <div className="about">
          {r.what_happened && <p><b>What happened.</b> {sentence(r.what_happened)}</p>}
          {r.chart_explanation && <p><b>In the picture.</b> {sentence(r.chart_explanation)}</p>}
        </div>
      )}

      <div className="sec-head">
        <h4>What to do now</h4>
        {steps.length > 0 && <span className="muted small">{steps.length} checks{total ? `, ${minutesText(total)} in all` : ""}</span>}
      </div>
      <ol className="plan">
        {shown.map((s, i) => (
          <li key={s.step ?? i}>
            <span className="no">{i + 1}</span>
            <div className="what">
              <div className="ttl">{stepTitle(s.action)}</div>
              {open && stepDetail(s.action) && <div className="det">{stepDetail(s.action)}</div>}
              {(s.tool || s.time_minutes) && <div className="meta">{[s.time_minutes ? `${s.time_minutes} min` : "", s.tool].filter(Boolean).join(" · ")}</div>}
            </div>
          </li>
        ))}
      </ol>
      {steps.length > FIRST || steps.some((s) => stepDetail(s.action)) ? (
        <button className="plan-toggle" onClick={toggle} onKeyDown={toggle} aria-expanded={open}>
          {open ? "Show the short list" : steps.length > FIRST ? `See all ${steps.length} checks with instructions` : "Show instructions"}
        </button>
      ) : null}

      {lc.cause && (
        <div className="likely">
          <div className="lbl">Most likely cause <span className="unv">not confirmed yet</span></div>
          <div className="cause">{cause.head}</div>
          {cause.why && <div className="why">{cause.why}</div>}
          {lc.how_to_verify && <div className="kv"><span>Confirm by</span>{lc.how_to_verify}</div>}
          {lc.how_to_fix && <div className="kv"><span>If confirmed</span>{lc.how_to_fix}</div>}
          {r.alternative_causes?.length > 0 && (
            <div className="kv"><span>Also possible</span>{r.alternative_causes.map((a) => splitCause(a.cause).head).join("; ")}</div>
          )}
        </div>
      )}

      {r.urgency_reasons?.length > 0 && <><h4>Why this urgency</h4><ul>{r.urgency_reasons.map((x, i) => <li key={i}>{x}</li>)}</ul></>}

      <h4>Preventive maintenance</h4>
      {pm.length ? <>
        <ul>{pm.map((p, i) => <li key={i}>{p.task}{p.frequency && !/unknown/i.test(p.frequency) ? ` (${p.frequency})` : ""}</li>)}</ul>
        {noFreq && <p className="muted small">How often: to be set by the maintenance engineer.</p>}</>
        : <p className="muted">No preventive tasks recorded for this alarm yet.</p>}

      <h4>Spare parts</h4>
      {parts == null ? <p className="muted">Loading…</p>
        : parts.rows.length ? <ul>{parts.rows.map((p, i) => <li key={i}>{p.component}{p.item_code ? ` (${p.item_code})` : ""}</li>)}</ul>
        : <p className="muted">No spare parts are linked to this machine yet.</p>}

      {(r.safety_reminders || []).length > 0 && <><h4>Safety first</h4><ul>{r.safety_reminders.map((s, i) => <li key={i}>{s}</li>)}</ul></>}

      <p className="muted small src-line">
        {draft ? "Based on the draft knowledge base (not yet reviewed by an engineer)" : "Based on the reviewed knowledge base"}
        {card.created_utc ? ` · diagnosed ${istText(card.created_utc)}` : ""}
        {" · "}<a onClick={() => onDiagnose(true)} className="link">Run the diagnosis again</a>
      </p>
    </>
  );
}

// Figma step 6: RCA chat agent + deep analysis on demand (approval first)
function Agent({ episode, alarm, machine, compact }) {
  const [req, setReq] = useState(null);
  const [err, setErr] = useState("");
  const [perm, setPerm] = useState(null);
  useEffect(() => { getMe().then((m) => setPerm(m.permissions?.deep_analysis || null)); }, []);
  const iid = episode?.inferenceid ? Math.round(Number(episode.inferenceid)) : null;
  useEffect(() => { setReq(null); setErr(""); }, [iid]);
  useEffect(() => {
    if (!req || ["rejected"].includes(req.status) || ["done", "failed"].includes(req.run_status)) return;
    const t = setInterval(() => api.approval(req.id).then(setReq).catch(() => {}), 5000);
    return () => clearInterval(t);
  }, [req?.id, req?.status, req?.run_status]);

  async function ask() {
    setErr("");
    try {
      // the answer is posted into a chat: the newest open one, a new one only if none is open
      const sid = await currentChat({ machine: machine?.machine, equipment_id: machine?.equipment_id, alarmname: alarm?.alarm_type, inferenceid: iid });
      const r = await api.deepRequest({ inferenceid: iid, session_id: sid,
        context: { machine: machine?.machine, equipment_id: machine?.equipment_id, alarmname: alarm?.alarm_type, inferenceid: iid } });
      setReq(r.approval);
    } catch (e) { setErr(e.message); }
  }
  const st = !req ? null : req.status === "pending" ? "Waiting for approval"
    : req.status === "rejected" ? `Rejected by ${req.decided_by}`
    : req.run_status === "done" ? "Deep analysis ready in the chat" : req.run_status === "failed" ? `Deep analysis failed: ${req.result?.error || ""}`
    : `${String(req.decided_by || "").startsWith("role:") ? "Approved by your role" : `Approved by ${req.decided_by}`}. Running on Claude Opus 5.5 (about 30 s)...`;
  return (
    <div className={`agent ${compact ? "compact" : ""}`}>
      <button className="btn agent-btn" onClick={() => openChat({})} disabled={!iid}><BotIcon size={20} /> Ask the RCA Agent</button>
      <button className="btn ghost" onClick={ask} disabled={!iid || !perm || (req && (req.status === "pending" || ["queued", "running"].includes(req.run_status)))}
        title={perm === "run" ? "Claude Opus 5.5 full 5 Why + 1 How with all data sources. Your role is approved, so it runs at once."
          : "Claude Opus 5.5 full 5 Why + 1 How with all data sources. Your role needs approval first."}>
        {perm === "run" ? "Deep analysis (Opus 5.5)" : "Deep analysis (needs approval)"}</button>
      {st && <div className={`deep-st st-${req.status}`}>{st}{req.run_status === "done" && <a className="link" onClick={() => openChat({ sid: req.payload?.session_id })}> · open</a>}</div>}
      {err && <div className="err small">{err}</div>}
    </div>
  );
}


