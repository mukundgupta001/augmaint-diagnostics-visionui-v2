"""LIVE tests: raw parameter trend read from the real S3 locations with boto3 (read-only: list, head, range get,
S3 Select). No made-up data. The expected values were read from these files on 2026-12-15.
Needs an AWS SSO session for RCA_S3_PROFILE (default de-iot-prod-iot-pm-prod-set); skipped when it has expired:
    aws sso login --profile de-iot-prod-iot-pm-prod-set
"""
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from rca import params_data as PD  # noqa: E402
from rca.config import Settings  # noqa: E402

PROFILE = os.getenv("RCA_S3_PROFILE") or "de-iot-prod-iot-pm-prod-set"


def _live_ok() -> bool:
    try:
        import boto3
        boto3.Session(profile_name=PROFILE, region_name="ap-south-1").client("sts").get_caller_identity()
        return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _live_ok(), reason=f"no AWS session for {PROFILE} (run aws sso login)")


class Counting:
    """Wraps the real boto3 S3 client and counts the calls (to check that only the needed bytes are read)."""

    def __init__(self, c):
        self.c, self.full_gets, self.range_gets, self.selects, self.lists = c, 0, 0, 0, 0

    def get_object(self, **kw):
        if "Range" in kw:
            self.range_gets += 1
        else:
            self.full_gets += 1
        return self.c.get_object(**kw)

    def select_object_content(self, **kw):
        self.selects += 1
        return self.c.select_object_content(**kw)

    def list_objects_v2(self, **kw):
        self.lists += 1
        return self.c.list_objects_v2(**kw)


@pytest.fixture
def live(tmp_path, monkeypatch):
    s = Settings(); s.cache_dir = tmp_path; s.s3_profile = PROFILE
    PD._SRC_CACHE.clear()
    real = PD._s3(s)
    box = {}

    def make(_s):
        box["c"] = Counting(real)
        return box["c"]
    monkeypatch.setattr(PD, "_s3", make)
    return s, box


def _eq(name):
    import masters_context as mc
    e = mc.equipment(name)
    assert e, f"{name} not in the Equipment Master"
    return e


def test_mtlinki_short_window_reads_only_requested_data(live):
    """LCB_90A Spindle Insulation alarm 2026-12-11 03:36:11 UTC: insulation 4.4 MOhm in the shift A file."""
    s, box = live
    out = PD.trend(_eq("LCB_90A"), ["SpindleLeakResistData_0_path1_LCB_90A", "SpindleTemp_0_path1_LCB_90A"],
                   "2026-12-11 03:26:00", "2026-12-11 03:38:00", s)
    c = box["c"]
    assert out["layout"] == "mtlinki" and out["source"].endswith("processed_data_new/LCB/LCB_90A/")
    assert c.full_gets == 0 and c.selects >= 1                    # no whole-file download
    assert len(out["files"]) == 1 and out["files"][0]["key"].endswith("Shift_A_LCB_90A_output.csv")
    ins = out["series"]["SpindleLeakResistData_0_path1_LCB_90A"]
    assert ins and all(p["min"] == 4.4 and p["max"] == 4.4 for p in ins)
    assert ins[0]["t"] >= "2026-12-11 03:36:00"                   # first low reading 03:36:10-11
    assert out["series"]["SpindleTemp_0_path1_LCB_90A"]
    assert all("2026-12-11 03:26:00" <= p["t"] <= "2026-12-11 03:38:00" for v in out["series"].values() for p in v)


def test_no_data_parameter_is_reported_missing(live):
    """Spindle load has no readings in that window of the real file: reported, not invented."""
    s, _ = live
    out = PD.trend(_eq("LCB_90A"), ["SpindleLeakResistData_0_path1_LCB_90A", "SpindleLoad_0_path1_LCB_90A"],
                   "2026-12-11 03:26:00", "2026-12-11 03:38:00", s)
    assert "SpindleLoad_0_path1_LCB_90A" in out["missing"] and "SpindleLoad_0_path1_LCB_90A" not in out["series"]


def test_select_and_full_download_give_the_same_result(live, monkeypatch):
    s, box = live
    args = (_eq("LCB_90A"), ["SpindleLeakResistData_0_path1_LCB_90A"], "2026-12-11 03:30:00", "2026-12-11 03:40:00")
    a = PD.trend(*args, s)
    monkeypatch.setattr(PD, "USE_SELECT", False)
    s2 = Settings(); s2.cache_dir = s.cache_dir / "full"; s2.s3_profile = PROFILE
    b = PD.trend(*args, s2)
    assert box["c"].full_gets >= 1 and a["series"] == b["series"]


