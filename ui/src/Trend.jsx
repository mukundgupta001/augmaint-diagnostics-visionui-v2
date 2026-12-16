import React, { useEffect, useState } from "react";
import ReactMarkdown from "react-markdown";
import TrendChart, { PCOLORS, ist as istMs } from "./TrendChart.jsx";
import CycleChart from "./CycleChart.jsx";
import XYChart from "./XYChart.jsx";
import CategoryChart from "./CategoryChart.jsx";
import ValueCheck from "./ValueCheck.jsx";
import { api, getMe, pollJob } from "./api.js";

const TOGGLES = ["Raw Data", "Alarms", "Warnings", "Min-Max Range", "Minimum Trend", "Maximum Trend", "Mean Trend", "Variance Trend"];
const TOGGLE_TIPS = {
  "Raw Data": "The real readings: in every time slot the first, last, lowest and highest reading with its own time, so peaks are exact. On by default.",
  "Mean Trend": "Average of the readings in each time slot",
  "Min-Max Range": "Band from the lowest to the highest reading in each time slot",
  "Variance Trend": "Spread of the readings inside each time slot (standard deviation squared)",
};
// GENERATE windows, counted back from the alarm trigger (max 30 days). A short tail after the trigger shows the moment itself.
const WINDOWS = [[10 / 60, "Last 10 min"], [0.5, "Last 30 min"], [1, "Last 1 h"], [3, "Last 3 h"], [6, "Last 6 h"], [12, "Last 12 h"],
  [24, "Last 24 h"], [72, "Last 3 days"], [168, "Last 7 days"], [360, "Last 15 days"], [720, "Last 30 days"]];
const EXAMPLES = ["Overlay of the last 10 cycles", "First vs second selected parameter, 15 cycles", "Pie of production count by shift", "Bar chart of the maximum per day for 7 days", "Histogram of the first selected parameter"];
const MAX_H = 720;                                                       // 30 days (user feedback 2026-12-15)
// "After the alarm" windows (user feedback 2026-12-16, value realization): how the machine ran after the alarm.
// [before h, after h]. The end is capped at now, so a new alarm shows everything recorded so far.
const AFTER = { after15: [24, 360, "After the alarm: 15 days (with 1 day before)"], ba15: [360, 360, "15 days before vs 15 days after"] };
const isAfter = (w) => typeof w === "string" && w in AFTER;
const CYCLE_H = 48;                                                      // cycles are available for windows up to 48 h
const afterH = (h) => Math.min(Math.max(h * 0.1, 2 / 60), MAX_H - h);   // 10 % after (min 2 min), total <= 30 days
const dur = (h) => (h < 1 ? `${Math.round(h * 60)} min` : h >= 48 ? `${+(h / 24).toFixed(1)} days` : `${+h.toFixed(1)} h`);
// <input type="datetime-local"> holds IST wall-clock text; the API takes UTC
const istInputMs = (s) => Date.parse(`${s}:00Z`) - 5.5 * 3600e3;
const msToIstInput = (ms) => new Date(ms + 5.5 * 3600e3).toISOString().slice(0, 16);

// UTC "YYYY-MM-DD HH:MM:SS(.s)" <-> Date; the chart shows IST (plant time)
const utc = (s) => new Date(String(s).replace(" ", "T").slice(0, 19) + "Z");
const fmtUtc = (d) => d.toISOString().slice(0, 19).replace("T", " ");
const ist = istMs;

