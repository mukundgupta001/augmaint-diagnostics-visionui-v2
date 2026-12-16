import React, { useEffect, useMemo, useState } from "react";
import { ComposedChart, Line, Area, XAxis, YAxis, CartesianGrid, Tooltip, ReferenceLine, ReferenceDot, Brush, ResponsiveContainer } from "recharts";

export const PCOLORS = ["#2563eb", "#db2777", "#16a34a", "#f59e0b"];
const STATE_COLOR = { Running: "#22c55e", Breakdown: "#e11d2a", Idle: "#facc15", Disconnected: "#cbd5e1" };
const utc = (s) => new Date(String(s).replace(" ", "T").slice(0, 19) + "Z").getTime();
export const ist = (ms) => new Date(ms + 5.5 * 3600e3).toISOString().slice(0, 16).replace("T", " ");
const istTick = (span) => (ms) => {
  const s = ist(ms);
  return span <= 36 * 3600e3 ? s.slice(11) : s.slice(5, 10).replace("-", "/") + " " + s.slice(11);
};
const fmt = (v) => (v == null ? "-" : Math.abs(v) >= 1000 ? Math.round(v).toLocaleString() : +Number(v).toFixed(2));
const YW = 56;            // y-axis width (keeps panels and the state strip aligned)

// One series per parameter, with its OWN gaps: a slot gap > 2 x slot breaks the line; a lone reading becomes a dot.
function buildSeries(pts, bucketS) {
  const gap = 2 * bucketS * 1000, out = [];
  (pts || []).forEach((pt, i) => {
    const x = utc(pt.t);
    if (i && x - out[out.length - 1].x > gap) out.push({ x: out[out.length - 1].x + bucketS * 1000, m: null, lo: null, hi: null, rg: null, sd: null, v: null });
    out.push({ x, m: pt.mean, lo: pt.min, hi: pt.max, rg: [pt.min, pt.max], sd: pt.std, v: pt.std != null ? pt.std * pt.std : null, n: pt.n });
  });
  out.forEach((r, i) => { r.iso = r.m != null && (out[i - 1]?.m == null) && (out[i + 1]?.m == null); });
  return out;
}

function yDomain(rows, keys, thresholds) {
  let a = Infinity, b = -Infinity;
  rows.forEach((r) => keys.forEach((k) => {
    const v = r[k];
    (Array.isArray(v) ? v : [v]).forEach((x) => { if (x != null && isFinite(x)) { a = Math.min(a, x); b = Math.max(b, x); } });
  }));
  (thresholds || []).forEach((t) => { a = Math.min(a, t.value); b = Math.max(b, t.value); });
  if (!isFinite(a)) return ["auto", "auto"];
  if (a === b) return [a - Math.max(1, Math.abs(a) * 0.05), b + Math.max(1, Math.abs(b) * 0.05)];
  const pad = (b - a) * 0.08;
  return [a - pad, b + pad];
}

const dotFor = (color) => (props) => (props.payload?.iso
  ? <circle key={`d${props.index}`} cx={props.cx} cy={props.cy} r={2.6} fill={color} stroke="#fff" strokeWidth={0.6} />
  : <g key={`d${props.index}`} />);

function Tip({ active, payload, label, names }) {
  if (!active || !payload?.length) return null;
  const seen = new Set();
  return (
    <div className="ttip"><b>{ist(label)} IST</b>
      {payload.filter((p) => p.value != null && !seen.has(p.dataKey + p.name) && seen.add(p.dataKey + p.name)).map((p, i) => (
        <div key={i} style={{ color: p.color || p.stroke }}>{p.name}: {Array.isArray(p.value) ? `${fmt(p.value[0])} to ${fmt(p.value[1])}` : fmt(p.value)}</div>
      ))}
      {payload[0]?.payload?.n != null && <div className="muted">{payload[0].payload.n} raw readings in this slot</div>}
    </div>
  );
}