def test_kepware_processed_hpdc(live):
    s, _ = live
    out = PD.trend(_eq("HPDC_A11"), ["Die lock_Die Clamp Force", "Hyd Pump_Pump1 Pressure"], "2026-12-12 05:00:00", "2026-12-12 11:00:00", s)   # 60 s slots, as measured
    assert out["layout"] == "kepware_processed" and "processed_data/CAS-MP/HPDC/HPDC_A11/" in out["source"]
    assert out["series"]["Die lock_Die Clamp Force"][0]["t"] == "2026-12-12 05:00:00"
    assert out["series"]["Die lock_Die Clamp Force"][0]["mean"] == pytest.approx(83.4167, abs=0.01)


def test_kepware_robot(live):
    s, _ = live
    out = PD.trend(_eq("Robot_JCH_150A"), ["Cartesian_Position_X"], "2026-12-12 05:00:00", "2026-12-12 06:00:00", s)
    assert out["layout"] == "kepware_robot" and out["series"]["Cartesian_Position_X"][0]["mean"] == 2665.0


def test_kepware_per_tag_fallback(live):
    """HPDC_B3: processed_data folder has no readings of these tags; the per-tag folders (UTC 'Z') have them."""
    s, _ = live
    out = PD.trend(_eq("HPDC_B3"), ["1st Step Ejector Pos", "ACC1 Regulation Pressure"], "2026-12-14 05:00:00", "2026-12-14 11:00:00", s)
    assert "kepware_tag" in out["layout"] and "HPDC/HPDC_B3/" in out["source"]
    assert out["series"]["1st Step Ejector Pos"][0]["mean"] == 15.0
    assert out["series"]["ACC1 Regulation Pressure"][0]["mean"] == 135.0


def test_window_caps(live):
    s, _ = live
    with pytest.raises(PD.ParamDataError, match="30 days"):                 # custom window: max 30 days
        PD.trend(_eq("LCB_90A"), ["SpindleTemp_0_path1_LCB_90A"], "2026-11-01 00:00:00", "2026-12-11 01:00:00", s)


def test_multi_day_window_merges_files_exactly(live):
    """3 days of LCB_90A insulation + temperature: every slot count adds up to the readings and min <= mean <= max."""
    s, box = live
    out = PD.trend(_eq("LCB_90A"), ["SpindleLeakResistData_0_path1_LCB_90A", "SpindleTemp_0_path1_LCB_90A"],
                   "2026-12-09 00:00:00", "2026-12-12 00:00:00", s)
    assert out["bucket_seconds"] == 600 and len(out["files"]) >= 6
    for p, pts in out["series"].items():
        assert pts and all(x["min"] <= x["mean"] <= x["max"] and x["n"] > 0 for x in pts)
        assert [x["t"] for x in pts] == sorted(x["t"] for x in pts) and len({x["t"] for x in pts}) == len(pts)   # no duplicate slots
    assert box["c"].full_gets == 0


def test_agg_matches_pandas():
    """The per-file merge gives the same mean / std / min / max as one pandas resample (values around 3e7 like encoder counts)."""
    import numpy as np
    import pandas as pd
    rng = np.random.default_rng(1)
    ts = pd.date_range("2026-12-11 00:00:00", periods=20000, freq="500ms")
    v = 30264880 + rng.normal(0, 3, len(ts))
    df = pd.DataFrame({"timestamp": ts, "x": v})
    a = PD._Agg(60)
    for part in (df.iloc[:7777], df.iloc[7777:15000], df.iloc[15000:]):           # slots straddle the file boundaries
        a.add(part, ["x"])
    got = {r["t"]: r for r in a.series("x")}
    exp = df.set_index("timestamp")["x"].resample("60s").agg(["min", "max", "mean", "std", "count"])
    for t, r in exp.iterrows():
        g = got[t.strftime("%Y-%m-%d %H:%M:%S")]
        assert g["n"] == r["count"] and g["min"] == pytest.approx(r["min"], abs=1e-3) and g["max"] == pytest.approx(r["max"], abs=1e-3)
        assert g["mean"] == pytest.approx(r["mean"], abs=1e-3) and g["std"] == pytest.approx(r["std"], abs=2e-3)


