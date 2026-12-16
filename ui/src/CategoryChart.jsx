import React from "react";
import { PieChart, Pie, Cell, Tooltip, Legend, BarChart, Bar, XAxis, YAxis, CartesianGrid, ResponsiveContainer } from "recharts";
import { PCOLORS } from "./TrendChart.jsx";

const AGG = { increment: "increase", mean: "average", max: "maximum", min: "minimum", sum: "total", time: "time" };
const BY = { shift: "shift", day: "production day", hour: "hour", state: "machine state" };
const fmt = (v) => (v == null ? "-" : Math.abs(v) >= 100 ? Math.round(v).toLocaleString() : +Number(v).toFixed(3));

// Pie / bar / histogram drawn from the numbers the server computed (custom.chart). No data -> an honest message.
export default function CategoryChart({ chart, height = 320 }) {
  if (!chart) return null;
  if (chart.error) return <div className="trend-empty">{chart.error}</div>;
  if (chart.type === "hist") {
    const p = chart.params[0], u = chart.unit?.[p] || "", s = chart.stats;
    const rows = chart.bins.map((b) => ({ name: `${fmt(b.lo)} to ${fmt(b.hi)}`, count: b.count }));
    return (
      <div className="catchart">
        <div className="cat-title">Histogram of {chart.labels[p]}{u ? ` (${u})` : ""}</div>
        <ResponsiveContainer width="100%" height={height}>
          <BarChart data={rows} margin={{ top: 8, right: 16, bottom: 30, left: 8 }}>
            <CartesianGrid strokeDasharray="3 3" /><XAxis dataKey="name" interval="preserveStartEnd" angle={-20} textAnchor="end" height={50} tick={{ fontSize: 10 }} />
            <YAxis allowDecimals={false} label={{ value: "slots", angle: -90, position: "insideLeft", fontSize: 11 }} /><Tooltip />
            <Bar dataKey="count" fill={PCOLORS[0]} />
          </BarChart>
        </ResponsiveContainer>
        <div className="muted small">n {s.n} · mean {fmt(s.mean)} · median {fmt(s.median)} · min {fmt(s.min)} · max {fmt(s.max)} · 5th to 95th percentile {fmt(s.p05)} to {fmt(s.p95)}</div>
        <div className="muted small">{chart.note}</div>
      </div>
    );
  }
  const cats = chart.categories || [];
  const title = `${chart.type === "pie" ? "Pie" : "Bar"} chart: ${AGG[chart.agg] || chart.agg} by ${BY[chart.by] || chart.by}`;
  const unit = (p) => chart.unit?.[p] ? ` (${chart.unit[p]})` : "";
  return (
    <div className="catchart">
      <div className="cat-title">{title}</div>
      {chart.type === "pie" ? (
        <ResponsiveContainer width="100%" height={height}>
          <PieChart>
            <Pie data={cats.map((c) => ({ name: c.label, value: c.values[chart.params[0]] ?? 0 }))} dataKey="value" nameKey="name" outerRadius="75%"
              label={(e) => `${e.name} ${(e.percent * 100).toFixed(1)}%`}>
              {cats.map((c, i) => <Cell key={c.label} fill={PCOLORS[i % PCOLORS.length]} />)}
            </Pie><Tooltip formatter={(v) => fmt(v)} /><Legend />
          </PieChart>
        </ResponsiveContainer>
      ) : (
        <ResponsiveContainer width="100%" height={height}>
          <BarChart data={cats.map((c) => ({ name: c.label, ...c.values }))} margin={{ top: 8, right: 16, bottom: 8, left: 8 }}>
            <CartesianGrid strokeDasharray="3 3" /><XAxis dataKey="name" tick={{ fontSize: 11 }} /><YAxis /><Tooltip formatter={(v) => fmt(v)} /><Legend />
            {chart.params.map((p, i) => <Bar key={p} dataKey={p} name={chart.labels[p] + unit(p)} fill={PCOLORS[i % PCOLORS.length]} />)}
          </BarChart>
        </ResponsiveContainer>
      )}
      <table className="cat-table"><thead><tr><th>{BY[chart.by] || chart.by}</th>{chart.params.map((p) => <th key={p}>{chart.labels[p]}{unit(p)}</th>)}</tr></thead>
        <tbody>{cats.map((c) => <tr key={c.label}><td>{c.label}</td>{chart.params.map((p) => <td key={p}>{fmt(c.values[p])}</td>)}</tr>)}</tbody></table>
      {chart.note && <div className="muted small">{chart.note}</div>}
    </div>
  );
}
