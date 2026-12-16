import React, { useEffect, useMemo, useState } from "react";
import { ComposedChart, Line, XAxis, YAxis, CartesianGrid, ResponsiveContainer } from "recharts";
import { PCOLORS, ist } from "./TrendChart.jsx";

export const utcMs = (s) => new Date(String(s).replace(" ", "T").slice(0, 23) + "Z").getTime();
const fmt = (v) => (v == null ? "-" : Math.abs(v) >= 1000 ? Math.round(v).toLocaleString() : +Number(v).toFixed(2));
const median = (a) => { const s = [...a].sort((x, y) => x - y); return s[Math.floor((s.length - 1) / 2)]; };

// The last N cycles that started at or before the alarm trigger (the cycle that contains the trigger is the newest one).
// `need`: parameters that must have readings in a cycle; cycles without them are skipped and counted.
export function pickCyclesInfo(all, n, focusMs, need = []) {
  const before = focusMs ? all.filter((c) => utcMs(c.start) <= focusMs) : all;
  const base = before.length ? before : all;
  const ok = (c) => need.every((p) => (c.series[p] || []).some((v) => v != null));
  const picked = base.filter(ok).slice(-n);
  const oldest = picked[0];
  const skipped = oldest ? base.filter((c) => c.start >= oldest.start && !ok(c)).length : base.length - base.filter(ok).length;
  return { picked, skipped, total: base.length, eligible: base.filter(ok).length };
}
export const pickCycles = (all, n, focusMs, need = []) => pickCyclesInfo(all, n, focusMs, need).picked;

// Cycle view: every cycle is one trace, time counted from the cycle start, so cycles can be compared with each other.
// Works on data that is already loaded (no request). Click a cycle chip to isolate it; the alarm cycle is red.
export default function CycleChart({ cyc, sel, label, ncyc, focusMs, height = 200 }) {
  const cycles = useMemo(() => pickCycles(cyc.cycles, ncyc, focusMs), [cyc, ncyc, focusMs]);
  const [pick, setPick] = useState(null);
  useEffect(() => { setPick(null); }, [cycles]);
  const n = cycles.length;
  const params = sel.filter(Boolean);
  const maxDur = Math.max(...cycles.map((c) => c.dur));
  const durs = cycles.map((c) => c.dur);
  const traces = useMemo(() => Object.fromEntries(params.map((p) => [p, cycles.map((c) => c.t.map((t, i) => ({ x: t, v: c.series[p]?.[i] })).filter((d) => d.v != null))])), [cycles, sel]);
  const withData = params.filter((p) => traces[p].some((t) => t.length));
  const opacity = (i) => (pick == null ? 0.28 + 0.62 * ((i + 1) / n) : pick === i ? 1 : 0.07);
  const c0 = pick != null ? cycles[pick] : null;
  return (
    <div className="cycchart">
      <div className="cychead">
        <b>{n}</b> cycle{n === 1 ? "" : "s"} before the alarm shown (of {cyc.n_total} found in the window) · duration {fmt(Math.min(...durs))} to {fmt(Math.max(...durs))} s, median {fmt(median(durs))} s
        {cyc.mode === "operate_segments"
          ? <span className="muted small"> · this machine's files have no cycle columns, so a cycle = one continuous run of the machine state OPERATE (5 s or longer)</span>
          : <span className="muted small"> · cycles from the preprocessed cycle_start_time / cycle_end_time columns</span>}
      </div>
      <div className="cychips">
        <button className={`chip sm ${pick == null ? "on" : ""}`} onClick={() => setPick(null)}>All cycles</button>
        {cycles.map((c, i) => (
          <button key={c.start} className={`chip sm ${pick === i ? "on" : ""} ${c.alarm ? "alarm" : ""}`} onClick={() => setPick(pick === i ? null : i)}
            title={`${ist(utcMs(c.start))} IST · ${fmt(c.dur)} s${c.alarm ? " · contains the alarm trigger" : ""}`}>
            {ist(utcMs(c.start)).slice(5).replace("-", "/")} · {Math.round(c.dur)} s{c.alarm ? " ●" : ""}
          </button>
        ))}
      </div>
      {c0 && (
        <div className="cycsel">Cycle {ist(utcMs(c0.start))} to {ist(utcMs(c0.end)).slice(11)} IST ({fmt(c0.dur)} s):
          {params.map((p) => c0.stats[p] ? <span key={p}> <b>{label(p)}</b> min {fmt(c0.stats[p].min)} · mean {fmt(c0.stats[p].mean)} · max {fmt(c0.stats[p].max)};</span> : null)}</div>
      )}
      {params.map((p) => {
        const color = PCOLORS[sel.indexOf(p)];
        if (!withData.includes(p)) {
          return (
            <div key={p} className="tpanel empty">
              <div className="thead"><i style={{ background: color }} /><b>{label(p)}</b></div>
              <div className="nodata">No data available for the selected range</div>
            </div>
          );
        }
        const last = withData[withData.length - 1] === p;
        return (
          <div key={p} className="tpanel">
            <div className="thead"><i style={{ background: color }} /><b>{label(p)}</b>
              <span className="tstat">older cycles light, newest dark{cycles.some((c) => c.alarm) ? ", the cycle with the alarm is red" : ""}
                {traces[p].filter((t) => !t.length).length > 0 && <b style={{ color: "#b45309" }}> · no readings of this signal in {traces[p].filter((t) => !t.length).length} of {n} cycles</b>}</span></div>
            <ResponsiveContainer width="100%" height={last ? height + 20 : height}>
              <ComposedChart data={[{ x: 0 }, { x: maxDur }]} margin={{ top: 4, right: 14, left: 0, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#eef0f3" />
                <XAxis dataKey="x" type="number" domain={[0, Math.ceil(maxDur)]} tickFormatter={(v) => `${Math.round(v)} s`} tick={last ? { fontSize: 10 } : false} height={last ? 22 : 4} />
                <YAxis width={56} tick={{ fontSize: 10, fill: color }} domain={["auto", "auto"]} tickFormatter={fmt} />
                {cycles.map((c, i) => (traces[p][i].length ? (
                  <Line key={c.start} data={traces[p][i]} dataKey="v" stroke={c.alarm ? "#e11d2a" : color} strokeWidth={c.alarm || pick === i ? 2.4 : 1.2}
                    strokeOpacity={opacity(i)} dot={false} isAnimationActive={false} connectNulls />
                ) : null))}
              </ComposedChart>
            </ResponsiveContainer>
          </div>
        );
      })}
    </div>
  );
}
