import React, { useEffect, useMemo, useRef, useState } from "react";
import { PieChart, Pie, Cell, ResponsiveContainer, Tooltip } from "recharts";
import { api, pollJob, fileClick } from "./api.js";
import RcaPanel from "./RcaPanel.jsx";
import UpdateThreshold from "./UpdateThreshold.jsx";
import Trend from "./Trend.jsx";
import Splitter, { useWidth } from "./Splitter.jsx";

export const SEV_COLOR = { CRITICAL: "#e11d2a", HIGH: "#f97316", MEDIUM: "#facc15", LOW: "#22c55e", "NOT DIAGNOSED": "#cbd5e1" };
// The inference scripts run once a day, so the filter works in days (user feedback 2026-12-15). Default = current day.
const RANGES = [
  ["current_day", "Current day"], ["last_day", "Last 24 hours"], ["last_7_days", "Last 7 days"], ["last_15_days", "Last 15 days"],
  ["last_30_days", "Last 30 days"], ["custom", "Custom range (max 30 days)"],
];
const MAX_RANGE_DAYS = 30;
const hm = (x) => { const [h, m] = x.split(":").map(Number); return h * 60 + m; };
// Start / end (ms, IST wall clock) of one shift of a production day, same rule as the server (service.shift_window)
function shiftWin(shifts, day, sh) {
  const names = Object.keys(shifts), [a, b] = shifts[sh].split("-"), dayStart = shifts[names[0]].split("-")[0];
  const base = Date.parse(`${day}T00:00:00Z`);
  const s = base + hm(a) * 60000 + (hm(a) < hm(dayStart) ? 86400000 : 0);
  let e = Math.floor(s / 86400000) * 86400000 + hm(b) * 60000;
  if (e <= s) e += 86400000;
  return [s, e];
}
const pad = (n) => String(n ?? 0).padStart(2, "0");
const today = () => new Date(Date.now() + 5.5 * 3600e3).toISOString().slice(0, 10);   // IST date
const ddmmyyyy = (d) => (d ? d.split("-").reverse().join("/") : "");
const cap = (s) => s[0] + s.slice(1).toLowerCase();

// Minimum widths of the RCA screen columns (px): the RCA panel, the expanded RCA panel, the trend side, the left column when expanded.
const RCA_MIN = 360, RCA_WIDE_MIN = 480, TREND_MIN = 560, LEFT_MIN = 300;

