import React, { useMemo } from "react";
import { ScatterChart, Scatter, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer } from "recharts";
import { PCOLORS, ist } from "./TrendChart.jsx";
import { pickCyclesInfo, utcMs } from "./CycleChart.jsx";

const fmt = (v) => (v == null ? "-" : Math.abs(v) >= 1000 ? Math.round(v).toLocaleString() : +Number(v).toFixed(2));
const pearson = (pts) => {
  if (pts.length < 10) return null;
  const n = pts.length, mx = pts.reduce((s, p) => s + p.x, 0) / n, my = pts.reduce((s, p) => s + p.y, 0) / n;
  let sxy = 0, sxx = 0, syy = 0;
  pts.forEach((p) => { sxy += (p.x - mx) * (p.y - my); sxx += (p.x - mx) ** 2; syy += (p.y - my) ** 2; });
  return sxx > 0 && syy > 0 ? sxy / Math.sqrt(sxx * syy) : null;
};

// X-Y view: Y parameter (vertical) against X parameter (horizontal), "y vs x".
//  per cycle: one path per cycle (the last N cycles before the alarm), both signals on the cycle's own time axis
//  otherwise: one point per time slot of the loaded window (slot means), older light -> newer dark
// Uses data that is already loaded (no request).
export default function XYChart({ data, cyc, xp, yp, perCycle, ncyc, focusMs, label }) {
  const uom = (p) => (data.meta?.[p]?.uom ? ` (${data.meta[p].uom})` : "");
  const xl = `${label(xp)}${uom(xp)}`, yl = `${label(yp)}${uom(yp)}`;
  const groups = useMemo(() => {
    if (perCycle && cyc) {
      const cs = pickCyclesInfo(cyc.cycles, ncyc, focusMs, [xp, yp]).picked;      // only cycles that have BOTH signals
      return cs.map((c, i) => ({
        key: c.start, alarm: c.alarm, o: 0.25 + 0.65 * ((i + 1) / cs.length), w: c.alarm ? 2.2 : 1.1,
        pts: c.t.map((t, k) => ({ x: c.series[xp]?.[k], y: c.series[yp]?.[k], lab: `cycle ${ist(utcMs(c.start))} IST, ${t} s into the cycle` })).filter((d) => d.x != null && d.y != null),
      }));
    }
    const bx = new Map((data.series[xp] || []).map((s) => [s.t, s.mean]));
    const rows = (data.series[yp] || []).filter((s) => bx.get(s.t) != null && s.mean != null)
      .map((s) => ({ x: bx.get(s.t), y: s.mean, t: utcMs(s.t), lab: `${ist(utcMs(s.t))} IST (slot mean)` }));
    const g = [{ key: "slots", slots: true, o: 1, w: 0.6, pts: rows.map((r, i) => ({ ...r, o: 0.25 + 0.65 * ((i + 1) / rows.length) })) }];
    if (focusMs && rows.length) {                                        // the slot nearest to the alarm trigger
      const a = rows.reduce((m, r) => (Math.abs(r.t - focusMs) < Math.abs(m.t - focusMs) ? r : m), rows[0]);
      if (Math.abs(a.t - focusMs) <= 2 * data.bucket_seconds * 1000) g.push({ key: "alarm", alarm: true, big: true, o: 1, w: 0, pts: [{ ...a, lab: `alarm trigger, ${a.lab}` }] });
    }
    return g;
  }, [data, cyc, xp, yp, perCycle, ncyc, focusMs]);
  const all = groups.filter((g) => !g.big).flatMap((g) => g.pts);
  const r = pearson(all);
  const info = perCycle && cyc ? pickCyclesInfo(cyc.cycles, ncyc, focusMs, [xp, yp]) : null;
  const missing = [xp, yp].filter((p) => !(data.series[p]?.length));
  if (!xp || !yp || xp === yp) return <div className="trend-empty">Pick two different parameters for the X–Y graph.</div>;
  if (missing.length) {
    return (
      <div className="xysec">
        {missing.map((p) => <div key={p} className="nodata-chip"><i style={{ background: PCOLORS[0] }} />{label(p)}: No data available for the selected range</div>)}
      </div>
    );
  }
  if (!all.length) return <div className="trend-empty">{perCycle && cyc ? "No cycle before the alarm has readings of both signals in this window." : "No points where both signals have readings at the same time in this window."}</div>;
  const Tip = ({ active, payload }) => (active && payload?.length ? (
    <div className="ttip"><b>{payload[0].payload.lab}</b><div>{xl}: {fmt(payload[0].payload.x)}</div><div>{yl}: {fmt(payload[0].payload.y)}</div></div>
  ) : null);
  return (
    <div className="xysec">
      <div className="cychead"><b>{label(yp)}</b> (vertical) against <b>{label(xp)}</b> (horizontal) · {all.length.toLocaleString()} points
        {perCycle && cyc ? ` from ${groups.length} cycle${groups.length === 1 ? "" : "s"}` : " (one per time slot, older light, newer dark)"}
        {r != null && <> · Pearson r = <b>{r.toFixed(2)}</b></>}
        {info && info.eligible < info.total && <b style={{ color: "#b45309" }}> · only {info.eligible} of the {info.total} cycles before the alarm in this window have readings of both signals; the others have none</b>}</div>
      <ResponsiveContainer width="100%" height={380}>
        <ScatterChart margin={{ top: 10, right: 24, left: 10, bottom: 30 }}>
          <CartesianGrid strokeDasharray="3 3" stroke="#eef0f3" />
          <XAxis type="number" dataKey="x" name={xl} domain={["auto", "auto"]} tickFormatter={fmt} tick={{ fontSize: 10 }}
            label={{ value: xl, position: "insideBottom", offset: -16, fontSize: 11, fill: "#334155" }} />
          <YAxis type="number" dataKey="y" name={yl} width={66} domain={["auto", "auto"]} tickFormatter={fmt} tick={{ fontSize: 10 }}
            label={{ value: yl, angle: -90, position: "insideLeft", offset: 4, fontSize: 11, fill: "#334155" }} />
          <Tooltip content={<Tip />} cursor={{ strokeDasharray: "3 3" }} />
          {groups.map((g) => (
            <Scatter key={g.key} data={g.pts} isAnimationActive={false}
              line={g.w ? { stroke: g.alarm ? "#e11d2a" : PCOLORS[0], strokeWidth: g.w, strokeOpacity: g.slots ? 0.18 : g.o } : false} lineType="joint"
              shape={(p) => <circle cx={p.cx} cy={p.cy} r={g.big ? 6 : g.slots ? 3 : 1.6} fill={g.alarm ? "#e11d2a" : PCOLORS[0]}
                fillOpacity={g.slots ? p.payload.o : g.big ? 1 : g.o} stroke={g.big ? "#fff" : "none"} strokeWidth={1.5} />} />
          ))}
        </ScatterChart>
      </ResponsiveContainer>
      <div className="muted small xynote">{perCycle && cyc ? "Each line is one cycle (older light, newest dark, the alarm cycle red)." : "The big red dot is the time slot of the alarm trigger."} Y against X, as in "y vs x"; use Swap to turn it around.</div>
    </div>
  );
}