// Lines of one parameter (used by both views)
function lines(rows, i, color, name, on, yId) {
  const common = { data: rows, yAxisId: yId, isAnimationActive: false, dataKey: "m" };
  return (
    <React.Fragment key={`l${i}`}>
      {on("Min-Max Range") && <Area {...common} dataKey="rg" name={`${name} min-max`} stroke="none" fill={color} fillOpacity={0.14} />}
      {on("Minimum Trend") && <Line {...common} dataKey="lo" name={`${name} min`} stroke={color} strokeWidth={1} strokeOpacity={0.65} dot={false} />}
      {on("Maximum Trend") && <Line {...common} dataKey="hi" name={`${name} max`} stroke={color} strokeWidth={1} strokeOpacity={0.65} dot={false} />}
      {(on("Mean Trend") || !["Min-Max Range", "Minimum Trend", "Maximum Trend", "Variance Trend"].some(on)) &&
        <Line {...common} dataKey="m" name={`${name} mean`} stroke={color} strokeWidth={2} dot={dotFor(color)} activeDot={{ r: 3 }} />}
    </React.Fragment>
  );
}

export default function TrendChart({ data, sel, label, toggles, alarmX, alarmEnd, view, height = 320 }) {
  const t0 = utc(data.from_utc), t1 = utc(data.to_utc);
  const [zoom, setZoom] = useState(null);
  const [zk, setZk] = useState(0);                   // re-mounts the zoom bar on reset
  useEffect(() => { setZoom(null); setZk((k) => k + 1); }, [data]);
  const [z0, z1] = zoom || [t0, t1];
  const on = (t) => !!toggles[t];
  const varOn = on("Variance Trend");
  const mainOn = ["Min-Max Range", "Minimum Trend", "Maximum Trend", "Mean Trend"].some(on);
  const showMain = mainOn || !varOn;                // only "Variance Trend" on: show the variance panels, not an empty chart
  const chosen = sel.filter(Boolean);
  const series = useMemo(() => Object.fromEntries(chosen.map((p) => [p, buildSeries(data.series[p], data.bucket_seconds)])), [data, sel]);
  const inZoom = (rows) => rows.filter((r) => r.x >= z0 && r.x <= z1);
  // even time grid aligned to the server slots (pandas bins start at UTC midnight): tooltips match series points exactly
  const grid = useMemo(() => {
    const step = data.bucket_seconds * 1000, g = [];
    for (let x = Math.floor(t0 / step) * step; x <= t1; x += step) g.push({ x });
    return g;
  }, [data]);
  const tick = istTick(z1 - z0);
  const xAxis = (show) => (
    <XAxis dataKey="x" type="number" scale="time" domain={[z0, z1]} allowDataOverflow tickFormatter={tick}
      tick={show ? { fontSize: 10 } : false} height={show ? 22 : 4} minTickGap={50} axisLine={show} tickLine={show} />
  );
  const marks = (yId) => (
    <>
      {on("Alarms") && alarmX && alarmX >= z0 && alarmX <= z1 &&
        <ReferenceLine yAxisId={yId} x={alarmX} stroke="#e11d2a" strokeDasharray="4 3" strokeWidth={1.4}
          label={{ value: "alarm", fontSize: 10, fill: "#e11d2a", position: alarmX > z0 + 0.85 * (z1 - z0) ? "insideTopRight" : "insideTopLeft" }} />}
      {on("Alarms") && alarmEnd && alarmEnd >= z0 && alarmEnd <= z1 && Math.abs(alarmEnd - (alarmX || 0)) > 0.04 * (z1 - z0) &&
        <ReferenceLine yAxisId={yId} x={alarmEnd} stroke="#e11d2a" strokeDasharray="2 3" label={{ value: "end", fontSize: 10, fill: "#e11d2a", position: "insideTopRight" }} />}
    </>
  );
  const stat = (rows) => {
    const r = inZoom(rows).filter((x) => x.m != null);
    if (!r.length) return null;
    return { min: Math.min(...r.map((x) => x.lo)), max: Math.max(...r.map((x) => x.hi)), mean: r.reduce((s, x) => s + x.m, 0) / r.length, n: r.reduce((s, x) => s + (x.n || 0), 0) };
  };
  const noData = (p, i, why) => (
    <div key={p} className="tpanel empty">
      <div className="thead"><i style={{ background: PCOLORS[sel.indexOf(p)] }} /><b>{label(p)}</b>{data.meta?.[p]?.uom && <span className="muted"> ({data.meta[p].uom})</span>}</div>
      <div className="nodata">No data available for the selected range{why ? ` (${why})` : ""}</div>
    </div>
  );

  // ── stacked: one panel per parameter, each with its own axis ──
  let body;
  if (view === "stacked") {
    const withData = chosen.filter((p) => series[p]?.length);
    const ph = Math.max(110, Math.min(height, Math.floor((height + 120) / Math.max(1, withData.length))));
    body = chosen.map((p) => {
      const i = sel.indexOf(p), color = PCOLORS[i], rows = series[p];
      if (!rows?.length) return noData(p, i);
      const vis = inZoom(rows), st = stat(rows), th = data.meta?.[p]?.thresholds || [];
      const last = withData[withData.length - 1] === p;
      return (
        <div key={p} className="tpanel">
          <div className="thead"><i style={{ background: color }} /><b>{label(p)}</b>
            {data.meta?.[p]?.uom && <span className="muted"> ({data.meta[p].uom})</span>}
            {st ? <span className="tstat">min {fmt(st.min)} · mean {fmt(st.mean)} · max {fmt(st.max)} · {st.n.toLocaleString()} readings</span>
              : <span className="tstat warn">No data in the zoomed range</span>}
          </div>
          <ResponsiveContainer width="100%" height={ph + (last ? 18 : 0)}>
            <ComposedChart data={grid} syncId="aug-trend" margin={{ top: 4, right: 14, left: 0, bottom: 0 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#eef0f3" />
              {xAxis(last)}
              <YAxis yAxisId="y" width={YW} tick={{ fontSize: 10, fill: color }} domain={yDomain(vis, ["m", "lo", "hi"], th)} tickFormatter={fmt} />
              <YAxis yAxisId="v" hide domain={[0, "auto"]} />
              <Tooltip content={<Tip />} />
              {lines(rows, i, color, label(p), on, "y")}
              {th.map((t, j) => (
                <ReferenceLine key={j} yAxisId="y" y={t.value} stroke="#475569" strokeDasharray="8 4"
                  label={{ value: `${t.alert_type || "limit"} ${t.value}`, fontSize: 9, fill: "#475569", position: "insideTopRight" }} />
              ))}
              {marks("y")}
            </ComposedChart>
          </ResponsiveContainer>
        </div>
      );
    });
  } else {
    // ── overlay: one chart, every parameter on its own scale (left axis = #1, right axis = #2) ──
    const withData = chosen.filter((p) => series[p]?.length);
    body = (
      <>
        <ResponsiveContainer width="100%" height={height}>
          <ComposedChart data={grid} syncId="aug-trend" margin={{ top: 8, right: 4, left: 0, bottom: 0 }}>
            <CartesianGrid strokeDasharray="3 3" stroke="#eef0f3" />
            {xAxis(true)}
            {withData.map((p, k) => {
              const i = sel.indexOf(p);
              return <YAxis key={p} yAxisId={`y${i}`} orientation={k === 1 ? "right" : "left"} hide={k > 1} width={YW}
                tick={{ fontSize: 10, fill: PCOLORS[i] }} domain={yDomain(inZoom(series[p]), ["m", "lo", "hi"], data.meta?.[p]?.thresholds)} tickFormatter={fmt} />;
            })}
            {withData.length === 0 && <YAxis yAxisId="y0" hide />}
            <Tooltip content={<Tip />} />
            {withData.map((p) => { const i = sel.indexOf(p); return lines(series[p], i, PCOLORS[i], label(p), on, `y${i}`); })}
            {withData.length > 0 && marks(`y${sel.indexOf(withData[0])}`)}
          </ComposedChart>
        </ResponsiveContainer>
        {chosen.filter((p) => !series[p]?.length).map((p) => (
          <div key={p} className="nodata-chip"><i style={{ background: PCOLORS[sel.indexOf(p)] }} />{label(p)}: No data available for the selected range</div>
        ))}
      </>
    );
  }

  // ── variance: per parameter, variance (std dev squared) of the readings in every slot; the window's highest and lowest
  //    slot variance are marked, and the variance of the slot MAX values and of the slot MIN values is given ──
  const varOf = (a) => {
    const x = a.filter((v) => v != null && isFinite(v));
    if (x.length < 2) return null;
    const m = x.reduce((s, v) => s + v, 0) / x.length;
    return x.reduce((s, v) => s + (v - m) ** 2, 0) / (x.length - 1);
  };
  const withVar = chosen.filter((p) => series[p]?.length);
  const varianceSection = !varOn ? null : (
    <div className="vsec">
      <div className="vtitle">Variance trend: spread of the readings inside each {Math.round(data.bucket_seconds / 60) >= 1 ? `${+(data.bucket_seconds / 60).toFixed(1)} min` : `${data.bucket_seconds} s`} slot (variance = standard deviation squared)</div>
      {chosen.map((p) => {
        const i = sel.indexOf(p), color = PCOLORS[i], rows = series[p];
        if (!rows?.length) return showMain ? null : noData(p, i);
        const vis = inZoom(rows).filter((r) => r.v != null);
        const hi = vis.length ? vis.reduce((a, r) => (r.v > a.v ? r : a), vis[0]) : null;
        const lo = vis.length ? vis.reduce((a, r) => (r.v < a.v ? r : a), vis[0]) : null;
        const last = withVar[withVar.length - 1] === p;
        return (
          <div key={`v${p}`} className="tpanel vpanel">
            <div className="thead"><i style={{ background: color }} /><b>{label(p)}</b>{data.meta?.[p]?.uom && <span className="muted"> ({data.meta[p].uom}²)</span>}
              {vis.length ? (
                <span className="tstat">variance of max values {fmt(varOf(vis.map((r) => r.hi)))} · of min values {fmt(varOf(vis.map((r) => r.lo)))} ·
                  highest slot variance <b style={{ color: "#b91c1c" }}>{fmt(hi.v)}</b> ({ist(hi.x).slice(5)}) · lowest <b style={{ color: "#15803d" }}>{fmt(lo.v)}</b> ({ist(lo.x).slice(5)})</span>
              ) : <span className="tstat warn">No variance in the zoomed range</span>}
            </div>
            <ResponsiveContainer width="100%" height={last ? 138 : 120}>
              <ComposedChart data={grid} syncId="aug-trend" margin={{ top: 6, right: 14, left: 0, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#eef0f3" />
                {xAxis(last)}
                <YAxis yAxisId="y" width={YW} tick={{ fontSize: 10, fill: color }} domain={[0, "auto"]} tickFormatter={fmt} />
                <Tooltip content={<Tip />} />
                <Area data={rows} yAxisId="y" dataKey="v" name={`${label(p)} variance`} stroke={color} strokeWidth={1.6} fill={color} fillOpacity={0.14} dot={false} isAnimationActive={false} />
                {hi && <ReferenceDot yAxisId="y" x={hi.x} y={hi.v} r={4.5} fill="#e11d2a" stroke="#fff" label={{ value: "max", position: "top", fontSize: 10, fill: "#b91c1c" }} />}
                {lo && lo.x !== hi.x && <ReferenceDot yAxisId="y" x={lo.x} y={lo.v} r={4.5} fill="#16a34a" stroke="#fff" label={{ value: "min", position: "top", fontSize: 10, fill: "#15803d" }} />}
                {marks("y")}
              </ComposedChart>
            </ResponsiveContainer>
          </div>
        );
      })}
    </div>
  );

  return (
    <div className="tchart">
      {showMain && body}
      {varianceSection}
      {/* machine state + shared zoom bar (applies to every panel) */}
      {data.states?.length > 0 && (
        <div className="states" style={{ marginLeft: YW, marginRight: 14 }} title="Machine state from the data (condition column)">
          {data.states.map((s, i) => {
            const a = Math.max(utc(s.from), z0), b = Math.min(utc(s.to) + data.bucket_seconds * 1000, z1);
            if (b <= a) return null;
            return <i key={i} style={{ left: `${((a - z0) / (z1 - z0)) * 100}%`, width: `${((b - a) / (z1 - z0)) * 100}%`, background: STATE_COLOR[s.state] }}
              title={`${s.state}: ${ist(a)} to ${ist(b)} IST`} />;
          })}
        </div>
      )}
      <div className="zoombar">
        <ResponsiveContainer width="100%" height={30}>
          <ComposedChart key={zk} data={grid} margin={{ top: 0, right: 14, left: YW, bottom: 0 }}>
            <XAxis dataKey="x" hide />
            <Brush dataKey="x" height={22} stroke="#94a3b8" travellerWidth={8} tickFormatter={istTick(t1 - t0)}
              onChange={(r) => { if (r && grid[r.startIndex] && grid[r.endIndex]) setZoom(r.startIndex === 0 && r.endIndex === grid.length - 1 ? null : [grid[r.startIndex].x, grid[r.endIndex].x]); }} />
          </ComposedChart>
        </ResponsiveContainer>
        {zoom && <button className="btn sm zreset" onClick={() => { setZoom(null); setZk((k) => k + 1); }}>Reset zoom</button>}
      </div>
    </div>
  );
}