def test_stats_for_ai_from_real_data(live):
    s, _ = live
    out = PD.trend(_eq("LCB_90A"), ["SpindleLeakResistData_0_path1_LCB_90A"], "2026-12-11 02:36:00", "2026-12-11 03:42:00", s)
    txt = PD.stats_for_ai(out, "2026-12-11 03:36:11", {"SpindleLeakResistData_0_path1_LCB_90A": "SPINDLE MOTOR INSULATION DATA"})
    assert "SPINDLE MOTOR INSULATION DATA" in txt and "max 4.4" in txt and "last hour before the alarm" in txt


def test_custom_trend_ranks_named_signals_first():
    """Uses the real Parameter Master of LCB_90A (337 parameters)."""
    import masters_context as mc
    from rca.custom_trend import _rank
    rows = [{"name": r["parameter_name"], "display_name": r["display_name"]} for r in mc._by_equipment("parameter")["1KCLCBMAC00090A"]]
    r = _rank(rows, "Show spindle insulation and spindle temperature for the 10 days before the alarm")
    top = [x["display_name"] for x in r[:4]]
    assert any("INSULATION" in t for t in top) and any("TEMPERATURE OF SPINDLE" in t for t in top)


def test_cycles_from_preprocessed_cycle_columns(live):
    """HPDC_A11 on 2026-12-12: cycle_start_time / cycle_end_time columns. The first cycle runs 00:05:44.443 to 00:11:25.231."""
    s, box = live
    out = PD.cycles(_eq("HPDC_A11"), ["Die lock_Die Clamp Force"], "2026-12-12 00:00:00", "2026-12-12 06:00:00", s,
                    focus_utc="2026-12-12 00:12:00", max_cycles=5)
    assert out["mode"] == "cycle_columns" and out["n_total"] >= 20 and len(out["cycles"]) == 5
    assert box["c"].full_gets == 0
    first = out["cycles"][0]
    assert first["start"] == "2026-12-12 00:05:44.443" and first["end"] == "2026-12-12 00:11:25.231"
    assert first["dur"] == pytest.approx(340.79, abs=0.01)
    vals = first["series"]["Die lock_Die Clamp Force"]                                        # one common time axis t per cycle
    assert len(first["t"]) == len(vals) and 0 < len(vals) <= 160 and first["t"][0] >= 0 and first["t"][-1] <= first["dur"]
    alarm = [c for c in out["cycles"] if c["alarm"]]
    assert len(alarm) == 1 and alarm[0]["start"] == "2026-12-12 00:11:35.673"                 # the cycle that contains the trigger
    assert [c["start"] for c in out["cycles"]] == sorted(c["start"] for c in out["cycles"])


def test_cycles_derived_from_running_state_for_cnc(live):
    """Fanuc CNC files have no cycle columns: a cycle = a run of condition OPERATE (>= 5 s)."""
    s, _ = live
    out = PD.cycles(_eq("LCB_90A"), ["SpindleTemp_0_path1_LCB_90A"], "2026-12-11 09:45:00", "2026-12-11 18:29:00", s, max_cycles=8)
    assert out["mode"] == "operate_segments" and out["n_total"] >= 50 and 1 < len(out["cycles"]) <= 8
    assert all(c["dur"] >= 5 and c["series"] for c in out["cycles"])


def test_cycles_limits(live):
    s, _ = live
    with pytest.raises(PD.ParamDataError, match="48 hours"):
        PD.cycles(_eq("LCB_90A"), ["SpindleTemp_0_path1_LCB_90A"], "2026-12-09 00:00:00", "2026-12-11 12:00:00", s)
    with pytest.raises(PD.ParamDataError, match="per-tag"):
        PD.cycles(_eq("Main Body Shuttle"), ["Effective Load Torque Axis 1"], "2026-12-14 05:00:00", "2026-12-14 11:00:00", s)


def test_explore_reads_once_for_time_and_cycles(live):
    """GENERATE = one read: the time trend and the cycles come from the same S3 Select (no second pass)."""
    s, box = live
    ps = ["SpindleTemp_0_path1_LCB_90A", "SpindleLoad_0_path1_LCB_90A"]
    out = PD.explore(_eq("LCB_90A"), ps, "2026-12-11 09:45:00", "2026-12-11 18:29:00", s, focus_utc="2026-12-11 17:32:00", max_cycles=30)
    assert out["series"] and out["cycles"]["mode"] == "operate_segments" and 0 < len(out["cycles"]["cycles"]) <= 30
    assert box["c"].selects == len(out["files"]) and box["c"].full_gets == 0
    c0 = out["cycles"]["cycles"][0]
    assert all(len(v) == len(c0["t"]) for v in c0["series"].values())                          # aligned: ready for an X-Y plot
    long = PD.explore(_eq("LCB_90A"), ps, "2026-12-06 00:00:00", "2026-12-11 00:00:00", s)
    assert long["series"] and "48 hours" in long["cycles"]["unavailable"]


