import React from "react";
import { PCOLORS, ist } from "./TrendChart.jsx";

// "After the alarm" value check (value realization): how the machine ran BEFORE and AFTER the alarm trigger in the
// loaded window. Machine-state hours and parameter readings are computed by the server from every reading (not from
// the chart slots). This compares two periods; it does not prove that the maintenance action fixed the cause.
const STATES = ["Running", "Idle", "Breakdown", "Disconnected"];
const COLOR = { Running: "#15803d", Idle: "#a16207", Breakdown: "#b91c1c", Disconnected: "#64748b" };
const utc = (s) => (s ? Date.parse(String(s).replace(" ", "T") + "Z") : null);
const num = (v) => (v == null ? "-" : Math.abs(v) >= 1000 ? Math.round(v).toLocaleString() : +Number(v).toFixed(2));
const days = (h) => (h >= 48 ? `${+(h / 24).toFixed(1)} days` : `${+h.toFixed(1)} h`);

export default function ValueCheck({ split, label, sel, wantAfterH, lastUtc }) {
  const f = utc(split.focus_utc), b = split.before || {}, a = split.after || {};
  const bH = b.from_utc ? (utc(b.to_utc) - utc(b.from_utc)) / 3600e3 : 0;
  const aH = a.from_utc ? (utc(a.to_utc) - f) / 3600e3 : 0;
  const shortBy = wantAfterH - aH;
  const sumH = (s) => Object.values(s.state_hours || {}).reduce((x, y) => x + y, 0);
  const hasStates = sumH(b) > 0 || sumH(a) > 0;
  const params = sel.filter((p) => p && (b.params?.[p] || a.params?.[p]));
  const ch = (x, y) => (x == null || y == null ? null : y - x);
  const pct = (x, y) => (x == null || y == null || Math.abs(x) < 1e-9 ? null : (100 * (y - x)) / Math.abs(x));
  return (
    <div className="valuecheck">
      <div className="vc-head"><b>After the alarm: value check</b>
        <span className="muted small">alarm trigger {ist(f)} IST</span></div>
      {!a.from_utc ? (
        <div className="warn small">No readings after the alarm yet{lastUtc ? ` (latest reading ${ist(utc(lastUtc))} IST)` : ""}.</div>
      ) : (
        <div className="small">Readings after the alarm: <b>{days(aH)}</b>{wantAfterH ? ` of the ${days(wantAfterH)} asked for` : ""}, up to {ist(utc(a.to_utc))} IST
          {shortBy > 2 && <span className="warn"> · no newer data recorded yet, so the check ends at the latest reading</span>}
          {bH > 0 && <span className="muted"> · compared with {days(bH)} before the alarm</span>}</div>
      )}
      <div className="vc-grid">
        {hasStates ? (
          <table className="vc-table">
            <thead><tr><th>Machine state</th><th>Before</th><th>After</th><th>Change in share</th></tr></thead>
            <tbody>{STATES.filter((s) => (b.state_hours?.[s] || 0) + (a.state_hours?.[s] || 0) > 0).map((s) => {
              const d = ch(b.state_share?.[s] ?? 0, a.state_share?.[s] ?? 0);
              const good = s === "Running" ? d > 0 : s === "Breakdown" ? d < 0 : null;
              return (
                <tr key={s}><td><i className="dotc" style={{ background: COLOR[s] }} />{s}</td>
                  <td>{num(b.state_hours?.[s] || 0)} h <span className="muted">({num(b.state_share?.[s] || 0)} %)</span></td>
                  <td>{num(a.state_hours?.[s] || 0)} h <span className="muted">({num(a.state_share?.[s] || 0)} %)</span></td>
                  <td className={good == null || Math.abs(d) < 0.5 ? "" : good ? "up" : "down"}>{d == null ? "-" : `${d > 0 ? "+" : ""}${num(d)} points`}</td></tr>
              );
            })}</tbody>
          </table>
        ) : <div className="muted small">This machine's files have no machine-state column, so no state hours.</div>}
        {params.length > 0 && (
          <table className="vc-table">
            <thead><tr><th>Parameter (mean, min to max)</th><th>Before</th><th>After</th><th>Change of mean</th></tr></thead>
            <tbody>{params.map((p) => {
              const x = b.params?.[p], y = a.params?.[p], c = pct(x?.mean, y?.mean);
              return (
                <tr key={p}><td><i className="dotc" style={{ background: PCOLORS[sel.indexOf(p)] }} />{label(p)}</td>
                  <td>{x ? <>{num(x.mean)} <span className="muted">({num(x.min)} to {num(x.max)})</span></> : <span className="muted">no readings</span>}</td>
                  <td>{y ? <>{num(y.mean)} <span className="muted">({num(y.min)} to {num(y.max)})</span></> : <span className="muted">no readings</span>}</td>
                  <td>{c == null ? "-" : `${c > 0 ? "+" : ""}${num(c)} %`}</td></tr>
              );
            })}</tbody>
          </table>
        )}
      </div>
      <div className="muted small">From every raw reading of the window. Green or red only marks more running or less breakdown time; it does not prove that the maintenance action fixed the cause.</div>
    </div>
  );
}