export default function SelfAnalysis({ shop, onContext }) {
  const [opts, setOpts] = useState({ lines: [], machines: [], shifts: { A: "06:00-15:30", B: "15:30-00:00", C: "00:00-06:00" } });
  const [f, setF] = useState({ time_range: "current_day", from_date: today(), from_shift: "A", to_date: today(), to_shift: "A",
    top_n: 6, include_closed: false, line: "", equipment_id: "" });
  const [view, setView] = useState("empty");      // empty | machines | alarms | rca
  const [wide, setWide] = useState(false);        // Figma step 5: RCA panel expanded
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");
  const [machines, setMachines] = useState(null);
  const [alarms, setAlarms] = useState(null);
  const [machine, setMachine] = useState(null);   // {equipment_id, machine, line}
  const [alarm, setAlarm] = useState(null);       // alarm-type row
  const [episode, setEpisode] = useState(null);
  const [card, setCard] = useState(null);
  const [report, setReport] = useState(null);
  const [showTh, setShowTh] = useState(false);
  const [range, setRange] = useState(null);       // from_utc / to_utc of the last run
  const [confirm, setConfirm] = useState(null);   // report confirmation {items, have, missing}
  // user-adjustable widths (drag the handles; saved in this browser)
  const [panelW, setPanelW, resetPanelW] = useWidth("rca_panel", 400, RCA_MIN, 1000);   // normal RCA: right panel
  const [leftW, setLeftW, resetLeftW] = useWidth("rca_left", 420, LEFT_MIN, 900);        // expanded RCA: left column
  // The widths are also limited by the space on screen, so neither side can be dragged below its minimum
  // (user feedback 2026-12-16: the RCA panel and its graph collapsed while dragging).
  const bodyRef = useRef(null);
  const [bodyW, setBodyW] = useState(0);
  useEffect(() => {
    const el = bodyRef.current;
    if (!el || typeof ResizeObserver === "undefined") return undefined;
    const ro = new ResizeObserver(([e]) => setBodyW(Math.round(e.contentRect.width)));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  const panelMax = Math.max(RCA_MIN, bodyW - 12 - TREND_MIN);
  const leftMax = Math.max(LEFT_MIN, bodyW - 12 - RCA_WIDE_MIN);
  const effPanelW = Math.min(panelW, panelMax), effLeftW = Math.min(leftW, leftMax);
  const stack = bodyW > 0 && bodyW < (wide ? LEFT_MIN + RCA_WIDE_MIN : TREND_MIN + RCA_MIN) + 12;   // too narrow: one column
  // Size class from the real width of the screen area (not the browser window: embedded in Augmaint the area is narrower,
  // and laptops at 125 / 150 % display scale have fewer CSS pixels). Compact spacing below 1300 px, smallest below 1000 px.
  const sizeCls = !bodyW ? "" : bodyW < 1000 ? "w-m w-s" : bodyW < 1300 ? "w-m" : "";

  useEffect(() => { api.filters(shop.id).then((o) => setOpts((x) => ({ ...x, ...o }))).catch((e) => setErr(e.message)); }, [shop.id]);
  const lineMachines = useMemo(() => opts.machines.filter((m) => !f.line || m.line === f.line), [opts, f.line]);
  const shifts = Object.keys(opts.shifts || {});
  const base = { shop_id: shop.id, time_range: f.time_range, top_n: f.top_n, include_closed: f.include_closed, line: f.line || null,
    ...(f.time_range === "custom" ? { from_date: f.from_date, from_shift: f.from_shift, to_date: f.to_date, to_shift: f.to_shift } : {}) };

  // Custom range check (same rule as the server): From before To, at most 30 days
  const rangeErr = useMemo(() => {
    if (f.time_range !== "custom" || !opts.shifts) return "";
    if (!f.from_date || !f.to_date) return "Pick the From and To dates.";
    try {
      const a = shiftWin(opts.shifts, f.from_date, f.from_shift)[0], b = shiftWin(opts.shifts, f.to_date, f.to_shift)[1];
      if (b <= a) return "To must be after From.";
      const days = (b - a) / 86400000;
      if (days > MAX_RANGE_DAYS) return `Custom range is limited to ${MAX_RANGE_DAYS} days (this one is ${days.toFixed(1)} days).`;
    } catch { return "Check the shifts."; }
    return "";
  }, [f.time_range, f.from_date, f.from_shift, f.to_date, f.to_shift, opts.shifts]);

  async function run() {
    if (rangeErr) return setErr(rangeErr);
    setErr(""); setReport(null); setWide(false);
    if (f.equipment_id) {
      const m = opts.machines.find((x) => x.equipment_id === f.equipment_id);
      return openMachine({ equipment_id: f.equipment_id, machine: m?.name, line: m?.line });
    }
    setBusy("Loading machines...");
    try { const r = await api.machines(base); setMachines(r); setRange(r); setView("machines"); onContext({}); }
    catch (e) { setErr(e.message); } finally { setBusy(""); }
  }

  async function openMachine(m) {
    setBusy(`Loading alarms of ${m.machine}...`); setErr(""); setMachine(m); setReport(null); setWide(false);
    setF((x) => ({ ...x, line: m.line || x.line, equipment_id: m.equipment_id }));
    try {
      const r = await api.alarms({ ...base, line: m.line || base.line, equipment_id: m.equipment_id });
      setAlarms(r); setRange(r); setView("alarms"); onContext({ machine: m.machine, equipment_id: m.equipment_id });
    } catch (e) { setErr(e.message); } finally { setBusy(""); }
  }

  async function openAlarm(a, ep) {
    const e = ep || a.episodes[0];
    setAlarm(a); setEpisode(e); setCard(null); setView("rca"); setReport(null);
    onContext({ machine: machine.machine, equipment_id: machine.equipment_id, alarmname: a.alarm_type, inferenceid: e?.inferenceid });
    if (e?.diagnosed) {
      const r = await api.rca(e.inferenceid).catch((x) => setErr(x.message));
      if (r?.card) setCard(r.card);
    }
  }

  async function diagnose(force = false) {
    setBusy("Diagnosing with Claude Opus 5.5 (about 1 minute)..."); setErr("");
    try {
      const r = await api.rca(episode.inferenceid, force);
      if (r.card) setCard(r.card);
      else {
        const j = await pollJob(r.job_id);
        if (j.status === "failed") throw new Error(j.error);
        setCard(j.card); episode.diagnosed = true;
      }
    } catch (e) { setErr(e.message); } finally { setBusy(""); }
  }

  // Generate Report never starts by itself: first count the alarms, then ask (user feedback 2026-12-15).
  async function askReport() {
    setErr(""); setBusy("Counting the alarms for the report...");
    try {
      const rows = (r) => r.rows.flatMap((a) => a.episodes.map((e) => ({ id: e.inferenceid, ok: !!e.diagnosed })));
      let items = [];
      if (view === "alarms") items = rows(alarms);
      if (view === "rca") items = [{ id: episode.inferenceid, ok: !!episode.diagnosed || !!card }];
      if (view === "machines") {
        for (const m of machines.rows) items.push(...rows(await api.alarms({ ...base, line: m.line, equipment_id: m.equipment_id })));
      }
      const seen = new Map();
      items.filter((x) => x.id).forEach((x) => seen.set(Math.round(Number(x.id)), x.ok));
      items = [...seen].slice(0, 60).map(([id, ok]) => ({ id, ok }));
      if (!items.length) return setErr("No alarms to report in this view.");
      setConfirm({ items, have: items.filter((x) => x.ok).length, missing: items.filter((x) => !x.ok).length });
    } catch (e) { setErr(e.message); } finally { setBusy(""); }
  }

  async function runReport(diagnoseMissing) {
    const ids = confirm.items.map((x) => x.id);
    setConfirm(null); setErr("");
    setBusy(diagnoseMissing ? "Generating report (Opus 5.5 diagnoses up to 10 alarms without an RCA card)..." : "Generating report from the existing RCA cards...");
    try {
      const r = await api.report(ids, `Self Analysis ${shop.name}`, diagnoseMissing);
      const j = await pollJob(r.job_id, (x) => setBusy(`Generating report... ${x.progress || ""}`), 4000, 1200000);
      if (j.status === "failed") throw new Error(j.error);
      setReport(j.result);
    } catch (e) { setErr(e.message); } finally { setBusy(""); }
  }
  const tiles = view === "machines" ? machines?.tiles : view === "alarms" ? alarms?.tiles : null;
  const setCustom = (patch) => setF({ ...f, ...patch, time_range: "custom" });
  const reportBlock = (
    <>
      {report && (
        <div className="report-ok">Report ready ({report.incidents} alarms{report.new_diagnoses ? `, ${report.new_diagnoses} newly diagnosed` : ""}{report.skipped_over_cap ? `, ${report.skipped_over_cap} without an RCA card left out` : ""}):
          &nbsp;<a href={report.html} target="_blank" rel="noreferrer" onClick={fileClick(report.html)}>Open HTML</a> · <a href={report.pdf} target="_blank" rel="noreferrer" onClick={fileClick(report.pdf)}>Download PDF</a></div>
      )}
      <button className="btn primary wide" onClick={askReport} disabled={!!busy}>Generate Report</button>
    </>
  );

  return (
    <div className={`sa ${sizeCls}`}>
      {/* ── Filter bar (Figma) ── */}
      <div className="filters">
        <label className="fld">Time Range:
          <select value={f.time_range} onChange={(e) => setF({ ...f, time_range: e.target.value })}>
            {RANGES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </label>
        <div className={`fld range ${f.time_range === "custom" ? "" : "dim"}`} title={`Shifts (IST): ${shifts.map((s) => `${s} ${opts.shifts[s]}`).join(", ")}. Shift C belongs to the production day it follows (00:00-06:00 next morning).`}>
          From: <input type="date" value={f.from_date} onChange={(e) => setCustom({ from_date: e.target.value })} />
          <select value={f.from_shift} onChange={(e) => setCustom({ from_shift: e.target.value })}>{shifts.map((s) => <option key={s} value={s}>Shift {s}</option>)}</select>
          &nbsp; To: <input type="date" value={f.to_date} min={f.from_date} max={today()} onChange={(e) => setCustom({ to_date: e.target.value })} />
          <select value={f.to_shift} onChange={(e) => setCustom({ to_shift: e.target.value })}>{shifts.map((s) => <option key={s} value={s}>Shift {s}</option>)}</select>
        </div>
        <div className="fld stepper">Top N Machines:
          <button onClick={() => setF({ ...f, top_n: Math.max(1, f.top_n - 1) })} aria-label="fewer">−</button>
          <b>{f.top_n}</b>
          <button onClick={() => setF({ ...f, top_n: Math.min(50, f.top_n + 1) })} aria-label="more">+</button>
        </div>
        <label className="fld chk"><input type="checkbox" checked={f.include_closed}
          onChange={(e) => setF({ ...f, include_closed: e.target.checked })} /> Include Closed Alarms</label>
        <label className="fld">Line:
          <select value={f.line} onChange={(e) => setF({ ...f, line: e.target.value, equipment_id: "" })}>
            <option value="">Optional</option>{opts.lines.map((l) => <option key={l}>{l}</option>)}
          </select>
        </label>
        <label className="fld">Machine:
          <select value={f.equipment_id} onChange={(e) => setF({ ...f, equipment_id: e.target.value })}>
            <option value="">Optional</option>
            {lineMachines.map((m) => <option key={m.equipment_id} value={m.equipment_id}>{m.name}</option>)}
          </select>
        </label>
        <button className="btn primary run" onClick={run} disabled={!!busy || !!rangeErr} title={rangeErr || undefined}>Run</button>
      </div>

      {(rangeErr || err) && <div className="err">{rangeErr || err}</div>}
      {busy && <div className="busy"><span className="spin" /> {busy}</div>}

      <div ref={bodyRef} className={`body ${view === "rca" ? (stack ? "rca-stack" : wide ? "rca-wide" : "rca-layout") : ""}`}
        style={view === "rca" && !stack ? { gridTemplateColumns: wide ? `${effLeftW}px 12px minmax(${RCA_WIDE_MIN}px, 1fr)` : `minmax(${TREND_MIN}px, 1fr) 12px ${effPanelW}px` } : undefined}>
        {/* ── Left / main card ── */}
        <section className="card main">
          {view === "empty" && (
            <div className="steps">
              {["Select the Time Range", "Select the Top \"N\" number of Machines to view. Tick the box to include closed alarms",
                "(OPTIONAL) Select the Line and/or Machine to view", "Click 'RUN' to get the list"].map((t, i) => (
                <React.Fragment key={i}>
                  <div className="step"><div className="num">{i + 1}</div><div>{t}</div></div>
                  {i < 3 && <div className="arrow">›</div>}
                </React.Fragment>
              ))}
            </div>
          )}

          {view === "machines" && machines && (
            <>
              <div className="lhead m"><span className="chev" onClick={() => setView("empty")} title="Back">‹</span>
                <span>Machine</span><span>Line</span><span>Alarm Type</span><span>Alarm Count</span><span>Description</span></div>
              <div className="rows">
                {machines.rows.map((m) => (
                  <div key={m.equipment_id} className="lrow m" onClick={() => openMachine(m)}>
                    <i className="strip" style={{ background: SEV_COLOR[m.severity || "NOT DIAGNOSED"] }} title={m.severity || "Not diagnosed yet"} />
                    <b>{m.machine}</b><span>{m.line}</span><span className="n">{m.alarm_types}</span>
                    <span className="n">{m.alarm_count}</span><span className="desc" title={m.description_full || m.description}>{m.description}</span>
                  </div>
                ))}
                {!machines.rows.length && <div className="muted pad">No alarms in this range.</div>}
              </div>
              <SevKey range={range} />
            </>
          )}

          {view === "alarms" && alarms && (
            <>
              <div className="lhead a"><span className="chev" onClick={() => setView("machines")} title={`Back (${machine?.machine})`}>‹</span>
                <span>Alarm Type</span><span>Alarm Count</span><span>Alarm Status</span><span>Description</span></div>
              <div className="rows">
                {alarms.rows.map((a) => (
                  <div key={a.alarm_type} className="lrow a" onClick={() => openAlarm(a)}>
                    <i className="strip" style={{ background: SEV_COLOR[a.severity || "NOT DIAGNOSED"] }} title={a.severity || "Not diagnosed yet"} />
                    <b>{a.alarm_type}</b><span className="n">{a.alarm_count}</span><span>{a.status}</span><span className="desc" title={a.description_full || a.description}>{a.description}</span>
                  </div>
                ))}
              </div>
              <SevKey range={range} machine={machine?.machine} />
            </>
          )}

          {view === "rca" && alarm && (
            <div className="rca-left">
              <button className="back-btn" onClick={() => { setView("alarms"); setWide(false); }}>‹ &nbsp;Back to Machine</button>
              <div className="alarm-head">
                <div className="alarm-sum" style={{ borderLeftColor: SEV_COLOR[card?.rca?.severity || "NOT DIAGNOSED"] }}>
                  <h3>{alarm.alarm_type}</h3>
                  <p className="clamp" title={card?.rca?.for_management_summary || alarm.description}>{card?.rca?.for_management_summary || alarm.description}</p>
                </div>
                <div className="tile"><div className="big">{pad(alarm.alarm_count)}</div><div>Total Alarms</div></div>
              </div>
              <div className="episodes">
                Alarm: <select value={episode?.inferenceid} onChange={(e) => openAlarm(alarm, alarm.episodes.find((x) => String(x.inferenceid) === e.target.value))}>
                  {alarm.episodes.map((e) => <option key={e.inferenceid} value={e.inferenceid}>{e.start} · {e.signal || e.tag || "-"} · {e.status}{e.diagnosed ? " · diagnosed" : ""}</option>)}
                </select>
              </div>
              <Trend equipmentId={machine.equipment_id} caseId={card?.case_id} episode={episode} compact={wide} onThreshold={() => setShowTh(true)} />
            </div>
          )}
        </section>

        {view === "rca" && !stack && (wide
          ? <Splitter width={effLeftW} setWidth={(v) => setLeftW(Math.min(v, leftMax))} reset={resetLeftW} side="left" />
          : <Splitter width={effPanelW} setWidth={(v) => setPanelW(Math.min(v, panelMax))} reset={resetPanelW} side="right" />)}
        {/* ── Right card ── */}
        <aside className="card side">
          {(view === "machines" || view === "alarms") && tiles && (
            <>
              <div className="tiles">
                <div className="tile"><div className="big">{pad(tiles.total_alarms)}</div><div>Total Alarms</div></div>
                <div className="tile"><div className="big">{pad(view === "machines" ? tiles.machines : tiles.alarm_types)}</div>
                  <div>{view === "machines" ? "Machines" : "Alarm Types"}</div></div>
                <div className="tile"><div className="big">{pad(tiles.high_critical)}</div><div>High / Critical</div></div>
              </div>
              {view === "machines" && <Donut counts={machines.by_criticality} />}
              <div className="grow" />
            </>
          )}
          {view === "rca" && (
            <RcaPanel card={card} episode={episode} equipmentId={machine?.equipment_id} alarm={alarm} machine={machine}
              wide={wide} onToggleWide={() => setWide(!wide)} onDiagnose={diagnose} busy={!!busy} footer={reportBlock} />
          )}
          {view !== "empty" && view !== "rca" && reportBlock}
        </aside>
      </div>

      {confirm && (
        <div className="modal-bg" onClick={() => setConfirm(null)}>
          <div className="modal wide confirm" onClick={(e) => e.stopPropagation()}>
            <div className="mh"><h3>Generate report?</h3><span className="x" onClick={() => setConfirm(null)}>✕</span></div>
            <p>This report would cover <b>{confirm.items.length}</b> alarm{confirm.items.length === 1 ? "" : "s"}
              {view === "machines" ? ` on the ${machines.rows.length} machines in the list` : view === "alarms" ? ` of ${machine?.machine}` : ""}.</p>
            <ul className="cnt">
              <li><b>{confirm.have}</b> already have an RCA card. They go into the report as they are (no AI cost).</li>
              <li><b>{confirm.missing}</b> have no RCA card yet.{confirm.missing > 0 && <> To include them, Claude Opus 5.5 must diagnose each one: about
                $0.10 and 1 minute each, at most 10 per report (about ${(Math.min(confirm.missing, 10) * 0.1).toFixed(2)}).</>}</li>
            </ul>
            <div className="mf3">
              <button className="btn" onClick={() => setConfirm(null)}>Cancel</button>
              <button className="btn primary" disabled={confirm.have === 0} onClick={() => runReport(false)}
                title={confirm.have === 0 ? "No alarm has an RCA card yet" : undefined}>Report with existing RCA cards ({confirm.have})</button>
              {confirm.missing > 0 && <button className="btn warn" onClick={() => runReport(true)}>Diagnose {Math.min(confirm.missing, 10)} missing too (≈ ${(Math.min(confirm.missing, 10) * 0.1).toFixed(2)})</button>}
            </div>
          </div>
        </div>
      )}

      <Legend kind={view === "rca" && wide ? "events" : "trend"} />

      {showTh && machine && <UpdateThreshold machine={machine} alarm={alarm} onClose={() => setShowTh(false)} />}
    </div>
  );
}

function SevKey({ range, machine }) {
  return (
    <div className="sevkey">
      <span>Strip colour = criticality (from rules, not the AI):</span>
      {Object.entries(SEV_COLOR).map(([k, c]) => <span key={k}><i style={{ background: c }} />{k === "NOT DIAGNOSED" ? "Not diagnosed yet" : cap(k)}</span>)}
      {range?.from_utc && <span className="sp muted">{machine ? `${machine} · ` : ""}UTC {range.from_utc.slice(0, 16)} to {range.to_utc.slice(0, 16)}</span>}
    </div>
  );
}

// Figma legends: trend legend on the list / RCA screens, event legend on the expanded RCA screen
function Legend({ kind }) {
  if (kind === "events") {
    return (
      <footer className="legend">
        <b>LEGEND:</b>
        <span><i className="g tri" />Alarms</span><span><i className="g tri y" />Warning</span><span><i className="g an" />Analytical Alert</span>
        <span><i className="g th" />Threshold Alert</span><span><i className="g cy" />Cycle Based Alert</span>
        <span><i className="g sq" style={{ background: "#22c55e" }} />Running</span><span><i className="g sq" style={{ background: "#e11d2a" }} />Breakdown</span>
        <span><i className="g sq" style={{ background: "#facc15" }} />Idle</span><span><i className="g sq" style={{ background: "#cbd5e1" }} />Disconnected</span>
      </footer>
    );
  }
  return (
    <footer className="legend">
      <b>LEGEND:</b>
      <span><i className="g dot" style={{ background: "#e11d2a" }} />Alarms</span><span><i className="g dot" style={{ background: "#facc15" }} />Warnings</span>
      <span><i className="g sq" style={{ background: "#475569" }} />Min-Max Range</span><span>⇤ Minimum Trend</span><span>↔ Maximum Trend</span>
      <span><i className="g ln" />Mean Trend</span><span><i className="g ln dash" />Variance Trend</span>
      <span><i className="g ln dash2" />Current Threshold</span><span><i className="g ln dotend" />Study Threshold</span>
    </footer>
  );
}

function Donut({ counts }) {
  const data = Object.entries(counts || {}).filter(([, v]) => v > 0).map(([k, v]) => ({ name: k, value: v }));
  if (!data.length) return null;
  const label = ({ cx, cy, midAngle, outerRadius, name, value }) => {
    const R = Math.PI / 180, r = outerRadius + 26;
    const x = cx + r * Math.cos(-midAngle * R), y = cy + r * Math.sin(-midAngle * R);
    return <text x={x} y={y} fill={SEV_COLOR[name] === "#facc15" ? "#ca8a04" : SEV_COLOR[name]} fontSize="11.5" fontWeight="700"
      textAnchor={x > cx ? "start" : "end"} dominantBaseline="central">{pad(value)} {name === "NOT DIAGNOSED" ? "Not diagnosed" : cap(name)}</text>;
  };
  const total = data.reduce((s, d) => s + d.value, 0);
  const big = (d) => d.value / total >= 0.06;              // leader labels only where they do not collide
  return (
    <div className="donut">
      <ResponsiveContainer width="100%" height={230}>
        <PieChart margin={{ left: 30, right: 30 }}>
          <Pie data={data} dataKey="value" nameKey="name" innerRadius={48} outerRadius={74} label={false} labelLine={false} isAnimationActive={false}>
            {data.map((d) => <Cell key={d.name} fill={SEV_COLOR[d.name]} />)}
          </Pie>
          <Tooltip />
        </PieChart>
      </ResponsiveContainer>
      <div className="dkey">{data.map((d) => <span key={d.name}><i style={{ background: SEV_COLOR[d.name] }} />{pad(d.value)} {d.name === "NOT DIAGNOSED" ? "Not diagnosed yet" : cap(d.name)}</span>)}</div>
      <div className="muted center">Alarms based on Criticality</div>
    </div>
  );
}




