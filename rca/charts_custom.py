"""
Custom graph generator, deterministic parts (no AI): which chart type did the user ask for, and the numbers of the
category charts (pie / bar) and the histogram. The AI only decides what the words mean when no type is named.

Types:  time (line over time) | cycles (cycle overlay) | xy (Y against X) | pie | bar | hist
Pie / bar: one value per category. by = shift | day | hour | state;  agg = increment | mean | max | min | sum | time.
    increment = how much a counter (production count, parts number) went up; a drop is read as a counter reset.
    time      = hours in each machine state (only with by = state).
Hist: distribution of the slot means of one parameter.
All numbers come from the slot statistics of the one raw-data read (params_data.explore), nothing is invented.
"""

from __future__ import annotations

import bisect
import math
import re
from datetime import datetime, timedelta
from typing import Optional

IST_OFFSET = timedelta(hours=5, minutes=30)
PLOTS = ("time", "cycles", "xy", "pie", "bar", "hist")
BYS = ("shift", "day", "hour", "state")
AGGS = ("increment", "mean", "max", "min", "sum", "time")

# explicit words first; the first rule that matches wins ("A vs B for 10 cycles" is an X-Y graph, not a cycle overlay)
_EXPLICIT = [
    ("pie", r"\bpie\b|\bdonut\b|\bdoughnut\b|\bshare of\b|\bproportion\b"),
    ("hist", r"\bhistogram\b|\bdistribution\b|\bfrequency\b"),
    ("bar", r"\bbar (chart|graph|plot)\b|\bbars\b|\bcolumn (chart|graph)\b|\bas a bar\b"),
    ("xy", r"\bscatter\b|\bx[\s-]?y\b|\bvs\.?\b|\bversus\b|\bagainst\b"),
    ("cycles", r"\bcycles?\b"),
    ("time", r"\bline (chart|graph|plot)\b|\btrend\b|\bover time\b|\btime series\b"),
]


def detect_chart_type(question: str) -> Optional[str]:
    """The chart type the user named in the query, or None when none is named (then the AI decides)."""
    s = (question or "").lower()
    for kind, rx in _EXPLICIT:
        if re.search(rx, s):
            return kind
    return None


def _t(s: str) -> datetime:
    return datetime.strptime(str(s)[:19], "%Y-%m-%d %H:%M:%S")


def _hm(x: str) -> int:
    h, m = x.split(":")
    return int(h) * 60 + int(m)


def _shift_of(minute: int, shifts: dict) -> str:
    for name, (a, b) in shifts.items():
        s, e = _hm(a), _hm(b)
        if e <= s:
            e += 1440
        if s <= minute < e or s <= minute + 1440 < e:
            return name
    return "?"