def test_cycle_stats_for_ai_has_correlation(live):
    from rca import custom_trend as CT
    s, _ = live
    ps = ["SpindleLoad_0_path1_LCB_90A", "SpindleTemp_0_path1_LCB_90A"]
    out = PD.explore(_eq("LCB_90A"), ps, "2026-12-11 09:45:00", "2026-12-11 18:29:00", s, focus_utc="2026-12-11 17:32:00")
    spec = {"params": ps, "plot": "xy", "x": ps[1], "y": ps[0], "cycles": 10}
    txt = CT.cycle_stats_for_ai(out, spec, {p: p for p in ps}, "2026-12-11 17:32:00")
    assert "Cycles plotted: " in txt and "Pearson correlation r = " in txt and ps[0] in txt


# ── custom graph generator: chart type from the words, category charts and histograms from real data ──────────────
from rca import charts_custom as CC  # noqa: E402

SHIFTS = {"A": ("06:00", "15:30"), "B": ("15:30", "00:00"), "C": ("00:00", "06:00")}


def test_chart_type_is_read_from_the_words():
    cases = {
        "pie chart of production count by shift": "pie", "show the share of time idle": "pie",
        "spindle load vs spindle temperature for 15 cycles": "xy", "scatter of load against position": "xy",
        "overlay the last 10 cycles of servo load": "cycles", "histogram of spindle load": "hist", "distribution of temperature": "hist",
        "bar chart of parts per day": "bar", "show the trend of temperature": "time",
        "pressure in bar for the last day": None,            # "bar" the unit is not a bar chart
        "spindle temperature": None, "": None,
    }
    for q, want in cases.items():
        assert CC.detect_chart_type(q) == want, q


def _count_param(name):
    return {"HPDC_A11": "Machine_Total Production"}[name]


def test_pie_of_production_count_by_shift(live):
    """HPDC_A11 'Machine_Total Production' (a production counter), one IST production day, split by shift."""
    s, _ = live
    p = _count_param("HPDC_A11")
    out = PD.explore(_eq("HPDC_A11"), [p], "2026-12-11 00:30:00", "2026-12-12 00:30:00", s)
    out["meta"] = {p: {"uom": ""}}
    ch = CC.build_chart(out, {"plot": "pie", "params": [p], "by": "shift", "agg": "increment"}, {p: "Total production"}, SHIFTS)
    assert ch["type"] == "pie" and ch["by"] == "shift" and [c["label"][:7] for c in ch["categories"]] == ["Shift A", "Shift B", "Shift C"]
    vals = [c["values"][p] for c in ch["categories"]]
    assert all(v is not None and v >= 0 for v in vals)
    series = out["series"][p]
    total = sum(vals)
    assert total == pytest.approx(series[-1]["max"] - series[0]["min"], abs=1.0) or "reset" in ch["note"]   # increments add up to the counter rise


def test_state_share_by_time(live):
    s, _ = live
    ps = ["SpindleTemp_0_path1_LCB_90A"]
    out = PD.explore(_eq("LCB_90A"), ps, "2026-12-11 01:00:00", "2026-12-11 18:30:00", s)
    ch = CC.build_chart(out, {"plot": "pie", "params": ps, "by": "state", "agg": "time"}, {ps[0]: "Spindle temperature"}, SHIFTS)
    assert ch["agg"] == "time" and ch["by"] == "state" and {c["label"] for c in ch["categories"]} >= {"Running", "Idle"}
    total = sum(c["values"]["time"] for c in ch["categories"])
    assert 14.0 <= total <= 17.6                                      # hours covered by the two shift files (17.5 h)
    assert "Hours in each state" not in ch["note"]


