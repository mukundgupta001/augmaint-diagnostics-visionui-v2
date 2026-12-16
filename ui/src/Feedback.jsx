import React, { useEffect, useMemo, useState } from "react";
import { api } from "./api.js";

// Closed loop (user feedback 2026-12-16): after the engineer has read the RCA / report and checked the machine, this block
// takes the outcome: was the likely cause right, what was the real cause, what was done, did it fix the problem.
// The answers are kept per alarm, shown as counts on the card, handed to the next diagnosis of the same use case as
// evidence "technicians reported ...", and exported for the KB owner. Nothing here changes a KB, a master or a threshold.
const VERDICTS = [["correct", "Yes, right"], ["partly", "Partly"], ["wrong", "No, wrong"], ["not_checked", "Not checked yet"]];
const OUTCOMES = [["fixed", "Fixed it"], ["not_fixed", "Did not fix it"], ["unknown", "Don't know yet"]];
const USEFUL = [["yes", "Useful"], ["no", "Not useful"], ["not_seen", "Did not open it"]];

function Seg({ value, onChange, options, label }) {
  return (
    <div className="seg fbseg" role="radiogroup" aria-label={label}>
      {options.map(([k, l]) => <button key={k} type="button" role="radio" aria-checked={value === k} className={value === k ? "on" : ""} onClick={() => onChange(k)}>{l}</button>)}
    </div>
  );
}

