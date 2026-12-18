"""
Test data for dev: ONE machine, the last N days, read from live prod (read only) and written to dev S3 under ai-diagnostic/.

  find:   uv run --no-project --with-requirements requirements.txt python tools/make_dev_snapshot.py find --line JCH --days 7
  build:  uv run ... python tools/make_dev_snapshot.py build --machine JCH_90A --days 7            (local files only)
  upload: uv run ... python tools/make_dev_snapshot.py upload --machine JCH_90A                    (writes to dev S3)

What is copied
  db.json      the alarm episodes of the machine (selfanalysis_episodes) and, for every episode, exactly the rows the RCA
               graph reads (ml_inference_by_id, cross_alarms_for_machine, alarm_history). Comment text is kept, phone numbers
               and e-mail addresses are masked. Chart links are rewritten to the dev copy.
  charts       the anomaly chart PNG of every episode.
  parameters   the machine's raw parameter files (day folders) of the same days.
Prod: SELECT queries and S3 GET / LIST only. Dev: PUT only under the ai-diagnostic/ prefix.
"""
import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import boto3  # noqa: E402

from rca import evidence as EV  # noqa: E402
from rca import params_data as PD  # noqa: E402
from rca.config import Settings  # noqa: E402
from rca.db import ReadOnlyDB  # noqa: E402

PROD = "de-iot-prod-iot-pm-prod-set"
DEV = "de-iotspace-dev-iot-dev"
PREFIX = "ai-diagnostic/"
DEV_BUCKET = {"de-iot-prod-s3-augmaint-mtlinki-data": "de-iotspace-dev-s3-augmaint-mtlinki-data",
              "de-iot-prod-s3-augmaint-kepware-augmaint": "de-iotspace-dev-s3-augmaint-kepware-augmaint",
              "de-iot-prod-s3-augmaint-anomaly-data": "de-iotspace-dev-s3-augmaint-anomaly-data"}
OUT = ROOT / "runs_cache" / "dev_snapshot"
PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?\d{10}(?!\d)")
MAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
S3URI = re.compile(r"s3://([^/\s\"']+)/([^\s\"']+)")