def build_chart(out: dict, spec: dict, labels: dict, shifts: dict) -> Optional[dict]:
    """Category / histogram data for spec['plot'] in (pie, bar, hist); None for the other types.
    shifts: {"A": ("06:00", "15:30"), ...} (IST). The production day starts with the first shift."""
    plot = spec.get("plot")
    if plot not in ("pie", "bar", "hist"):
        return None
    meta = out.get("meta") or {}
    uom = lambda p: (meta.get(p) or {}).get("uom") or ""
    params = [p for p in (spec.get("params") or []) if out["series"].get(p)]
    bucket = int(out.get("bucket_seconds") or 60)

    if plot == "hist":
        if not params:
            return {"type": "hist", "error": "No data available for the selected range for this parameter."}
        p = params[0]
        vals = sorted(r["mean"] for r in out["series"][p] if r.get("mean") is not None)
        n = len(vals)
        lo, hi = vals[0], vals[-1]
        k = max(5, min(24, int(math.sqrt(n))))
        w = (hi - lo) / k if hi > lo else 1.0
        bins = [{"lo": lo + i * w, "hi": lo + (i + 1) * w, "count": 0} for i in range(k)]
        for v in vals:
            bins[min(k - 1, int((v - lo) / w))]["count"] += 1
        q = lambda f: vals[min(n - 1, int(f * (n - 1)))]
        return {"type": "hist", "params": [p], "labels": {p: labels.get(p, p)}, "unit": {p: uom(p)},
                "bins": [{"lo": round(b["lo"], 4), "hi": round(b["hi"], 4), "count": b["count"]} for b in bins],
                "stats": {"n": n, "mean": round(sum(vals) / n, 4), "median": round(q(0.5), 4), "min": round(lo, 4), "max": round(hi, 4),
                          "p05": round(q(0.05), 4), "p95": round(q(0.95), 4)},
                "note": f"Distribution of the {bucket} s slot means of {labels.get(p, p)} (not of single readings)."}

    by = spec.get("by") if spec.get("by") in BYS else "shift"
    agg = spec.get("agg") if spec.get("agg") in AGGS else "mean"
    if agg == "time":
        by = "state"
    first = next(iter(shifts)) if shifts else "A"
    day_shift_h = _hm(shifts[first][0]) / 60 if shifts else 6.0

    states = []                                                 # (from, to + slot, state) for by = state
    for s in out.get("states") or []:
        states.append((_t(s["from"]), _t(s["to"]) + timedelta(seconds=bucket), s["state"]))
    states.sort()
    starts = [x[0] for x in states]

    def cat_of(t_utc: str) -> str:
        t = _t(t_utc)
        if by == "state":
            i = bisect.bisect_right(starts, t) - 1
            return states[i][2] if i >= 0 and t < states[i][1] else "Unknown"
        ist = t + IST_OFFSET
        if by == "shift":
            return _shift_of(ist.hour * 60 + ist.minute, shifts)
        if by == "day":
            return (ist - timedelta(hours=day_shift_h)).strftime("%Y-%m-%d")        # production day
        return f"{ist.hour:02d}:00"

    cats: dict[str, dict] = {}
    notes = []
    if agg == "time":                                          # hours per machine state, no parameter needed
        for a, b, st in states:
            cats.setdefault(st, {"time": 0.0})["time"] += (b - a).total_seconds() / 3600
        params = ["time"]
        labels = {**labels, "time": "Hours in the state"}
    else:
        if not params:
            return {"type": plot, "error": "No data available for the selected range for this parameter."}
        if plot == "pie":
            params = params[:1]
        for p in params:
            prev_max, resets = None, 0
            for r in out["series"][p]:
                if r.get("mean") is None:
                    continue
                c = cats.setdefault(cat_of(r["t"]), {})
                a = c.setdefault(p, {"sw": 0.0, "n": 0, "mx": -math.inf, "mn": math.inf, "inc": 0.0})
                a["sw"] += r["mean"] * r["n"]
                a["n"] += r["n"]
                a["mx"] = max(a["mx"], r["max"])
                a["mn"] = min(a["mn"], r["min"])
                if agg == "increment":
                    d = (r["max"] - r["min"]) if prev_max is None else (r["max"] - prev_max)
                    if d < 0:                                   # the counter dropped: it was reset, count from zero
                        d, resets = r["max"], resets + 1
                    a["inc"] += d
                    prev_max = r["max"]
            if resets:
                notes.append(f"{labels.get(p, p)}: the counter was reset {resets} time{'s' if resets > 1 else ''} in this window (counted from zero after each reset).")
        for c in cats.values():
            for p, a in list(c.items()):
                c[p] = {"mean": a["sw"] / a["n"] if a["n"] else None, "max": a["mx"], "min": a["mn"], "sum": a["sw"], "increment": a["inc"]}.get(agg)

    def order(k):
        if by == "shift":
            return list(shifts).index(k) if k in shifts else 99
        return k
    rows = []
    for k in sorted(cats, key=order):
        lab = f"Shift {k} ({shifts[k][0]}-{shifts[k][1]})" if by == "shift" and k in shifts else k
        rows.append({"label": lab, "values": {p: (None if cats[k].get(p) is None else round(cats[k][p], 3)) for p in params}})
    if not rows:
        return {"type": plot, "error": "No data available for the selected range for this parameter."}
    if plot == "pie" and any((v is not None and v < 0) for r in rows for v in r["values"].values()):
        plot = "bar"
        notes.append("A pie chart needs values that are not negative, so a bar chart is shown.")
    return {"type": plot, "by": by, "agg": agg, "params": params, "labels": {p: labels.get(p, p) for p in params},
            "unit": {p: ("h" if p == "time" else uom(p)) for p in params}, "categories": rows, "note": " ".join(notes)}


def chart_stats_for_ai(chart: Optional[dict]) -> str:
    """The numbers of a category chart / histogram for the AI explanation."""
    if not chart or chart.get("error"):
        return ""
    if chart["type"] == "hist":
        s, p = chart["stats"], chart["params"][0]
        return (f"Histogram of {chart['labels'][p]} (slot means): {s['n']} slots, mean {s['mean']}, median {s['median']}, min {s['min']}, "
                f"max {s['max']}, 5th percentile {s['p05']}, 95th percentile {s['p95']}; fullest bin {max(chart['bins'], key=lambda b: b['count'])['lo']} to "
                f"{max(chart['bins'], key=lambda b: b['count'])['hi']}.")
    lines = [f"{chart['type'].title()} chart, {chart['agg']} by {chart['by']}:"]
    for p in chart["params"]:
        vals = [(r["label"], r["values"].get(p)) for r in chart["categories"] if r["values"].get(p) is not None]
        tot = sum(v for _, v in vals)
        lines.append(f"[{chart['labels'][p]}] " + "; ".join(f"{k} {v}" + (f" ({100 * v / tot:.1f} % of {round(tot, 3)})" if chart['type'] == 'pie' and tot else "") for k, v in vals))
    if chart.get("note"):
        lines.append(chart["note"])
    return "\n".join(lines)