// Figma step 4: four parameter pickers, GENERATE, toggles, trend chart with zoom bar.
// GENERATE reads the raw files in S3 ONCE (/parameters/{eq}/explore) and returns the time trend and the machine cycles
// together: Time / Cycles / X-Y, Stacked / Overlay, the toggles and the cycle count are then instant (no new request).
export default function Trend({ equipmentId, caseId, episode, compact, onThreshold }) {
  const [params, setParams] = useState([]);
  const [pinfo, setPinfo] = useState(null);           // {checked, withData, total}: how many signals have readings in S3
  const [sel, setSel] = useState(["", "", "", ""]);
  const [on, setOn] = useState([true, true, true, true]);   // checkbox per picker: show / hide that parameter (no new read)
  const [toggles, setToggles] = useState({ "Raw Data": true, Alarms: true });
  const [win, setWin] = useState(24);              // hours before the alarm, or "custom"; the inference runs once a day
  const [cust, setCust] = useState({ from: "", to: "" });
  const [mode, setMode] = useState("time");        // "time" | "cycles" | "xy" | "cat" (pie / bar / hist); set by the custom graph, GENERATE resets it to "time"
  const [ncyc, setNcyc] = useState(10);            // cycles shown: the last N before the alarm
  const [xy, setXy] = useState({ x: "", y: "" });
  const [perCycle, setPerCycle] = useState(true);  // X-Y: one path per cycle, or one point per time slot
  const [perm, setPerm] = useState(null);
  const [ask, setAsk] = useState("");
  const [custom, setCustom] = useState(null);       // {spec, explanation, check, usd, model}
  useEffect(() => { getMe().then((m) => setPerm(m.permissions?.deep_analysis || null)); }, []);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [data, setData] = useState(null);
  const [loadedAfter, setLoadedAfter] = useState(0);   // hours after the alarm asked for by the loaded "after" window (0 = not an after window)           // time trend + data.cycles
  useEffect(() => { if (data) setToggles((t) => ({ ...t, "Raw Data": true })); }, [data]);   // every new load starts with the raw readings
  const [view, setView] = useState(() => localStorage.getItem("aug_trend_view") || "stacked");
  useEffect(() => { localStorage.setItem("aug_trend_view", view); }, [view]);

  useEffect(() => {
    setData(null); setErr("");
    api.parameters(equipmentId, caseId).then((r) => {
      setParams(r.rows);
      // the signals the alarm's model reads come first (even if the newest file lacks them: some are logged only now
      // and then); with none, the first signals that have readings in S3
      let first = r.rows.filter((x) => x.model_signal).slice(0, 4).map((x) => x.name);
      if (!first.length) first = r.rows.filter((x) => x.has_data).slice(0, 2).map((x) => x.name);
      setPinfo({ checked: r.s3_checked, withData: r.with_data, total: r.total });
      setSel([0, 1, 2, 3].map((i) => first[i] || "")); setOn([true, true, true, true]);
    }).catch(() => setParams([]));
  }, [equipmentId, caseId]);
  useEffect(() => {
    setData(null); setCustom(null);
    if (episode?.start) { const c = utc(episode.start).getTime(); if (!Number.isFinite(c)) return; setCust({ from: msToIstInput(c - 24 * 3600e3), to: msToIstInput(Math.min(c + 3600e3, Date.now())) }); }
  }, [episode?.inferenceid]);

  const center = episode?.start ? utc(episode.start) : new Date();
  const custErr = (() => {
    if (win !== "custom") return "";
    if (!cust.from || !cust.to) return "Pick the From and To times.";
    const h = (istInputMs(cust.to) - istInputMs(cust.from)) / 3600e3;
    if (!(h > 0)) return "To must be after From.";
    if (h > MAX_H) return `Custom range is limited to 30 days (this one is ${dur(h)}).`;
    return "";
  })();
  async function generate() {
    const ps = sel.filter(Boolean);
    setErr("");
    if (!ps.length) return setErr("Pick at least one parameter.");
    setErr(""); setBusy(true); setCustom(null); setMode("time");
    let from, to;
    if (isAfter(win)) {
      from = new Date(center.getTime() - AFTER[win][0] * 3600e3); to = new Date(Math.min(center.getTime() + AFTER[win][1] * 3600e3, Date.now()));
    } else if (win === "custom") {
      if (custErr) { setBusy(false); return setErr(custErr); }
      from = new Date(istInputMs(cust.from)); to = new Date(istInputMs(cust.to));
    } else {
      from = new Date(center.getTime() - win * 3600e3); to = new Date(Math.min(center.getTime() + afterH(win) * 3600e3, Date.now()));
    }
    try {
      setLoadedAfter(isAfter(win) ? AFTER[win][1] : 0);
      setData(await api.explore(equipmentId, { params: ps, from_utc: fmtUtc(from), to_utc: fmtUtc(to),
        focus_utc: episode?.start ? fmtUtc(utc(episode.start)) : null, max_cycles: 80 }));
    } catch (e) { setErr(e.message); setData(null); }
    finally { setBusy(false); }
  }

  // Opus 5.5 custom trend: picks parameters, plot type (time / X-Y / cycles) and window, and explains the chart
  async function customTrend() {
    if (!episode?.inferenceid) return;
    setErr(""); setBusy("Starting Opus 5.5..."); setCustom(null);
    try {
      let dflt = {};
      if (win === "custom") { if (!custErr) dflt = { default_hours_before: Math.max(0, (center.getTime() - istInputMs(cust.from)) / 3600e3), default_hours_after: Math.max(0, (istInputMs(cust.to) - center.getTime()) / 3600e3) }; }
      else if (isAfter(win)) dflt = { default_hours_before: AFTER[win][0], default_hours_after: Math.max(0, Math.min(AFTER[win][1], (Date.now() - center.getTime()) / 3600e3)) };
      else dflt = { default_hours_before: win, default_hours_after: afterH(win) };
      const r = await api.customTrend(equipmentId, { inferenceid: Math.round(Number(episode.inferenceid)), question: ask, case_id: caseId, selected: sel.filter((v, i) => v && on[i]), ...dflt });
      const j = await pollJob(r.job_id, (x) => setBusy(x.progress || "Working..."), 3000, 600000);
      if (j.status === "failed") throw new Error(j.error);
      const out = j.result, sp = out.custom.spec;
      setLoadedAfter(0);
      setData(out); setCustom(out.custom);
      setSel([0, 1, 2, 3].map((i) => sp.params[i] || "")); setOn([true, true, true, true]);
      if (sp.cycles) setNcyc(sp.cycles);
      if (out.custom.chart && ["pie", "bar", "hist"].includes(sp.plot)) setMode("cat");
      else if (sp.plot === "xy") { setXy({ x: sp.x, y: sp.y }); setPerCycle(true); setMode("xy"); }      // per-cycle paths whenever cycles exist (slot means hide fast relationships)
      else setMode(sp.cycles ? "cycles" : "time");
      setWin("custom");                                        // the window box now shows what the chart shows
      setCust({ from: msToIstInput(utc(out.from_utc).getTime()), to: msToIstInput(utc(out.to_utc).getTime()) });
    } catch (e) { setErr(data ? `Create graph failed: ${e.message || "no answer from the server"}. The chart below is unchanged.` : e.message); }   // keep what is loaded
    finally { setBusy(false); }
  }

  const label = (p) => data?.meta?.[p]?.display_name || params.find((x) => x.name === p)?.display_name || p;
  const alarmX = episode?.start ? utc(episode.start).getTime() : null;
  const t0 = data ? utc(data.from_utc).getTime() : null, t1 = data ? utc(data.to_utc).getTime() : null;
  const noData = (p) => !!data && !!p && !(data.series[p]?.length);
  const cyc = data?.cycles?.cycles ? data.cycles : null;          // cycles of the loaded window (null = not available)
  // what the charts show: ticked pickers whose parameter is in the loaded data (colours stay tied to the picker)
  const loadedSet = data ? new Set([...Object.keys(data.series || {}), ...(data.missing || [])]) : null;
  const vis = sel.map((v, i) => (v && on[i] && (!loadedSet || loadedSet.has(v)) ? v : ""));
  const notLoaded = data ? sel.filter((v, i) => v && on[i] && !loadedSet.has(v)) : [];
  const allOff = sel.some(Boolean) && !sel.some((v, i) => v && on[i]);
  const chosen = vis.filter(Boolean);
  const yE = chosen.includes(xy.y) ? xy.y : chosen[0];            // X-Y axes: Y first parameter, X second, unless chosen
  const xE = chosen.includes(xy.x) && xy.x !== yE ? xy.x : chosen.find((p) => p !== yE) || "";
  const cycOptions = [...new Set([5, 10, 15, 20, 40, ncyc])].sort((a, b) => a - b);

  return (
    <div className="trend">
      <div className={`psel ${compact ? "two" : ""}`}>
        {sel.map((v, i) => (
          <div key={i} className={`pdrop ${noData(v) && on[i] ? "nod" : ""} ${v && !on[i] ? "off" : ""}`} title={noData(v) ? "No data available for the selected range" : undefined}>
            <input type="checkbox" className="pchk" checked={!!v && on[i]} disabled={!v}
              aria-label={v ? `Show ${label(v)} on the chart` : `Parameter #${i + 1} (pick one first)`}
              title={v ? (on[i] ? "Shown on the chart: untick to hide it (no new read)" : "Hidden: tick to show it again") : "Pick a parameter first"}
              onChange={(e) => setOn(on.map((x, j) => (j === i ? e.target.checked : x)))} />
            <i style={{ background: PCOLORS[i] }} />
            <select value={v} aria-label={`Parameter #${i + 1}`} onChange={(e) => { setSel(sel.map((x, j) => (j === i ? e.target.value : x))); setOn(on.map((x, j) => (j === i ? true : x))); }}>
              <option value="">Parameter Name #{i + 1}</option>
              {[["Signals the alarm model reads", params.filter((p) => p.model_signal)], ["Signals with readings in S3", params.filter((p) => !p.model_signal && p.has_data !== false)],
                ["No readings in the newest S3 file", params.filter((p) => !p.model_signal && p.has_data === false)]]
                .filter(([, g]) => g.length).map(([lbl, g]) => (
                  <optgroup key={lbl} label={pinfo?.checked ? lbl : "Parameters"}>
                    {g.map((p) => <option key={p.name} value={p.name}>{p.display_name}{p.model_signal ? " ★" : ""}{p.source === "s3" ? " (S3)" : ""}</option>)}
                  </optgroup>))}
            </select>
          </div>
        ))}
        {!compact && <button className="btn primary" onClick={onThreshold}>Update Threshold</button>}
      </div>
      <div className="gen-row">
        <label className="fld sm">Window: <select value={win} onChange={(e) => setWin(e.target.value === "custom" || isAfter(e.target.value) ? e.target.value : Number(e.target.value))}>
          <optgroup label="Before the alarm">{WINDOWS.map(([h, l]) => <option key={h} value={h}>{l}</option>)}</optgroup>
          <optgroup label="After the alarm (value check)">{Object.entries(AFTER).map(([k, v]) => <option key={k} value={k}>{v[2]}</option>)}</optgroup>
          <option value="custom">Custom range (max 30 days)</option></select>
          {!compact && isAfter(win) && <span className="muted small" title={`From ${dur(AFTER[win][0])} before the alarm trigger (${ist(center.getTime())} IST) to ${dur(AFTER[win][1])} after it, or to now for a newer alarm`}>&nbsp;around the alarm</span>}
          {!compact && win !== "custom" && !isAfter(win) && <span className="muted small" title={`Counted back from the alarm trigger (${ist(center.getTime())} IST), plus ${dur(afterH(win))} after it`}>&nbsp;before the alarm</span>}</label>
        <button className="btn primary gen" onClick={generate} disabled={!!busy || !sel.some(Boolean) || !!custErr} title={custErr || undefined}>{busy ? "Reading..." : "GENERATE"}</button>
      </div>
      {(mode === "cycles" || mode === "xy") && (
        <div className="xyctl">
          <label className="fld sm" title="The last N cycles that started at or before the alarm trigger">Cycles: <select value={ncyc} onChange={(e) => setNcyc(Number(e.target.value))}>
            {cycOptions.map((n) => <option key={n} value={n}>last {n}</option>)}</select></label>
          {mode === "xy" && <>
            <span className="muted small">{label(yE)} (vertical) vs {label(xE)} (horizontal)</span>
            <button className="btn sm" onClick={() => setXy({ x: yE, y: xE })} title="Turn the axes around">⇄ Swap</button>
            <label className="fld sm chk"><input type="checkbox" checked={perCycle && !!cyc} disabled={!cyc} onChange={(e) => setPerCycle(e.target.checked)} /> one path per cycle</label></>}
        </div>
      )}
      {win === "custom" && (
        <div className="cust-range">
          From <input type="datetime-local" value={cust.from} max={msToIstInput(Date.now())} onChange={(e) => setCust({ ...cust, from: e.target.value })} />
          To <input type="datetime-local" value={cust.to} min={cust.from} max={msToIstInput(Date.now())} onChange={(e) => setCust({ ...cust, to: e.target.value })} />
          {custErr ? <span className="warn">{custErr}</span>
            : <span className="muted small">{dur((istInputMs(cust.to) - istInputMs(cust.from)) / 3600e3)} · times are IST · alarm trigger {ist(center.getTime())} IST{(istInputMs(cust.to) - istInputMs(cust.from)) / 3600e3 > CYCLE_H ? " · cycles need 48 h or less" : ""}</span>}
        </div>
      )}
      {perm && (
        <div className={`custom-row ${compact ? "compact" : ""}`}>
          <input value={ask} maxLength={800} onChange={(e) => setAsk(e.target.value)} disabled={perm !== "run" || !!busy}
            placeholder='Describe the graph you want, e.g. "pie of production count by shift" or "spindle load vs position, 10 cycles" (A vs B = A vertical, B horizontal). The selected parameters are used as context.'
            onKeyDown={(e) => { if (e.key === "Enter" && perm === "run") customTrend(); }} />
          <button className="btn ghost" onClick={customTrend} disabled={perm !== "run" || !!busy || !episode?.inferenceid}
            title={perm === "run" ? "Claude Opus 5.5 picks the parameters, the plot (time, X–Y or cycles) and the window, then explains the chart from the data."
              : "Needs a role with deep analysis"}>Create graph (Opus 5.5)</button>
        </div>
      )}
      {perm === "run" && (
        <div className="chips">{EXAMPLES.map((x) => <button key={x} className="chip" disabled={!!busy} onClick={() => setAsk(x)}>{x}</button>)}</div>
      )}
      {!compact && mode === "time" && (
        <div className="toggles">
          {TOGGLES.map((t) => (
            <button key={t} className={toggles[t] ? "tog on" : "tog"} disabled={t === "Warnings"}
              title={t === "Warnings" ? "No warning events are stored with this data yet" : TOGGLE_TIPS[t]}
              onClick={() => setToggles({ ...toggles, [t]: !toggles[t] })}>{t}</button>
          ))}
          <span className="sp" />
          <div className="seg" role="group" aria-label="Chart view" title="Stacked: one panel per parameter. Overlay: all in one chart, each with its own scale.">
            {[["stacked", "Stacked"], ["overlay", "Overlay"]].map(([k, l]) => <button key={k} className={view === k ? "on" : ""} onClick={() => setView(k)}>{l}</button>)}
          </div>
        </div>
      )}
      <div className={`trend-box ${data ? "has" : ""}`}>
        {busy && <div className="trend-empty"><span className="spin" /> {typeof busy === "string" ? `${busy}...` : "Reading raw parameter data from S3 once (first time for a day: about 5 to 30 s)..."}</div>}
        {!busy && err && !data && <div className="trend-empty err">{err}</div>}
        {!busy && err && data && <div className="pnote err" role="alert">{err} <a className="link" onClick={() => setErr("")}>Dismiss</a></div>}
        {!busy && !err && !data && (
          <div className="trend-empty"><b>Parameter trend</b>
            <p className="muted">Pick up to 4 parameters and press <b>GENERATE</b>. The readings come from the machine's raw data files in S3
              (every 0.5 s). They are read once; then describe any graph you want below (time, cycles, X–Y, pie, bar or histogram) without reading again. ★ = signals the monitoring model reads.</p></div>
        )}
        {!busy && data && (
          <>
            {custom && (
              <div className="cbanner"><b>Custom graph (Opus 5.5)</b>: {{ xy: "X–Y", pie: "pie", bar: "bar", hist: "histogram", cycles: "cycles" }[custom.spec.plot] || (custom.spec.cycles ? "cycles" : "time trend")}.{" "}
                {custom.spec.plot === "xy" ? <>X–Y graph, {label(custom.spec.y)} (vertical) against {label(custom.spec.x)} (horizontal)</> : custom.spec.params.map(label).join(" · ")}
                {custom.spec.cycles ? `, the last ${custom.spec.cycles} cycles before the alarm` : ""}, window {dur(custom.spec.hours_before)} before to {dur(custom.spec.hours_after)} after the alarm.
                Press GENERATE for the plain time trend again.</div>
            )}
            {loadedAfter > 0 && data.split && <ValueCheck split={data.split} label={label} sel={vis} wantAfterH={loadedAfter} lastUtc={data.last_reading_utc} />}
            {mode === "cat" && custom?.chart && <CategoryChart chart={custom.chart} height={compact ? 260 : 320} />}
            {(allOff || notLoaded.length > 0) && (
              <div className="pnote">{allOff ? "All parameters are unticked. Tick a parameter above to show it."
                : <>Not loaded yet: <b>{notLoaded.map(label).join(", ")}</b>. Press <b>GENERATE</b> to read it.</>}</div>
            )}
            {mode === "time" && !allOff && chosen.length > 0 && (
              <TrendChart data={data} sel={vis} label={label} toggles={toggles} view={view} height={compact ? 260 : 340}
                alarmX={alarmX} alarmEnd={episode?.end ? utc(episode.end).getTime() : null} />
            )}
            {mode === "cycles" && (cyc
              ? <CycleChart cyc={cyc} sel={vis} label={label} ncyc={ncyc} focusMs={alarmX} />
              : <div className="trend-empty">{data.cycles?.unavailable || "No cycles in this window."}</div>)}
            {mode === "xy" && <XYChart data={data} cyc={cyc} xp={xE} yp={yE} perCycle={perCycle && !!cyc} ncyc={ncyc} focusMs={alarmX} label={label} />}
            <div className="trend-src muted small">
              <span>Window {ist(t0)} to {ist(t1)} IST · a break in a line = no readings · a dot = a single reading</span>
              {mode === "time" && view === "overlay" && <span>Overlay: each parameter has its own scale (left axis #1, right axis #2)</span>}
              {data.layout && <span>Layout: {data.layout}</span>}
              <span>Source: {data.source} · {data.files.length} file(s) · {data.raw_rows.toLocaleString()} readings · {data.bucket_seconds} s slots · times IST</span>
            </div>
            {custom && (
              <div className="custom-box">
                <div className="cb-head"><b>{custom.spec.title || "Custom trend"}</b>
                  <span className="model">Opus 5.5</span><span className="muted small">{dur(custom.spec.hours_before)} before the alarm, {dur(custom.spec.hours_after)} after · ${custom.usd?.toFixed(3)}</span></div>
                {custom.spec.why && <div className="muted small">Why these signals: {custom.spec.why}</div>}
                <div className="cb-text"><ReactMarkdown>{custom.explanation}</ReactMarkdown></div>
                {custom.check && !custom.check.ok && <div className="warn small">Some numbers could not be matched to the data: {custom.check.unsupported_numbers.join(", ")}</div>}
                <div className="muted small">Written by AI from the statistics of the raw data above. Confirm on the machine.</div>
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}

