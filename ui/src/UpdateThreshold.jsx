import React, { useEffect, useState } from "react";
import { api } from "./api.js";

// Figma "Update Threshold" popup (step 7). The request goes to the approval inbox; the Threshold Master is written
// by the platform after approval (phase U5, same flow as Master File uploads). This app writes nothing.
export default function UpdateThreshold({ machine, alarm, onClose }) {
  const [rows, setRows] = useState([]);
  const [pick, setPick] = useState("");
  const [val, setVal] = useState("");
  const [msg, setMsg] = useState("");
  useEffect(() => { api.thresholds(machine.equipment_id).then((r) => setRows(r.rows)).catch((e) => setMsg(e.message)); }, [machine.equipment_id]);
  const cur = rows.find((r) => r.parameter === pick);

  async function submit() {
    setMsg("");
    if (!cur || val === "" || Number.isNaN(Number(val))) return setMsg("Pick a parameter and enter a number.");
    const r = await api.thresholdChange({ equipment_id: machine.equipment_id, parameter: cur.parameter,
      current_value: Number(cur.current_value), new_value: Number(val) }).catch((e) => ({ note: e.message }));
    setMsg(r.approval ? `${r.note} Request ${r.approval.id} (${r.approval.status}).` : r.note);
  }

  return (
    <div className="modal-bg" onClick={onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <div className="mh"><h3>Update Threshold</h3><span className="x" onClick={onClose}>✕</span></div>
        <div className="muted small">{alarm?.alarm_type} | {machine.machine} | {machine.line}</div>
        <select value={pick} onChange={(e) => { setPick(e.target.value); setVal(""); setMsg(""); }}>
          <option value="">Pick a parameter to update</option>
          {rows.map((r, i) => <option key={i} value={r.parameter}>{r.parameter} ({r.element})</option>)}
        </select>
        {cur && <>
          <h4>{cur.parameter}</h4>
          <label>Current Threshold Value{cur.alert_type ? ` (${cur.alert_type})` : ""}</label>
          <input readOnly value={cur.current_value ?? ""} />
          <label>New Threshold Value</label>
          <input placeholder="Enter Value" value={val} onChange={(e) => setVal(e.target.value)} />
          <p className="muted small">Note: this changes a THRESHOLD alarm rule only. It does not change analytical (ML) alarms.</p>
        </>}
        {msg && <div className="note">{msg}</div>}
        <div className="mf">
          <button className="btn" onClick={onClose}>Cancel</button>
          <button className="btn primary" onClick={submit} disabled={!cur}>Update Master</button>
        </div>
      </div>
    </div>
  );
}
