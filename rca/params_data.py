"""
Raw parameter data for the RCA screen trend ("GENERATE", and the Opus custom trend). Read-only from S3.

Layouts (paths from the use-case KBs; checked against S3 on 2026-12-15):
  mtlinki      s3://de-iot-prod-s3-augmaint-mtlinki-data/processed_data_new/<line>/<machine>/<Y>/<M>/<D>/Shift_<A|B|C>_<machine>_output.csv
               Fanuc CNC (SPIM, SIM, SHM, AHM, SAM, ...). 797 active machines.
  kepware_processed  s3://de-iot-prod-s3-augmaint-kepware-augmaint/processed_data/<shop>/<line>/<machine>/<Y>/<M>/<D>/*_output.csv
               HPDC (VSHM, LHM, CHPM, HEV), MC-MP2 NCA/OCA (PGAN), WS jigs (JCS, IMHM). 35 machines.
  kepware_robot      .../Robot_Pre_Processed/<shop>/<line>/<machine>/<Y>/<M>/<D>/<machine>_output.csv (RAHM). 35 machines.
  kepware_tag  s3://de-iot-prod-s3-augmaint-kepware-augmaint/<line|shop>/<machine>/<tag>/<Y>/<M>/<D>/<machine>_<tag>.csv
               one folder per tag; rows = value held from start_time to end_time (UTC, ISO 'Z'). 283 machines
               (Tie bar, Door servo, shuttles, furnaces, paint, forging ...).
All wide files: one row every 0.5 s, timestamps UTC (mtlinki checked against alarm times; kepware_processed checked
against the per-tag UTC files: 35/35 values match as UTC, 9/19 as IST). Column names differ per file and per source, so
parameters are matched by a normalised name (Parameter Master name, with or without the machine name).
Machines with no folder in any layout get a plain "not mapped" message (681 active machines on 2026-12-15).
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import pickle
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from .config import Settings

logger = logging.getLogger("rca.params_data")

MTL = os.getenv("RCA_PARAM_BUCKET", "de-iot-prod-s3-augmaint-mtlinki-data")
# Folder in front of every data path, e.g. "ai-diagnostic/" when the data was copied into a dev bucket next to other data.
DATA_PREFIX = os.getenv("RCA_DATA_PREFIX", "")
KEP = os.getenv("RCA_KEPWARE_BUCKET", "de-iot-prod-s3-augmaint-kepware-augmaint")
MAX_SPAN_H = int(os.getenv("RCA_PARAM_MAX_SPAN_H", "720"))         # GENERATE: custom range up to 30 days (2026-12-15)
MAX_SPAN_CUSTOM_H = int(os.getenv("RCA_PARAM_MAX_CUSTOM_H", "264"))  # Opus custom trend: 10 days before + 1 day after
MAX_PARAMS = 4
TARGET_POINTS = 600
STATE = {"OPERATE": "Running", "ALARM": "Breakdown", "EMERGENCY": "Breakdown", "STOP": "Idle", "SUSPEND": "Idle",
         "DISCONNECT": "Disconnected"}
_LOCK = threading.Lock()
_SRC_CACHE: dict = {}


class ParamDataError(Exception):
    pass


def _N(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _s3(s: Settings):
    import boto3
    from botocore.config import Config
    sess = boto3.Session(profile_name=s.s3_profile, region_name=s.region) if s.s3_profile else boto3.Session(region_name=s.region)
    # the office proxy sometimes drops a connection under parallel reads: retry more, wait longer, allow the 4 parallel readers
    return sess.client("s3", config=Config(retries={"max_attempts": 10, "mode": "standard"}, connect_timeout=20, read_timeout=120, max_pool_connections=16))


def _dirs(s3, bucket: str, prefix: str) -> list[str]:
    out, tok = [], None
    while True:
        kw = dict(Bucket=bucket, Prefix=prefix, Delimiter="/")
        if tok:
            kw["ContinuationToken"] = tok
        r = s3.list_objects_v2(**kw)
        out += [x["Prefix"][len(prefix):].rstrip("/") for x in r.get("CommonPrefixes", [])]
        tok = r.get("NextContinuationToken")
        if not tok:
            return out


# ── file index: one listing per day folder, remembered ────────────────────────────────────────────────
_LS_CACHE: dict = {}
_LS_LOCK = threading.Lock()


def ls_files(s3, s: Settings, bucket: str, prefix: str) -> list[dict]:
    """Files of one day folder ({Key, Size, ETag}). A day that is over never changes, so its listing is kept for 24 h
    (memory and disk); today and yesterday are re-listed after 2 minutes. Saves one S3 call per day of every window."""
    ttl = 120 if _recent_day(prefix) else 86400
    k = f"{bucket}/{prefix}"
    with _LS_LOCK:
        hit = _LS_CACHE.get(k)
        if hit is None:
            hit = _ls_disk(s).get(k)
        if hit and time.time() - hit[0] < ttl:
            _LS_CACHE[k] = hit
            return hit[1]
    got = [{"Key": o["Key"], "Size": o["Size"], "ETag": o["ETag"], "LastModified": o["LastModified"].isoformat()}      # ISO text sorts like a date
           for o in s3.list_objects_v2(Bucket=bucket, Prefix=prefix).get("Contents", [])]
    with _LS_LOCK:
        _LS_CACHE[k] = (time.time(), got)
        _ls_disk(s)[k] = (time.time(), got)
        _ls_save(s)
    return got


_LS_DISK: dict = {}


def _ls_disk(s: Settings) -> dict:
    if not _LS_DISK:
        fp = _cache_dir(s) / "_listing.json"
        try:
            _LS_DISK.update({k: tuple(v) for k, v in json.loads(fp.read_text(encoding="utf-8")).items()})
        except (OSError, ValueError):
            pass
    return _LS_DISK


def _ls_save(s: Settings) -> None:
    d = _LS_DISK
    if len(d) > 40000:                                    # keep the file small
        for k in sorted(d, key=lambda x: d[x][0])[:10000]:
            d.pop(k, None)
    try:
        (_cache_dir(s) / "_listing.json").write_text(json.dumps(d), encoding="utf-8")
    except OSError:
        pass


def _recent_day(prefix: str) -> bool:
    m = re.search(r"/(\d{4})/(\d{1,2})/(\d{1,2})/$", prefix)
    if not m:
        return True
    try:
        day = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return True
    return day >= datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=2)


def _cache_dir(s: Settings):
    d = s.cache_dir / "params"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ── 1. where is the machine's data? ──────────────────────────────────────────
def resolve_sources(s3, equipment: dict, s: Settings) -> list[dict]:
    """All KB layouts that have a folder for the machine, in order (wide files first, per-tag last). Folder names are
    matched without case / punctuation (Jig_8110 = JIG_8110). Cached per machine for 24 h (memory + _sources.json)."""
    eid = (equipment.get("equipment_id") or equipment.get("equipment_name") or "").upper()
    hit = _SRC_CACHE.get(eid)
    if hit and time.time() - hit[0] < (86400 if hit[1] else 3600):
        return hit[1]
    fp = _cache_dir(s) / "_sources.json"
    disk = {}
    if fp.exists():
        try:
            disk = json.loads(fp.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            disk = {}
    # a found folder is kept for 24 h; "no folder" only for 1 h (data for a new machine may arrive)
    if eid in disk and isinstance(disk[eid].get("src"), list) and time.time() - disk[eid]["ts"] < (86400 if disk[eid]["src"] else 3600):
        _SRC_CACHE[eid] = (disk[eid]["ts"], disk[eid]["src"])
        return disk[eid]["src"]
    name = (equipment.get("equipment_name") or "").strip()
    line, shop = (equipment.get("line_name") or "").strip(), (equipment.get("shop_name") or "").strip()
    want = _N(name)
    cands = []
    if line:
        cands.append(("mtlinki", "wide", MTL, f"{DATA_PREFIX}processed_data_new/{line}/"))
    if shop and line:
        cands += [("kepware_processed", "wide", KEP, f"{DATA_PREFIX}processed_data/{shop}/{line}/"),
                  ("kepware_robot", "wide", KEP, f"{DATA_PREFIX}Robot_Pre_Processed/{shop}/{line}/")]
    for top in dict.fromkeys([line, shop]):
        if top:
            cands.append(("kepware_tag", "tag", KEP, f"{DATA_PREFIX}{top}/"))
    src, failed = [], 0
    for kind, layout, bucket, parent in cands:
        try:
            m = next((d for d in _dirs(s3, bucket, parent) if _N(d) == want), None)
        except Exception as e:                       # no access, expired login, network
            logger.warning("resolve %s %s: %s", bucket, parent, e)
            failed += 1
            continue
        if m:
            src.append({"kind": kind, "layout": layout, "bucket": bucket, "prefix": f"{parent}{m}/", "folder": m})
    if failed and not src:
        # a lookup that could not list S3 is NOT "no folder": never remember it, so the next request tries again
        raise ParamDataError(f"Could not list the raw data folders of {name} in S3 ({failed} of {len(cands)} lookups failed: "
                             "no access or the AWS login expired). Please try again.")
    _SRC_CACHE[eid] = (time.time(), src)
    disk[eid] = {"ts": time.time(), "src": src}
    try:
        fp.write_text(json.dumps(disk), encoding="utf-8")
    except OSError:
        pass
    return src


_COL_CACHE: dict = {}


def available_columns(s3, equipment: dict, s: Settings) -> list[str]:
    """Signals the machine actually records in S3: the header of its newest wide file (per wide layout) and its per-tag
    folder names. Timestamp / cycle / state columns are left out. Cached per machine for 6 h (memory + _columns.json).
    Needed because for some machines (for example the MC-MP2 gantries) the Parameter Master lists PLC fault bits while
    S3 records servo load and axis position under other names."""
    eid = (equipment.get("equipment_id") or equipment.get("equipment_name") or "").upper()
    hit = _COL_CACHE.get(eid)
    if hit and time.time() - hit[0] < 6 * 3600:
        return hit[1]
    fp = _cache_dir(s) / "_columns.json"
    try:
        disk = json.loads(fp.read_text(encoding="utf-8")) if fp.exists() else {}
    except (OSError, json.JSONDecodeError):
        disk = {}
    if eid in disk and time.time() - disk[eid]["ts"] < 6 * 3600:
        _COL_CACHE[eid] = (disk[eid]["ts"], disk[eid]["cols"])
        return disk[eid]["cols"]
    skip = {"timestamp", "time", "date", "condition", "operate", "cycle_start_time", "cycle_end_time", "none"}
    cols: list[str] = []
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for src in resolve_sources(s3, equipment, s):
        if src["layout"] == "tag":
            cols += _dirs(s3, src["bucket"], src["prefix"])
            continue
        newest = None
        for back in range(0, 4):                     # newest file of the last few days, else of the whole folder
            d = now - timedelta(days=back)
            got = [o for o in ls_files(s3, s, src["bucket"], f"{src['prefix']}{d.year}/{d.month}/{d.day}/")
                   if o["Key"].endswith(".csv")]
            if got:
                newest = max(got, key=lambda o: o["LastModified"])
                break
        if newest is None:
            got = [o for o in s3.list_objects_v2(Bucket=src["bucket"], Prefix=src["prefix"], MaxKeys=1000).get("Contents", []) if o["Key"].endswith(".csv")]
            newest = max(got, key=lambda o: o["LastModified"]) if got else None
        if newest is not None:
            cols += _file_meta(s3, s, src["bucket"], newest["Key"], newest["ETag"].strip('"'), newest["Size"])["header"]
    out = list(dict.fromkeys(c.strip() for c in cols if c and c.strip() and c.strip().lower() not in skip))
    if not out:                                           # nothing found: do not remember it, try again next time
        return out
    _COL_CACHE[eid] = (time.time(), out)
    disk[eid] = {"ts": time.time(), "cols": out}
    try:
        fp.write_text(json.dumps(disk), encoding="utf-8")
    except OSError:
        pass
    return out


def _match_col(cols: list[str], param: str, machine: str) -> Optional[str]:
    """Parameter Master name -> file column: exact, or with the machine name before / after, ignoring case and
    punctuation ('AbsPos_3_path1_LCB_90A', 'NCA_GL1_X_AXIS_POSITION', '1stStepEjectorPos' = '1st Step Ejector Pos')."""
    if param in cols:
        return param
    p, m = _N(param), _N(machine)
    keys = {p, p + m, m + p}
    if p.endswith(m):
        keys.add(p[: -len(m)])
    if p.startswith(m):
        keys.add(p[len(m):])
    for c in cols:
        if _N(c) in keys:
            return c
    return None


# ── 2. read files (cached by S3 ETag) ────────────────────────────────────────
def _cached(s: Settings, key: str, etag: str, cols: list[str], loader):
    h = hashlib.sha256(f"{key}|{etag}|{','.join(sorted(cols))}".encode()).hexdigest()[:24]
    p = _cache_dir(s) / f"{h}.pkl"
    if p.exists():
        with p.open("rb") as f:
            return pickle.load(f)
    df = loader()
    tmp = p.with_suffix(".tmp")
    with tmp.open("wb") as f:
        pickle.dump(df, f)
    tmp.replace(p)
    return df


_TS_RE = re.compile(rb"(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})")
USE_SELECT = os.getenv("RCA_S3_SELECT", "1") not in ("0", "false", "no")
_META_LOCK = threading.Lock()


def _file_meta(s3, s: Settings, bucket: str, key: str, etag: str, size: int) -> dict:
    """Header + first / last timestamp of a time-ordered CSV from two small range reads (cached by ETag)."""
    fp = _cache_dir(s) / "_filemeta.json"
    with _META_LOCK:
        meta = json.loads(fp.read_text(encoding="utf-8")) if fp.exists() else {}
    k = f"{bucket}/{key}|{etag}"
    if k in meta:
        return meta[k]
    head = s3.get_object(Bucket=bucket, Key=key, Range="bytes=0-65535")["Body"].read()
    tail = s3.get_object(Bucket=bucket, Key=key, Range=f"bytes={max(0, size - 8192)}-{size - 1}")["Body"].read() if size > 65536 else head
    header = head.split(b"\n", 1)[0].decode("utf-8", "replace").strip().split(",")
    first = _TS_RE.search(head.split(b"\n", 1)[1] if b"\n" in head else b"")
    lasts = _TS_RE.findall(tail)
    m = {"header": header, "first": first.group(1).decode().replace("T", " ") if first else None,
         "last": lasts[-1].decode().replace("T", " ") if lasts else None}
    with _META_LOCK:
        meta = json.loads(fp.read_text(encoding="utf-8")) if fp.exists() else {}
        meta[k] = m
        if len(meta) > 20000:                       # keep the file small
            meta = dict(list(meta.items())[-10000:])
        fp.write_text(json.dumps(meta), encoding="utf-8")
    return m


def _q(c: str) -> str:
    return '"' + c.replace('"', '""') + '"'


def _select(s3, bucket: str, key: str, cols: list[str], tcol: str, t0: Optional[datetime], t1: Optional[datetime]) -> bytes:
    """S3 Select: only the wanted columns (and, for a short window, only the rows in it). Timestamps are ISO-like
    strings, so a string comparison is a time comparison."""
    expr = "SELECT " + ", ".join(f"s.{_q(c)}" for c in cols) + " FROM S3Object s"
    if t0 and t1:
        expr += f" WHERE s.{_q(tcol)} >= '{t0:%Y-%m-%d %H:%M:%S}' AND s.{_q(tcol)} <= '{t1:%Y-%m-%d %H:%M:%S}.999'"
    r = s3.select_object_content(Bucket=bucket, Key=key, ExpressionType="SQL", Expression=expr,
                                 InputSerialization={"CSV": {"FileHeaderInfo": "USE", "AllowQuotedRecordDelimiter": False}},
                                 OutputSerialization={"CSV": {}})
    out = bytearray()
    for ev in r["Payload"]:
        if "Records" in ev:
            out += ev["Records"]["Payload"]
    return bytes(out)


def _read_wide_window(s3, s, bucket, key, etag, size, params, machine, t0, t1, meta, extra=()):
    """Only the requested parameters (+ time, machine state) of one file. Short windows: S3 Select with a time filter
    (a few KB back, not cached). Long windows: S3 Select of the columns for the whole file (cached by ETag).
    Falls back to a full download if S3 Select is not available."""
    import pandas as pd
    header = meta["header"]
    tcol = "timestamp" if "timestamp" in header else ("time" if "time" in header else header[0])
    ren = {tcol: "timestamp"}
    if "condition" in header:
        ren["condition"] = "condition"
    for p in params:
        c = _match_col(header, p, machine)
        if c and c not in ren:
            ren[c] = p
    if len(ren) == 1 + ("condition" in ren):       # none of the parameters is in this file
        return pd.DataFrame(columns=["timestamp"])
    for c in extra:                                 # extra columns kept as they are (cycle_start_time ...)
        if c in header and c not in ren:
            ren[c] = c
    cols = list(ren)

    def parse(raw: bytes):
        df = pd.read_csv(io.BytesIO(raw), header=None, names=[ren[c] for c in cols], low_memory=False)
        df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce")
        for p in params:
            if p in df:
                df[p] = pd.to_numeric(df[p], errors="coerce")
        return df.dropna(subset=["timestamp"])

    short = False
    if meta.get("first") and meta.get("last"):
        span = (_ts(meta["last"]) - _ts(meta["first"])).total_seconds() or 1
        short = (t1 - t0).total_seconds() < 0.5 * span
    if USE_SELECT:
        try:
            if short:
                return parse(_select(s3, bucket, key, cols, tcol, t0, t1))
            return _cached(s, key, etag, ["sel"] + cols, lambda: parse(_select(s3, bucket, key, cols, tcol, None, None)))
        except Exception as e:                      # S3 Select disabled / not allowed -> full download
            logger.info("S3 Select not used for %s: %s", key, str(e)[:120])
    return _read_wide(s3, s, bucket, key, etag, params, machine)


def _read_wide(s3, s, bucket, key, etag, params, machine):
    """Full download fallback -> DataFrame[timestamp, condition?, <param>...] renamed to Parameter Master names."""
    import pandas as pd

    def load():
        body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
        header = body[:body.index(b"\n")].decode("utf-8", "replace").strip().split(",")
        tcol = "timestamp" if "timestamp" in header else ("time" if "time" in header else header[0])
        ren = {tcol: "timestamp"}
        if "condition" in header:
            ren["condition"] = "condition"
        for p in params:
            c = _match_col(header, p, machine)
            if c and c not in ren:
                ren[c] = p
        df = pd.read_csv(io.BytesIO(body), usecols=list(ren), low_memory=False).rename(columns=ren)
        df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce")
        for p in params:
            if p in df:
                df[p] = pd.to_numeric(df[p], errors="coerce")
        return df.dropna(subset=["timestamp"])
    return _cached(s, key, etag, params + [machine], load)


def _read_tag(s3, s, bucket, key, etag, param):
    """Per-tag file: each row = value held from start_time to end_time (UTC 'Z') -> two points per row."""
    import pandas as pd

    def load():
        t = pd.read_csv(io.BytesIO(s3.get_object(Bucket=bucket, Key=key)["Body"].read()), low_memory=False)
        if "value" not in t:
            return pd.DataFrame(columns=["timestamp", param])
        v = pd.to_numeric(t["value"], errors="coerce")
        parts = []
        for c in ("start_time", "end_time"):
            if c in t:
                parts.append(pd.DataFrame({"timestamp": pd.to_datetime(t[c], utc=True, errors="coerce").dt.tz_localize(None), param: v}))
        if not parts and "timestamp" in t:
            parts.append(pd.DataFrame({"timestamp": pd.to_datetime(t["timestamp"], unit="ms", errors="coerce"), param: v}))
        return pd.concat(parts).dropna(subset=["timestamp"]).sort_values("timestamp") if parts else pd.DataFrame(columns=["timestamp", param])
    return _cached(s, key, etag, [param], load)


def _day_prefixes(prefix: str, t0: datetime, t1: datetime):
    d = (t0 - timedelta(days=1)).date()            # a day folder can hold the previous evening (shift C, UTC)
    while d <= (t1 + timedelta(days=1)).date():
        yield f"{prefix}{d.year}/{d.month}/{d.day}/"
        d += timedelta(days=1)


def _bucket_seconds(span_s: float) -> int:
    for b in (1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200):
        if span_s / b <= TARGET_POINTS:
            return b
    return 7200


def _ts(x: str) -> datetime:
    return datetime.strptime(x[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S")


# ── 3. trend ─────────────────────────────────────────────────────────────────
class _Agg:
    """Exact per-slot min / max / mean / std and machine-state counts, merged across files as they arrive.
    Slots are epoch-aligned (floor), so the UI grid and the server slots coincide. Variance uses values shifted by the
    first reading of the parameter (no cancellation error for large numbers such as encoder positions)."""

    def __init__(self, bucket_s: int, focus=None):
        self.b, self.parts, self.ref, self.states, self.rows = bucket_s, {}, {}, [], 0
        self.raw = {}                    # parameter -> frames of real readings kept per slot (first, last, min, max)
        # before / after the alarm (exact, per reading): hours in each machine state, parameter sum / count / min / max
        self.focus, self.last = focus, None
        self.side = {k: {"state_s": {}, "p": {}, "first": None, "last": None} for k in ("before", "after")}

    def _split(self, df, cols):
        import pandas as pd
        t = df["timestamp"]
        self.last = t.max() if self.last is None else max(self.last, t.max())
        if self.focus is None:
            return
        after = t >= self.focus
        for k, m in (("before", ~after), ("after", after)):
            if not m.any():
                continue
            s, tt = self.side[k], t[m]
            s["first"] = tt.min() if s["first"] is None else min(s["first"], tt.min())
            s["last"] = tt.max() if s["last"] is None else max(s["last"], tt.max())
            for p in cols:
                if p not in df:
                    continue
                v = df.loc[m, p].dropna()
                if v.empty:
                    continue
                a = s["p"].setdefault(p, {"sum": 0.0, "n": 0, "min": None, "max": None})
                a["sum"] += float(v.sum()); a["n"] += int(len(v))
                a["min"] = float(v.min()) if a["min"] is None else min(a["min"], float(v.min()))
                a["max"] = float(v.max()) if a["max"] is None else max(a["max"], float(v.max()))
            if "condition" in df:
                # time of each reading = gap to the next reading (capped at 10 x the usual gap, so data gaps do not count)
                d = df.loc[m, ["timestamp", "condition"]].sort_values("timestamp")
                dt = d["timestamp"].diff().shift(-1).dt.total_seconds()
                med = float(dt.median()) if dt.notna().any() else 0.5
                dt = dt.fillna(med).clip(lower=0, upper=10 * max(med, 0.5))
                st = d["condition"].astype(str).str.upper().map(lambda x: STATE.get(x, "Idle")).where(d["condition"].notna())
                for name, sec in dt.groupby(st).sum().items():
                    s["state_s"][name] = s["state_s"].get(name, 0.0) + float(sec)

    def split_summary(self):
        if self.focus is None:
            return None
        out = {"focus_utc": self.focus.strftime("%Y-%m-%d %H:%M:%S")}
        for k, s in self.side.items():
            tot = sum(s["state_s"].values())
            out[k] = {"from_utc": s["first"].strftime("%Y-%m-%d %H:%M:%S") if s["first"] is not None else None,
                      "to_utc": s["last"].strftime("%Y-%m-%d %H:%M:%S") if s["last"] is not None else None,
                      "state_hours": {n: round(v / 3600, 2) for n, v in sorted(s["state_s"].items(), key=lambda x: -x[1])},
                      "state_share": {n: round(100 * v / tot, 1) for n, v in s["state_s"].items()} if tot else {},
                      "params": {p: {"mean": _r(a["sum"] / a["n"]), "min": _r(a["min"]), "max": _r(a["max"]), "n": a["n"]}
                                 for p, a in s["p"].items() if a["n"]}}
        return out

    def _m4(self, t, v, slot):
        """Real readings that keep the shape of the line: in each slot the first, last, lowest and highest reading,
        each with its own timestamp (M4 downsampling). A slot with 4 readings or fewer keeps all of them."""
        import pandas as pd
        d = pd.DataFrame({"t": t.values, "v": v.values, "s": slot.values})
        g = d.groupby("s", sort=False)
        idx = pd.concat([g["t"].idxmin(), g["t"].idxmax(), g["v"].idxmin(), g["v"].idxmax()]).unique()
        return d.loc[idx, ["t", "v"]]

    def add(self, df, cols):
        import pandas as pd
        slot = df["timestamp"].dt.floor(f"{self.b}s")
        self.rows += len(df)
        self._split(df, cols)
        for p in cols:
            if p not in df:
                continue
            v = df[p]
            m = v.notna()
            if not m.any():
                continue
            ref = self.ref.setdefault(p, float(v[m].iloc[0]))
            sh = v[m] - ref
            g = v[m].groupby(slot[m]).agg(["min", "max", "count"])
            g["s"] = sh.groupby(slot[m]).sum()
            g["ss"] = (sh * sh).groupby(slot[m]).sum()
            self.parts.setdefault(p, []).append(g)
            self.raw.setdefault(p, []).append(self._m4(df["timestamp"][m], v[m], slot[m]))
        if "condition" in df:
            st = df["condition"].dropna().astype(str).str.upper().map(lambda x: STATE.get(x, "Idle"))
            if len(st):
                self.states.append(pd.DataFrame({"slot": slot.loc[st.index], "st": st}).groupby(["slot", "st"]).size())

    def series(self, p):
        import pandas as pd
        if not self.parts.get(p):
            return []
        d = pd.concat(self.parts[p]).groupby(level=0).agg({"min": "min", "max": "max", "count": "sum", "s": "sum", "ss": "sum"}).sort_index()
        n, ref = d["count"], self.ref[p]
        mean = ref + d["s"] / n
        var = ((d["ss"] - d["s"] ** 2 / n) / (n - 1)).where(n > 1).clip(lower=0)
        return [{"t": i.strftime("%Y-%m-%d %H:%M:%S"), "min": _r(r["min"]), "max": _r(r["max"]), "mean": _r(mean[i]),
                 "std": _r(var[i] ** 0.5) if var[i] == var[i] else None, "n": int(r["count"])} for i, r in d.iterrows()]

    def raw_series(self, p):
        """[[epoch_ms, value], ...] of real readings, sorted by time (first / last / min / max of every slot)."""
        import pandas as pd
        if not self.raw.get(p):
            return []
        d = pd.concat(self.raw[p], ignore_index=True).drop_duplicates("t").sort_values("t", kind="stable").reset_index(drop=True)
        d = self._m4(d["t"], d["v"], d["t"].dt.floor(f"{self.b}s")).sort_values("t", kind="stable")    # merge across files
        ms = ((d["t"] - pd.Timestamp("1970-01-01")) // pd.Timedelta(milliseconds=1)).tolist()   # any datetime unit (ns / us / ms)
        return [[int(a), _r(float(b))] for a, b in zip(ms, d["v"].tolist())]

    def state_segments(self):
        import pandas as pd
        if not self.states:
            return []
        c = pd.concat(self.states).groupby(level=[0, 1]).sum().unstack(fill_value=0)
        dom = c.idxmax(axis=1).sort_index()
        segs, last = [], None
        for i, v in dom.items():
            t = i.strftime("%Y-%m-%d %H:%M:%S")
            if last and last["state"] == v:
                last["to"] = t
            else:
                last = {"from": t, "to": t, "state": v}
                segs.append(last)
        return segs


def _span_text(h: float) -> str:
    return f"{int(h // 24)} days" if h >= 48 and h % 24 == 0 else f"{int(h)} hours"


def trend(equipment: dict, params: list[str], from_utc: str, to_utc: str, settings: Optional[Settings] = None,
          max_hours: int = MAX_SPAN_H, progress=None, collect: Optional[dict] = None, focus_utc: Optional[str] = None) -> dict:
    from concurrent.futures import ThreadPoolExecutor
    s = settings or Settings()
    params = [p for p in dict.fromkeys(params) if p][:MAX_PARAMS]
    if not params:
        raise ParamDataError("Pick at least one parameter.")
    t0, t1 = _ts(from_utc), _ts(to_utc)
    if t1 <= t0:
        raise ParamDataError("The end of the window must be after the start.")
    if t1 - t0 > timedelta(hours=max_hours) + timedelta(seconds=1):
        raise ParamDataError(f"Window is limited to {_span_text(max_hours)}.")
    s3 = _s3(s)
    sources = resolve_sources(s3, equipment, s)
    machine = equipment.get("equipment_name") or ""
    if not sources:
        raise ParamDataError(f"No raw data folder found for {machine} in the known layouts "
                             f"(MT-LINKi processed_data_new, Kepware processed_data, Robot_Pre_Processed, per-tag folders).")
    b = _bucket_seconds((t1 - t0).total_seconds())
    focus = _ts(focus_utc) if focus_utc else None
    agg, used, layouts, todo = _Agg(b, focus if focus is not None and t0 < focus < t1 else None), [], [], list(params)
    with _LOCK:                                    # one request at a time keeps memory and bandwidth bounded
        for src in sources:                        # next layout only for parameters still without readings
            if not todo:
                break
            got = set()
            if src["layout"] == "wide":
                keys = []
                for pre in _day_prefixes(src["prefix"], t0, t1):
                    keys += [(o["Key"], o["ETag"].strip('"'), o["Size"]) for o in ls_files(s3, s, src["bucket"], pre)
                             if o["Key"].endswith(".csv")]
                # keep only files whose own time span overlaps the window and that hold a requested parameter
                hits = []
                for k, etag, size in keys:
                    meta = _file_meta(s3, s, src["bucket"], k, etag, size)
                    if meta.get("first") and meta.get("last") and (_ts(meta["last"]) < t0 or _ts(meta["first"]) > t1):
                        continue
                    if not any(_match_col(meta["header"], p, src["folder"]) for p in todo):
                        continue
                    hits.append((k, etag, size, meta))
                want = list(todo)

                def one(h, want=want, src=src):
                    k, etag, size, meta = h
                    return h, _read_wide_window(s3, s, src["bucket"], k, etag, size, want, src["folder"], t0, t1, meta,
                                                extra=CYCLE_COLS if collect is not None else ())
                with ThreadPoolExecutor(max_workers=min(4, max(1, len(hits)))) as ex:
                    for i, (h, df) in enumerate(ex.map(one, hits)):
                        if progress:
                            progress(f"reading {src['kind']} file {i + 1}/{len(hits)} (only the requested parameters)")
                        if df.empty or df["timestamp"].max() < t0 or df["timestamp"].min() > t1:
                            continue
                        part = df[(df["timestamp"] >= t0) & (df["timestamp"] <= t1)]
                        have = [p for p in want if p in part and part[p].notna().any()]
                        if not have:
                            continue
                        agg.add(part, have)
                        if collect is not None:                      # same read also feeds the cycle view
                            collect.setdefault("frames", []).append(part)
                        got |= set(have)
                        used.append({"key": h[0], "mb": round(h[2] / 1e6, 1)})
            else:                                  # per-tag folders
                tags = _dirs(s3, src["bucket"], src["prefix"])
                for p in todo:
                    tag = _match_col(tags, p, src["folder"])
                    if not tag:
                        continue
                    for pre in _day_prefixes(f"{src['prefix']}{tag}/", t0, t1):
                        for o in ls_files(s3, s, src["bucket"], pre):
                            if not o["Key"].endswith(".csv"):
                                continue
                            df = _read_tag(s3, s, src["bucket"], o["Key"], o["ETag"].strip('"'), p)
                            part = df[(df["timestamp"] >= t0) & (df["timestamp"] <= t1)] if not df.empty else df
                            if part.empty or not part[p].notna().any():
                                continue
                            agg.add(part, [p])
                            got.add(p)
                            used.append({"key": o["Key"], "mb": round(o["Size"] / 1e6, 2)})
            if got:
                layouts.append({"kind": src["kind"], "source": f"s3://{src['bucket']}/{src['prefix']}", "params": sorted(got)})
            todo = [p for p in todo if p not in got]
    where = ", ".join(x["source"] for x in layouts) or ", ".join(f"s3://{x['bucket']}/{x['prefix']}" for x in sources)
    if not agg.parts:
        raise ParamDataError(f"The raw data files of {machine} ({where}) have no readings of these parameters in this window.")
    series = {p: agg.series(p) for p in params if agg.parts.get(p)}
    raw = {p: agg.raw_series(p) for p in series}
    missing = [p for p in params if p not in series]
    return {"machine": machine, "from_utc": t0.strftime("%Y-%m-%d %H:%M:%S"), "to_utc": t1.strftime("%Y-%m-%d %H:%M:%S"),
            "bucket_seconds": b, "series": series, "raw": raw, "missing": missing, "split": agg.split_summary(),
            "last_reading_utc": agg.last.strftime("%Y-%m-%d %H:%M:%S") if agg.last is not None else None, "states": agg.state_segments(),
            "layout": "+".join(x["kind"] for x in layouts), "layouts": layouts, "source": where, "files": used,
            "raw_rows": int(agg.rows),
            "note": "Raw readings summarised per time slot (min / max / mean / std). raw = real readings, per slot the first, "
                    "last, lowest and highest one ([epoch ms, value], UTC). Timestamps UTC."}

# ── 4. cycles + explore (time and cycles from ONE read) ──────────────────────
CYCLE_COLS = ("cycle_start_time", "cycle_end_time")
MAX_CYCLE_HOURS = 48


def build_cycles(df, params: list[str], t0: datetime, t1: datetime, focus_utc: Optional[str] = None,
                 max_cycles: int = 80, machine: str = "") -> dict:
    """Machine cycles from raw rows. Kepware processed / robot files carry cycle_start_time + cycle_end_time on every row
    of a cycle (written by the preprocessing). Fanuc CNC files (MT-LINKi) have no cycle columns: a cycle is then a
    contiguous run of the machine state OPERATE (>= 5 s). Every cycle gets one common time axis `t` (seconds from the
    cycle start, ~150 bins) and one value list per parameter on that axis, so two parameters can be plotted against
    each other (X-Y). The cycles closest to `focus_utc` are kept when there are more than max_cycles."""
    import pandas as pd
    df = df.sort_values("timestamp").reset_index(drop=True)
    pcols = [p for p in params if p in df]
    for p in pcols:
        df[p] = pd.to_numeric(df[p], errors="coerce")
    groups = []                                     # (cycle start, cycle end, rows)
    if all(c in df for c in CYCLE_COLS) and df[CYCLE_COLS[0]].notna().any():
        mode = "cycle_columns"
        d = df.copy()
        d["cs"] = pd.to_datetime(d[CYCLE_COLS[0]], errors="coerce")
        d["ce"] = pd.to_datetime(d[CYCLE_COLS[1]], errors="coerce")
        d = d.dropna(subset=["cs", "ce"])
        d = d[(d["ce"] > d["cs"]) & (d["cs"] >= t0) & (d["ce"] <= t1) & (d["timestamp"] >= d["cs"]) & (d["timestamp"] <= d["ce"])]
        for cs, g in d.groupby("cs"):
            groups.append((cs, g["ce"].iloc[0], g))
    elif "condition" in df:
        mode = "operate_segments"
        op = df["condition"].astype(str).str.upper().eq("OPERATE")
        seg = (op != op.shift()).cumsum()
        for _, g in df[op].groupby(seg[op]):
            cs, ce = g["timestamp"].iloc[0], g["timestamp"].iloc[-1]
            if (ce - cs).total_seconds() >= 5:
                groups.append((cs, ce, g))
    else:
        raise ParamDataError(f"These files of {machine} have no cycle columns and no machine state to derive cycles from.")
    if not groups:
        raise ParamDataError(f"No complete cycles of {machine} in this window ({mode.replace('_', ' ')}). Try a longer window.")
    n_total = len(groups)
    focus = _ts(focus_utc) if focus_utc else None
    if len(groups) > max_cycles:
        ref = focus or t1
        groups = sorted(groups, key=lambda x: abs((x[0] - ref).total_seconds()))[:max_cycles]
    groups.sort(key=lambda x: x[0])
    out = []
    for cs, ce, g in groups:
        rel = (g["timestamp"] - cs).dt.total_seconds()
        dur = (ce - cs).total_seconds()
        width = max(dur / 150.0, 0.5)
        m = g[pcols].groupby((rel // width).astype(int)).mean()
        ts = [round(min(dur, (k + 0.5) * width), 2) for k in m.index]
        ser, stats = {}, {}
        for p in pcols:
            if m[p].notna().sum() == 0:
                continue
            v = g[p].dropna()
            ser[p] = [_r(x) for x in m[p]]
            stats[p] = {"min": _r(v.min()), "max": _r(v.max()), "mean": _r(v.mean()), "n": int(len(v))}
        out.append({"start": cs.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3], "end": ce.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
                    "dur": round(dur, 2), "alarm": bool(focus is not None and cs <= focus <= ce), "t": ts, "series": ser, "stats": stats})
    return {"machine": machine, "mode": mode, "cycles": out, "n_total": n_total,
            "missing": [p for p in params if not any(p in c["series"] for c in out)],
            "note": "One trace per cycle; t = seconds from the cycle start (UTC clock times), values averaged in bins of about 1/150 of the cycle."}


def explore(equipment: dict, params: list[str], from_utc: str, to_utc: str, settings: Optional[Settings] = None,
            focus_utc: Optional[str] = None, max_cycles: int = 80, max_hours: int = MAX_SPAN_H, progress=None) -> dict:
    """ONE read of the raw files -> the time trend AND (window <= 48 h) the machine cycles, so the screen can switch
    between Time, Cycles and X-Y without loading anything again."""
    import pandas as pd
    t0, t1 = _ts(from_utc), _ts(to_utc)
    machine = equipment.get("equipment_name") or ""
    with_cycles = t1 > t0 and (t1 - t0) <= timedelta(hours=MAX_CYCLE_HOURS) + timedelta(seconds=1)
    collect = {} if with_cycles else None
    out = trend(equipment, params, from_utc, to_utc, settings, max_hours=max_hours, progress=progress, collect=collect,
                focus_utc=focus_utc)
    if not with_cycles:
        out["cycles"] = {"unavailable": f"Cycle view needs a window of {MAX_CYCLE_HOURS} hours or less. Choose a shorter window and press GENERATE."}
        return out
    frames = (collect or {}).get("frames") or []
    if not frames:
        out["cycles"] = {"unavailable": f"Cycle view needs the machine's processed data files. {machine} only has per-tag data (no cycle information)."}
        return out
    try:
        out["cycles"] = build_cycles(pd.concat(frames, ignore_index=True), params, t0, t1, focus_utc, max_cycles, machine)
    except ParamDataError as e:
        out["cycles"] = {"unavailable": str(e)}
    return out


def cycles(equipment: dict, params: list[str], from_utc: str, to_utc: str, settings: Optional[Settings] = None,
           focus_utc: Optional[str] = None, max_cycles: int = 20, progress=None) -> dict:
    """Cycles only (same data as explore()). Window <= 48 h."""
    params = [p for p in dict.fromkeys(params) if p][:MAX_PARAMS]
    t0, t1 = _ts(from_utc), _ts(to_utc)
    if t1 - t0 > timedelta(hours=MAX_CYCLE_HOURS) + timedelta(seconds=1):
        raise ParamDataError(f"Cycle view works on windows up to {MAX_CYCLE_HOURS} hours (this one is {(t1 - t0).total_seconds() / 3600:.0f} h).")
    out = explore(equipment, params, from_utc, to_utc, settings, focus_utc, max_cycles, MAX_CYCLE_HOURS, progress)
    cy = out["cycles"]
    if cy.get("unavailable"):
        raise ParamDataError(cy["unavailable"])
    return {**cy, "from_utc": out["from_utc"], "to_utc": out["to_utc"], "source": out["source"], "files": out["files"], "raw_rows": out["raw_rows"]}

def _r(x):
    try:
        if x != x:
            return None
        return round(float(x), 4)
    except (TypeError, ValueError):
        return None


def stats_for_ai(out: dict, alarm_utc: Optional[str], labels: dict) -> str:
    """Compact, checkable numbers for the Opus explanation (no raw rows)."""
    import pandas as pd
    lines = [f"Machine {out['machine']}. Window UTC {out['from_utc']} to {out['to_utc']}. Slot {out['bucket_seconds']} s. "
             f"Alarm trigger UTC {alarm_utc or 'n/a'}. Source {out['source']} ({len(out['files'])} files, {out['raw_rows']} readings)."]
    at = pd.Timestamp(alarm_utc[:19]) if alarm_utc else None
    for p, pts in out["series"].items():
        if not pts:
            continue
        d = pd.DataFrame(pts)
        d["t"] = pd.to_datetime(d["t"])
        lab = labels.get(p, p)
        lines.append(f"[{lab}] overall min {d['min'].min()} max {d['max'].max()} mean {round(d['mean'].mean(), 3)}; "
                     f"{len(d)} slots with readings")
        if at is not None:
            before = d[d["t"] < at]
            if len(before) >= 4:
                h = len(before) // 2
                lines.append(f"  first half of the time before the alarm: mean {round(before['mean'][:h].mean(), 3)}, "
                             f"max {before['max'][:h].max()}; second half: mean {round(before['mean'][h:].mean(), 3)}, max {before['max'][h:].max()}")
            near = d[(d["t"] >= at - pd.Timedelta(hours=1)) & (d["t"] <= at + pd.Timedelta(minutes=10))]
            if len(near):
                lines.append(f"  last hour before the alarm: min {near['min'].min()} max {near['max'].max()} mean {round(near['mean'].mean(), 3)}")
        day = d.set_index("t")["mean"].resample("1D").agg(["min", "max", "mean"]).dropna()
        if 1 < len(day) <= 11:
            lines.append("  per UTC day (min/mean/max): " + "; ".join(f"{i.strftime('%d-%m')} {round(r['min'], 2)}/{round(r['mean'], 2)}/{round(r['max'], 2)}" for i, r in day.iterrows()))
    if out["missing"]:
        lines.append("No readings for: " + ", ".join(labels.get(p, p) for p in out["missing"]))
    if out["states"]:
        dur = {}
        for x in out["states"]:
            dur[x["state"]] = dur.get(x["state"], 0) + 1
        lines.append("Machine state segments: " + ", ".join(f"{k} {v}" for k, v in dur.items()))
    return "\n".join(lines)