def test_histogram_and_hour_bars(live):
    s, _ = live
    ps = ["SpindleTemp_0_path1_LCB_90A"]
    out = PD.explore(_eq("LCB_90A"), ps, "2026-12-11 01:00:00", "2026-12-11 18:30:00", s)
    h = CC.build_chart(out, {"plot": "hist", "params": ps}, {ps[0]: "Spindle temperature"}, SHIFTS)
    assert sum(b["count"] for b in h["bins"]) == h["stats"]["n"] == len(out["series"][ps[0]])
    assert h["stats"]["min"] <= h["stats"]["median"] <= h["stats"]["max"]
    b = CC.build_chart(out, {"plot": "bar", "params": ps, "by": "hour", "agg": "max"}, {ps[0]: "Spindle temperature"}, SHIFTS)
    assert b["type"] == "bar" and all(c["label"].endswith(":00") for c in b["categories"]) and len(b["categories"]) >= 8
    assert CC.chart_stats_for_ai(h).startswith("Histogram of") and "Bar chart, max by hour" in CC.chart_stats_for_ai(b)




def test_raw_readings_keep_slot_extremes(live):
    """The Raw Data line: real readings (M4 per slot). Every slot's lowest and highest reading must be among them,
    with a timestamp inside that slot, and a short window keeps every reading."""
    s, _ = live
    p = "ServoCurrentPer_1_path1_TCH_250C"
    out = PD.explore(_eq("TCH_250C"), [p], "2026-12-02 08:55:00", "2026-12-02 10:00:00", s)
    raw, ser, b = out["raw"][p], out["series"][p], out["bucket_seconds"]
    assert raw and ser and len(raw) <= 4 * len(ser)
    assert [r[0] for r in raw] == sorted(r[0] for r in raw)
    from datetime import datetime, timezone
    for slot in ser:
        a = int(datetime.strptime(slot["t"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp() * 1000)
        vals = [v for t, v in raw if a <= t < a + b * 1000]
        assert vals, slot["t"]
        assert min(vals) == pytest.approx(slot["min"]) and max(vals) == pytest.approx(slot["max"]), slot["t"]
    short = PD.explore(_eq("TCH_250C"), [p], "2026-12-02 09:50:00", "2026-12-02 09:51:00", s)
    assert len(short["raw"][p]) == sum(x["n"] for x in short["series"][p])      # 1 s slots: every reading kept



def test_value_check_before_after_alarm(live):
    """After-the-alarm value check: every reading lands on exactly one side of the alarm, state hours are real time
    (not more than the window), and the newest reading is reported."""
    s, _ = live
    p = "McnPos_1_path1_TCH_250C"
    focus = "2026-12-02 09:55:25"
    out = PD.explore(_eq("TCH_250C"), [p], "2026-12-01 09:55:00", "2026-12-04 09:55:00", s, focus_utc=focus)
    sp = out["split"]
    assert sp and sp["focus_utc"] == focus
    b, a = sp["before"], sp["after"]
    assert b["params"][p]["n"] + a["params"][p]["n"] == sum(x["n"] for x in out["series"][p])
    assert b["to_utc"] < focus <= a["from_utc"]
    hours = sum(b["state_hours"].values()) + sum(a["state_hours"].values())
    assert 0 < hours <= 72.1
    assert abs(sum(b["state_share"].values()) - 100) < 0.5
    assert out["last_reading_utc"] == a["to_utc"]
    no_focus = PD.explore(_eq("TCH_250C"), [p], "2026-12-01 09:55:00", "2026-12-01 12:00:00", s)
    assert no_focus["split"] is None


def test_mcmp2_gantry_signals_from_s3(live):
    """MC-MP2 gantry NCA_GL3: the Parameter Master lists PLC fault bits only, S3 records servo load and axis position.
    The selector must offer the S3 signals (marked has_data) and GENERATE must plot them."""
    s, _ = live
    from rca import api as A
    r = A.parameters("EGNNCAGKN000GL3")
    assert r["s3_checked"] and r["with_data"] > 0
    s3sig = [x["name"] for x in r["rows"] if x["source"] == "s3"]
    assert any("SERVO_LOAD" in n.upper() or "SERVO LOAD" in n.upper() for n in s3sig), s3sig[:10]
    p = next(n for n in s3sig if n.upper().endswith("X_LEVEL_SERVO_LOAD"))
    eq_id, eq, known = A._machine("EGNNCAGKN000GL3")
    assert p in known
    out = PD.explore(eq, [p], "2026-12-15 00:00:00", "2026-12-15 12:00:00", s)
    assert out["series"][p] and out["raw"][p]