def utc(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def window(days):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return now - timedelta(days=days), now


class RecDB(ReadOnlyDB):
    """Read-only prod DB that remembers every result, keyed the way the snapshot backend looks it up."""
    def __init__(self, s):
        super().__init__(s)
        self.replay = {}

    def query(self, name, **p):
        rows = super().query(name, **p)
        from rca.db import snapshot_key
        self.replay.setdefault(snapshot_key(name, p), rows)
        return rows


def cmd_find(a):
    s = Settings()
    f, t = window(a.days)
    rows = ReadOnlyDB(s).query("selfanalysis_episodes", shop_id=a.shop_id, from_ts=utc(f), to_ts=utc(t),
                               include_closed=a.include_closed, line=a.line, equipment_id=None)
    by = {}
    for r in rows:
        by.setdefault(r["equipment_name"], []).append(r)
    for m, eps in sorted(by.items(), key=lambda kv: -len(kv[1])):
        alarms = sorted({e["alarmname"] for e in eps})
        op = [e for e in eps if e.get("status") == "OPEN"]
        print(f"{m:14} episodes {len(eps):3} open {len(op):3}  first start {min(str(e.get('anomalystarttimestamp'))[:16] for e in eps)}  last seen {max(str(e.get('last_detection'))[:16] for e in eps)}  {', '.join(alarms)}")
    if not by:
        print("no open alarms on this line in the window")


def _mask(o):
    if isinstance(o, str):
        return MAIL.sub("[email]", PHONE.sub("[number]", o))
    if isinstance(o, list):
        return [_mask(x) for x in o]
    if isinstance(o, dict):
        return {k: _mask(v) for k, v in o.items()}
    return o


def cmd_build(a):
    s = Settings()
    db = RecDB(s)
    f60, now = window(60)
    allep = ReadOnlyDB(s).query("selfanalysis_episodes", shop_id=a.shop_id, from_ts=utc(f60), to_ts=utc(now), include_closed=False,
                                line=None, equipment_id=None)
    op = sorted([e for e in allep if e.get("equipment_name") == a.machine], key=lambda e: str(e.get("anomalystarttimestamp")))
    if not op:
        sys.exit(f"{a.machine}: no open alarm in the last 60 days")
    st = datetime.strptime(str(op[-1]["anomalystarttimestamp"])[:19], "%Y-%m-%d %H:%M:%S")
    f = st - timedelta(days=1)                        # one day before the alarm, then the following days: N days in total
    t = min(f + timedelta(days=a.days), now)
    print(f"window {utc(f)} to {utc(t)} UTC (latest open alarm started {utc(st)})")
    eps = db.query("selfanalysis_episodes", shop_id=a.shop_id, from_ts=utc(f), to_ts=utc(t), include_closed=True,
                   line=None, equipment_id=None)
    eps = [e for e in eps if e.get("equipment_name") == a.machine]
    if not eps:
        sys.exit(f"no episodes for {a.machine} in the last {a.days} days")
    eq_id = eps[0]["equipment_id"]
    for e in eps:
        e["shop_id"] = a.shop_id
    charts = set()
    for e in eps:
        if not e.get("inferenceid"):
            continue
        alarm = EV.load_alarm({"inferenceid": int(float(e["inferenceid"]))}, db)
        EV.load_context(alarm, s, db)
        if alarm.get("anomalygraph"):
            charts.add(alarm["anomalygraph"].strip())
    # chat tool: alarm history of this machine per alarm type (90 days)
    for an in sorted({e["alarmname"] for e in eps}):
        db.query("alarm_history", equipment_id=eq_id, alarmname=an, anomalytag=None, before_ts=utc(t), days=90)
    snap = {"made_utc": utc(now), "from_utc": utc(f), "to_utc": utc(t), "days": a.days, "machine": a.machine, "equipment_id": eq_id, "shop_id": a.shop_id,
            "episodes": eps, "replay": db.replay}
    snap = _mask(snap)
    txt = json.dumps(snap, default=str)
    for pb, dbk in DEV_BUCKET.items():                # chart links point at the dev copy (keys can contain spaces)
        txt = txt.replace(f"s3://{pb}/", f"s3://{dbk}/{PREFIX}")
    out = OUT / a.machine
    out.mkdir(parents=True, exist_ok=True)
    (out / "db.json").write_text(txt, encoding="utf-8")
    # files to copy: charts + the machine's parameter day folders
    prod = boto3.Session(profile_name=PROD, region_name="ap-south-1").client("s3")
    files = []
    for uri in sorted(charts):
        if uri.startswith("s3://") and "/" in uri[5:]:
            b, k = uri[5:].split("/", 1)
            files.append({"bucket": b, "key": k})
    import masters_context as mc
    eqm = mc.equipment(a.machine) or {"equipment_id": eq_id, "equipment_name": a.machine, "line_name": eps[0].get("line_name")}
    srcs = PD.resolve_sources(prod, eqm, s)
    days = [(f + timedelta(days=i)).date() for i in range((t - f).days + 1)]
    for src in srcs:
        if src.get("layout") != "wide":
            continue
        for d in days:
            pre = f"{src['prefix']}{d.year}/{d.month}/{d.day}/"
            for page in prod.get_paginator("list_objects_v2").paginate(Bucket=src["bucket"], Prefix=pre):
                files += [{"bucket": src["bucket"], "key": o["Key"], "size": o["Size"]} for o in page.get("Contents", [])]
    (out / "files.json").write_text(json.dumps(files, indent=1), encoding="utf-8")
    size = sum(x.get("size") or 0 for x in files)
    print(f"{a.machine} ({eq_id}): {len(eps)} episodes ({sum(1 for e in eps if e.get('status') == 'OPEN')} open), "
          f"{len(db.replay)} recorded queries, {len(charts)} charts, {len(files) - len(charts)} parameter files, "
          f"{size / 1e6:.1f} MB parameters; sources: {[x['prefix'] for x in srcs]}")


def cmd_upload(a):
    out = OUT / a.machine
    files = json.loads((out / "files.json").read_text(encoding="utf-8"))
    prod = boto3.Session(profile_name=PROD, region_name="ap-south-1").client("s3")
    dev = boto3.Session(profile_name=DEV, region_name="ap-south-1").client("s3")
    n = 0
    for x in files:
        tb = DEV_BUCKET[x["bucket"]]
        body = prod.get_object(Bucket=x["bucket"], Key=x["key"])["Body"].read()
        dev.put_object(Bucket=tb, Key=PREFIX + x["key"], Body=body)
        n += 1
        if n % 50 == 0:
            print(f"  {n}/{len(files)}", flush=True)
    dev.put_object(Bucket=DEV_BUCKET["de-iot-prod-s3-augmaint-mtlinki-data"], Key=PREFIX + "snapshot/db.json",
                   Body=(out / "db.json").read_bytes(), ContentType="application/json")
    print(f"uploaded {n} files + snapshot/db.json")


def main():
    p = argparse.ArgumentParser()
    sp = p.add_subparsers(dest="cmd", required=True)
    f = sp.add_parser("find"); f.add_argument("--line", default="JCH"); f.add_argument("--days", type=int, default=7); f.add_argument("--shop-id", type=int, default=7); f.add_argument("--include-closed", action="store_true")
    b = sp.add_parser("build"); b.add_argument("--machine", required=True); b.add_argument("--days", type=int, default=7); b.add_argument("--shop-id", type=int, default=7)
    u = sp.add_parser("upload"); u.add_argument("--machine", required=True)
    a = p.parse_args()
    {"find": cmd_find, "build": cmd_build, "upload": cmd_upload}[a.cmd](a)


if __name__ == "__main__":
    main()
