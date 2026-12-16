import React, { useEffect, useState } from "react";
import { api } from "./api.js";

// Local approval inbox (demo: open the screen with ?role=approver&user=lead1).
// Phase U5: the platform approval inbox replaces this (same flow as Master File Approval).
export default function Approvals({ onClose }) {
  const [rows, setRows] = useState([]);
  const [err, setErr] = useState("");
  const load = () => api.approvals().then((r) => setRows(r.rows)).catch((e) => setErr(e.message));
  useEffect(() => { load(); const t = setInterval(load, 5000); return () => clearInterval(t); }, []);

  async function decide(id, ok) {
    setErr("");
    try { await api.decide(id, ok, ok ? "approved in local inbox" : "rejected in local inbox"); load(); }
    catch (e) { setErr(e.message); }
  }
  const when = (t) => new Date(t * 1000).toLocaleString();
  return (
    <div className="modal-bg" onClick={onClose}>
      <div className="modal wide" onClick={(e) => e.stopPropagation()}>
        <div className="mh"><h3>Approval inbox</h3><span className="x" onClick={onClose}>✕</span></div>
        <div className="muted small">Deep analysis (Claude Opus 5.5) and threshold change requests. Approval is at user role level: requests from an approved role are approved at once (shown as role:...); requests from other roles wait here. The platform inbox replaces this in phase U5.</div>
        {err && <div className="err">{err}</div>}
        <table className="appr">
          <thead><tr><th>Request</th><th>By</th><th>When</th><th>Status</th><th /></tr></thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id}>
                <td><b>{r.kind === "deep_analysis" ? "Deep analysis" : "Threshold change"}</b><div className="muted small">{r.title}</div></td>
                <td>{r.requested_by}</td><td className="small">{when(r.created)}</td>
                <td><span className={`st st-${r.status}`}>{r.status}</span>{r.decided_by && <div className="muted small">{r.decided_by}</div>}{r.run_status && <div className="muted small">{r.run_status}</div>}</td>
                <td className="acts">{r.status === "pending" && <>
                  <button className="btn primary sm" onClick={() => decide(r.id, true)}>Approve</button>
                  <button className="btn sm" onClick={() => decide(r.id, false)}>Reject</button></>}</td>
              </tr>
            ))}
            {!rows.length && <tr><td colSpan={5} className="muted">No requests.</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  );
}