export default function Feedback({ card, hasReport }) {
  const caseId = card?.case_id;
  const r = card?.rca || {};
  const causes = useMemo(() => {
    const out = [];
    const lc = r.likely_cause || {};
    const likely = lc.cause || r.failure_mode || r.what_went_wrong;
    if (likely) out.push({ key: "likely", kind: "likely", kb_cause_id: lc.kb_cause_id ?? null, text: String(likely).slice(0, 160), label: `The AI's likely cause: ${String(likely).slice(0, 110)}` });
    (r.alternative_causes || []).forEach((a, i) => out.push({ key: `alt${i}`, kind: "alternative", kb_cause_id: a.kb_cause_id ?? null, text: String(a.cause || "").slice(0, 160), label: `Other listed cause: ${String(a.cause || "").slice(0, 110)}` }));
    out.push({ key: "other", kind: "other", kb_cause_id: null, text: "", label: "Something else (describe it)" });
    return out;
  }, [card?.case_id]);
  const steps = (r.what_to_do_now || []).slice(0, 8);
  const blank = { verdict: "", cause: "likely", other: "", action: "", outcome: "unknown", downtime: "", falseAlarm: false, useful: "not_seen", stepOk: {}, comment: "" };
  const [f, setF] = useState(blank);
  const [state, setState] = useState({ loading: true, saved: null, sum: null, err: "", busy: false, note: "", editing: false });
  const set = (p) => setF((x) => ({ ...x, ...p }));

  const fromRecord = (m) => {
    const ac = m.actual_cause || {};
    const hit = causes.find((c) => c.kind === ac.kind && (c.kb_cause_id ?? null) === (ac.kb_cause_id ?? null) && (c.kind === "other" || c.text === ac.text)) || causes.find((c) => c.kind === ac.kind);
    return { verdict: m.verdict, cause: hit?.key || "likely", other: ac.kind === "other" ? ac.text || "" : "", action: m.action_taken || "", outcome: m.outcome || "unknown",
      downtime: m.downtime_min ?? "", falseAlarm: !!m.false_alarm, useful: m.report_useful || "not_seen", stepOk: m.steps_useful || {}, comment: m.comment || "" };
  };
  useEffect(() => {
    if (!caseId) return undefined;
    let dead = false;
    setF(blank); setState({ loading: true, saved: null, sum: null, err: "", busy: false, note: "", editing: false });
    api.feedback(caseId).then((d) => {
      if (dead) return;
      if (d.mine) setF(fromRecord(d.mine));
      setState((s) => ({ ...s, loading: false, saved: d.mine || null, sum: d.usecase_summary }));
    }).catch((e) => !dead && setState((s) => ({ ...s, loading: false, err: e.message })));
    return () => { dead = true; };
  }, [caseId]);

  if (!card) return null;
  const sel = causes.find((c) => c.key === f.cause) || causes[0];
  const checked = f.verdict && f.verdict !== "not_checked";
  const needOther = checked && sel?.kind === "other" && !f.other.trim();
  const canSend = !!f.verdict && !needOther && !state.busy;
  const locked = state.saved && !state.editing;

  async function send() {
    setState((s) => ({ ...s, busy: true, err: "", note: "" }));
    const kind = !checked ? "none" : sel.kind;
    try {
      const d = await api.sendFeedback(caseId, {
        verdict: f.verdict,
        actual_cause: { kind, kb_cause_id: checked && sel.kind !== "other" ? sel.kb_cause_id : null, text: checked ? (sel.kind === "other" ? f.other : sel.text) : "" },
        action_taken: f.action, outcome: f.outcome, downtime_min: f.downtime === "" ? null : Number(f.downtime), false_alarm: f.falseAlarm,
        report_useful: f.useful, steps_useful: f.stepOk, comment: f.comment });
      setState((s) => ({ ...s, busy: false, saved: d.mine, sum: d.usecase_summary, editing: false, note: d.note }));
    } catch (e) { setState((s) => ({ ...s, busy: false, err: e.message })); }
  }

  const sm = state.sum;
  return (
    <div className={`fbk ${locked ? "done" : ""}`} data-testid="rca-feedback">
      <div className="fbk-head">
        <b>Close the loop: feedback on this RCA</b>
        {state.saved ? <span className="fbk-chip ok">Sent by you</span> : <span className="fbk-chip">Not sent yet</span>}
      </div>
      <div className="muted small">{hasReport ? "You have a report for this alarm. " : ""}After you check the machine, tell us what you found. The next diagnosis of this
        use case learns from it, and the KB owner reviews it before anything changes in the knowledge base.</div>
      {sm && sm.reports > 0 && (
        <div className="fbk-sum small" title="Latest report of every engineer, all alarms of this use case">
          Technicians on this alarm type: <b>{sm.reports}</b> report(s){sm.correct_pct != null && <> · cause judged right in <b>{sm.correct_pct}%</b></>}
          {sm.fixed > 0 && <> · fixed in <b>{sm.fixed}</b></>}{sm.causes?.[0] && <> · most found: <b>{sm.causes[0].label.slice(0, 70)}</b> ({sm.causes[0].n})</>}
        </div>
      )}
      {state.loading ? <div className="muted small">Loading...</div> : locked ? (
        <div className="fbk-done">
          <div>You said: <b>{VERDICTS.find(([k]) => k === state.saved.verdict)?.[1]}</b>{state.saved.actual_cause?.text ? <> · cause: <b>{state.saved.actual_cause.text.slice(0, 90)}</b></> : null}
            {state.saved.outcome !== "unknown" && <> · <b>{OUTCOMES.find(([k]) => k === state.saved.outcome)?.[1]}</b></>}</div>
          {state.note && <div className="fbk-note">{state.note}</div>}
          {state.saved.personal_data_masked && <div className="muted small">E-mail addresses and phone numbers in your text were removed.</div>}
          <button type="button" className="btn sm" onClick={() => setState((s) => ({ ...s, editing: true, note: "" }))}>Change my feedback</button>
        </div>
      ) : (
        <div className="fbk-form">
          <div className="fbk-q">1. Was the likely cause right?</div>
          <Seg value={f.verdict} onChange={(v) => set({ verdict: v })} options={VERDICTS} label="Was the likely cause right" />
          {checked && (
            <>
              <div className="fbk-q">2. What was the actual cause?</div>
              <select aria-label="Actual cause" value={f.cause} onChange={(e) => set({ cause: e.target.value })}>
                {causes.map((c) => <option key={c.key} value={c.key}>{c.label}</option>)}
              </select>
              {sel?.kind === "other" && <input aria-label="Describe the actual cause" maxLength={300} placeholder="What did you find? (no names or phone numbers)" value={f.other} onChange={(e) => set({ other: e.target.value })} />}
            </>
          )}
          <div className="fbk-q">{checked ? "3" : "2"}. What did you do?</div>
          <textarea aria-label="What did you do" rows={2} maxLength={1500} placeholder="Check done, part changed, setting corrected..." value={f.action} onChange={(e) => set({ action: e.target.value })} />
          <div className="fbk-q">Did it fix the problem?</div>
          <Seg value={f.outcome} onChange={(v) => set({ outcome: v })} options={OUTCOMES} label="Did it fix the problem" />
          <div className="fbk-row">
            <label className="fld sm">Downtime (min) <input aria-label="Downtime in minutes" type="number" min="0" max="43200" value={f.downtime} onChange={(e) => set({ downtime: e.target.value })} /></label>
            <label className="fld sm chk"><input aria-label="False alarm" type="checkbox" checked={f.falseAlarm} onChange={(e) => set({ falseAlarm: e.target.checked })} /> It was a false alarm</label>
          </div>
          {steps.length > 0 && (
            <details className="fbk-steps"><summary>Which immediate actions helped? (optional)</summary>
              {steps.map((s) => (
                <label key={s.step} className="fld sm chk"><input type="checkbox" aria-label={`Action ${s.step} helped`} checked={!!f.stepOk[s.step]} onChange={(e) => set({ stepOk: { ...f.stepOk, [s.step]: e.target.checked } })} />
                  {s.step}. {String(s.action).slice(0, 90)}</label>
              ))}
            </details>
          )}
          <div className="fbk-q">Was the report / RCA useful?</div>
          <Seg value={f.useful} onChange={(v) => set({ useful: v })} options={USEFUL} label="Was the report useful" />
          <textarea aria-label="Comment" rows={2} maxLength={1500} placeholder="Anything else for the KB owner? (no names or phone numbers)" value={f.comment} onChange={(e) => set({ comment: e.target.value })} />
          {state.err && <div className="err small" role="alert">{state.err}</div>}
          <div className="fbk-actions">
            <button type="button" className="btn primary" disabled={!canSend} onClick={send} title={!f.verdict ? "Answer question 1 first" : needOther ? "Describe the actual cause" : undefined}>
              {state.busy ? "Sending..." : "Send feedback"}</button>
            {state.editing && <button type="button" className="btn sm" onClick={() => { setF(fromRecord(state.saved)); setState((s) => ({ ...s, editing: false, err: "" })); }}>Cancel</button>}
          </div>
        </div>
      )}
    </div>
  );
}
