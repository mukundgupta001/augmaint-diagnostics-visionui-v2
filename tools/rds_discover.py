"""
tools/rds_discover.py
=====================
READ-ONLY schema discovery for the AugMaint RDS PostgreSQL database
(the database behind the live dashboard).

It answers: "what tables exist, what is in them, and which ones can replace or
ground parts of the RCA pipeline?" It never writes to the database:
  * the session is opened with default_transaction_read_only=on
  * every statement has a 30 s timeout (override with --timeout)
  * column statistics come from pg_stats (no table scans)
  * only min/max of date/time columns is queried on candidate tables
  * sample rows are OFF unless you pass --samples N

Connection settings (.env or environment):
  RDS_HOST, RDS_PORT (5432), RDS_DB, RDS_USER, RDS_PASSWORD
  RDS_SSLMODE      (default: require)
  RDS_IAM_AUTH=1   use an IAM auth token instead of RDS_PASSWORD
                   (uses ACCOUNT_A_* keys if set, else the default AWS chain)

Usage:
  python tools/rds_discover.py                       # all non-system schemas
  python tools/rds_discover.py --schemas public,dash
  python tools/rds_discover.py --profile-top 25      # profile more candidates
  python tools/rds_discover.py --tables public.alarm_log,public.machine_master
  python tools/rds_discover.py --samples 5           # include 5 rows per profiled table
  python tools/rds_discover.py --exact-counts        # COUNT(*) instead of estimates

Output (git-ignored): rds_discovery/<timestamp>/SCHEMA_REPORT.md + schema.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

try:
    import psycopg2
    from psycopg2 import sql
except ImportError:
    print("ERROR: psycopg2 is required.  pip install psycopg2-binary")
    sys.exit(1)

try:
    from dotenv import load_dotenv
    load_dotenv(override=True)
except Exception:
    pass


# ─────────────────────────────────────────────────────────────────────────────
# What AugMaint is looking for, and why (links to docs/USER_FLOW_AND_HALLUCINATION_REVIEW.md)
# ─────────────────────────────────────────────────────────────────────────────
CATEGORIES: dict[str, dict] = {
    "machine_master": {
        "keywords": ["machine", "equipment", "eqpt", "asset", "device", "cluster", "controller", "make"],
        "use": "Machine / equipment master. Replaces the hand-written kb/cluster_map.yaml (H7, H7b).",
    },
    "alarm": {
        "keywords": ["alarm", "alert", "fault", "event", "error", "warning", "narration", "naration"],
        "use": "Alarm events. Can replace the S3 XLSX Pareto source; look for real alarm code / type / category columns (H4, H9).",
    },
    "plant": {
        "keywords": ["plant", "site", "location", "shop", "facility", "area", "zone"],
        "use": "Plant / site. Enables the plant filter that is currently ignored (H1).",
    },
    "anomaly_model_output": {
        "keywords": ["anomaly", "anomalous", "predict", "prediction", "deviation", "residual",
                     "score", "threshold", "usecase", "model", "health"],
        "use": "Model outputs (predicted vs actual, deviation %, thresholds). Exact numbers instead of reading the PNG (fix 17, H8).",
    },
    "telemetry": {
        "keywords": ["sensor", "signal", "servo", "spindle", "load", "current", "temp",
                     "vibration", "reading", "telemetry", "abspos", "rpm", "speed"],
        "use": "Raw signals. Useful for checking what the chart shows; heavy tables, query with care.",
    },
    "maintenance_history": {
        "keywords": ["maintenance", "workorder", "breakdown", "repair", "downtime", "ticket",
                     "pm", "wo", "action", "rootcause", "cause", "closure", "remark"],
        "use": "Work orders / breakdowns / confirmed causes. Ground truth for the eval set, historical examples and rule-based downtime (H10, fix 18).",
    },
    "parts": {
        "keywords": ["spare", "part", "parts", "inventory", "stock", "material", "bom"],
        "use": "Spares / inventory. Only if parts come into scope; today the chat invents these (H13).",
    },
}

TIME_TYPES = ("timestamp", "date", "time")
TEXT_TYPES = ("character", "text", "varchar", "char", "citext")


def _tokens(name: str) -> list[str]:
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name or "")
    return [t for t in re.split(r"[^A-Za-z0-9]+", s.lower()) if t]


def _hits(name: str, keywords: list[str]) -> bool:
    toks = _tokens(name)
    joined = "".join(toks)
    for k in keywords:
        if len(k) <= 2:
            if k in toks:
                return True
        elif any(t.startswith(k) for t in toks) or (len(k) >= 6 and k in joined):
            return True
    return False


def classify(table_name: str, columns: list[dict]) -> dict[str, int]:
    """Score each category: table-name hit = 3, each matching column = 1."""
    scores: dict[str, int] = {}
    for cat, spec in CATEGORIES.items():
        s = 3 if _hits(table_name, spec["keywords"]) else 0
        s += sum(1 for c in columns if _hits(c["name"], spec["keywords"]))
        if s:
            scores[cat] = s
    return dict(sorted(scores.items(), key=lambda kv: kv[1], reverse=True))


# ─────────────────────────────────────────────────────────────────────────────
# Connection
# ─────────────────────────────────────────────────────────────────────────────
def connect(timeout_s: int):
    host = os.getenv("RDS_HOST")
    port = int(os.getenv("RDS_PORT", "5432"))
    db = os.getenv("RDS_DB")
    user = os.getenv("RDS_USER")
    missing = [k for k, v in (("RDS_HOST", host), ("RDS_DB", db), ("RDS_USER", user)) if not v]
    if missing:
        print(f"ERROR: set {', '.join(missing)} in .env (see .env.example).")
        sys.exit(2)

    password = os.getenv("RDS_PASSWORD")
    if os.getenv("RDS_IAM_AUTH", "").lower() in ("1", "true", "yes"):
        import boto3
        kw = {"region_name": os.getenv("AWS_DEFAULT_REGION", "ap-south-1")}
        if os.getenv("ACCOUNT_A_ACCESS_KEY_ID"):
            kw["aws_access_key_id"] = os.getenv("ACCOUNT_A_ACCESS_KEY_ID")
            kw["aws_secret_access_key"] = os.getenv("ACCOUNT_A_SECRET_ACCESS_KEY")
            if os.getenv("ACCOUNT_A_SESSION_TOKEN"):
                kw["aws_session_token"] = os.getenv("ACCOUNT_A_SESSION_TOKEN")
        password = boto3.client("rds", **kw).generate_db_auth_token(
            DBHostname=host, Port=port, DBUsername=user)

    conn = psycopg2.connect(
        host=host, port=port, dbname=db, user=user, password=password,
        sslmode=os.getenv("RDS_SSLMODE", "require"),
        connect_timeout=10,
        application_name="augmaint_rds_discover",
        options=f"-c default_transaction_read_only=on -c statement_timeout={timeout_s * 1000}",
    )
    conn.autocommit = True   # each statement is its own read-only transaction
    return conn, {"host": host, "port": port, "db": db, "user": user}


def q(conn, query, params=None) -> list[tuple]:
    with conn.cursor() as cur:
        cur.execute(query, params)
        return cur.fetchall()


# ─────────────────────────────────────────────────────────────────────────────
# Catalog queries (metadata only, no table scans)
# ─────────────────────────────────────────────────────────────────────────────
_SCHEMA_FILTER = """
  n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND n.nspname NOT LIKE 'pg\\_toast%%' AND n.nspname NOT LIKE 'pg\\_temp%%'
  AND (%(schemas)s::text[] IS NULL OR n.nspname = ANY(%(schemas)s::text[]))
"""

SQL_TABLES = f"""
SELECT n.nspname, c.relname,
       CASE c.relkind WHEN 'r' THEN 'table' WHEN 'p' THEN 'partitioned table'
                      WHEN 'v' THEN 'view' WHEN 'm' THEN 'materialized view'
                      WHEN 'f' THEN 'foreign table' END,
       GREATEST(c.reltuples, 0)::bigint,
       pg_total_relation_size(c.oid),
       has_table_privilege(c.oid, 'SELECT'),
       obj_description(c.oid, 'pg_class')
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r','p','v','m','f') AND NOT c.relispartition AND {_SCHEMA_FILTER}
ORDER BY 1, 2
"""

SQL_COLUMNS = f"""
SELECT n.nspname, c.relname, a.attname, format_type(a.atttypid, a.atttypmod),
       NOT a.attnotnull, col_description(c.oid, a.attnum)
FROM pg_attribute a
JOIN pg_class c ON c.oid = a.attrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE a.attnum > 0 AND NOT a.attisdropped
  AND c.relkind IN ('r','p','v','m','f') AND NOT c.relispartition AND {_SCHEMA_FILTER}
ORDER BY 1, 2, a.attnum
"""

SQL_CONSTRAINTS = f"""
SELECT n.nspname, c.relname, con.contype, con.conname, pg_get_constraintdef(con.oid)
FROM pg_constraint con
JOIN pg_class c ON c.oid = con.conrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE con.contype IN ('p', 'f', 'u') AND {_SCHEMA_FILTER}
ORDER BY 1, 2, con.contype
"""

SQL_STATS = """
SELECT schemaname, tablename, attname, null_frac, n_distinct, most_common_vals::text
FROM pg_stats
WHERE schemaname NOT IN ('pg_catalog', 'information_schema')
  AND (%(schemas)s::text[] IS NULL OR schemaname = ANY(%(schemas)s::text[]))
"""


def discover(conn, schemas: list[str] | None) -> dict:
    p = {"schemas": schemas}
    tables: dict[str, dict] = {}
    for sch, name, kind, est, size, can_sel, comment in q(conn, SQL_TABLES, p):
        tables[f"{sch}.{name}"] = {
            "schema": sch, "name": name, "kind": kind, "row_estimate": int(est),
            "total_bytes": int(size or 0), "can_select": bool(can_sel), "comment": comment,
            "columns": [], "primary_key": None, "unique": [], "foreign_keys": [],
        }
    for sch, tname, col, typ, nullable, comment in q(conn, SQL_COLUMNS, p):
        t = tables.get(f"{sch}.{tname}")
        if t is not None:
            t["columns"].append({"name": col, "type": typ, "nullable": bool(nullable), "comment": comment})
    for sch, tname, ctype, cname, cdef in q(conn, SQL_CONSTRAINTS, p):
        t = tables.get(f"{sch}.{tname}")
        if t is None:
            continue
        if ctype == "p":
            t["primary_key"] = cdef
        elif ctype == "u":
            t["unique"].append(cdef)
        else:
            t["foreign_keys"].append({"name": cname, "definition": cdef})
    try:
        for sch, tname, col, null_frac, n_distinct, mcv in q(conn, SQL_STATS, p):
            t = tables.get(f"{sch}.{tname}")
            if t is None:
                continue
            for c in t["columns"]:
                if c["name"] == col:
                    c["null_frac"] = round(float(null_frac), 3) if null_frac is not None else None
                    # n_distinct < 0 means "fraction of rows"; > 0 is an absolute count
                    c["n_distinct"] = float(n_distinct) if n_distinct is not None else None
                    c["common_values"] = (mcv or "")[:300] or None
    except Exception as e:
        print(f"  (pg_stats not readable: {e})")

    for t in tables.values():
        t["categories"] = classify(t["name"], t["columns"])
    return tables


# ─────────────────────────────────────────────────────────────────────────────
# Profiling of candidate tables (bounded queries only)
# ─────────────────────────────────────────────────────────────────────────────
def _ident(t: dict):
    return sql.Identifier(t["schema"], t["name"])


def profile(conn, t: dict, exact_counts: bool, samples: int, minmax: bool) -> dict:
    prof: dict = {"errors": []}
    if not t["can_select"]:
        prof["errors"].append("no SELECT privilege")
        return prof

    if exact_counts:
        try:
            prof["row_count"] = q(conn, sql.SQL("SELECT count(*) FROM {}").format(_ident(t)))[0][0]
        except Exception as e:
            prof["errors"].append(f"count: {str(e).splitlines()[0]}")

    if minmax:
        prof["time_ranges"] = {}
        for c in t["columns"]:
            if not c["type"].startswith(TIME_TYPES):
                continue
            try:
                lo, hi = q(conn, sql.SQL("SELECT min({c}), max({c}) FROM {t}").format(
                    c=sql.Identifier(c["name"]), t=_ident(t)))[0]
                prof["time_ranges"][c["name"]] = [str(lo), str(hi)]
            except Exception as e:
                prof["errors"].append(f"min/max {c['name']}: {str(e).splitlines()[0]}")

    if samples > 0:
        try:
            with conn.cursor() as cur:
                cur.execute(sql.SQL("SELECT * FROM {} LIMIT %s").format(_ident(t)), (samples,))
                cols = [d[0] for d in cur.description]
                prof["sample_rows"] = [dict(zip(cols, r)) for r in cur.fetchall()]
        except Exception as e:
            prof["errors"].append(f"sample: {str(e).splitlines()[0]}")
    return prof


# ─────────────────────────────────────────────────────────────────────────────
# Report
# ─────────────────────────────────────────────────────────────────────────────
def _size(b: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if b < 1024:
            return f"{b:.0f} {unit}"
        b /= 1024
    return f"{b:.0f} PB"


def _md(s) -> str:
    return str(s if s is not None else "").replace("|", "\\|").replace("\n", " ")


def build_report(meta: dict, tables: dict, profiled: dict) -> str:
    L: list[str] = []
    L.append("# RDS schema discovery report\n")
    L.append(f"- Generated: {meta['generated']}")
    L.append(f"- Database: `{meta['db']}` on `{meta['host']}` as `{meta['user']}`")
    L.append(f"- Server: {meta['server_version']}")
    L.append(f"- Objects found: {len(tables)} "
             f"({sum(1 for t in tables.values() if t['kind'] in ('view', 'materialized view'))} views)")
    no_sel = [k for k, t in tables.items() if not t["can_select"]]
    if no_sel:
        L.append(f"- No SELECT privilege on {len(no_sel)} object(s): {', '.join(no_sel[:20])}"
                 + (" ..." if len(no_sel) > 20 else ""))
    L.append("\nRow counts are planner estimates unless `--exact-counts` was used. "
             "Category matches are name-based guesses: confirm them by reading the columns.\n")

    L.append("## 1. Candidate tables per AugMaint need\n")
    for cat, spec in CATEGORIES.items():
        cands = sorted(((t["categories"][cat], k) for k, t in tables.items() if cat in t["categories"]),
                       reverse=True)[:10]
        L.append(f"### {cat}\n{spec['use']}\n")
        if not cands:
            L.append("_No matching table names or columns._\n")
            continue
        L.append("| Table | Kind | Rows (est.) | Match score |")
        L.append("|---|---|---:|---:|")
        for score, k in cands:
            t = tables[k]
            L.append(f"| `{k}` | {t['kind']} | {t['row_estimate']:,} | {score} |")
        L.append("")

    L.append("## 2. All objects\n")
    L.append("| Table | Kind | Rows (est.) | Size | SELECT | Top categories |")
    L.append("|---|---|---:|---:|:-:|---|")
    for k, t in tables.items():
        cats = ", ".join(list(t["categories"])[:3])
        L.append(f"| `{k}` | {t['kind']} | {t['row_estimate']:,} | {_size(t['total_bytes'])} | "
                 f"{'yes' if t['can_select'] else 'no'} | {cats} |")
    L.append("")

    L.append("## 3. Profiled tables\n")
    for k, prof in profiled.items():
        t = tables[k]
        L.append(f"### `{k}` ({t['kind']})\n")
        if t["comment"]:
            L.append(f"_{_md(t['comment'])}_\n")
        L.append(f"- Rows: {prof.get('row_count', t['row_estimate']):,}"
                 + ("" if "row_count" in prof else " (estimate)"))
        L.append(f"- Primary key: {t['primary_key'] or 'none'}")
        for fk in t["foreign_keys"]:
            L.append(f"- FK: {fk['definition']}")
        for col, (lo, hi) in (prof.get("time_ranges") or {}).items():
            L.append(f"- `{col}` range: {lo} → {hi}")
        for err in prof.get("errors", []):
            L.append(f"- Skipped: {err}")
        L.append("\n| Column | Type | Null % | Distinct | Common values (from pg_stats) |")
        L.append("|---|---|---:|---:|---|")
        for c in t["columns"]:
            nf = c.get("null_frac")
            nd = c.get("n_distinct")
            nd_s = "" if nd is None else (f"{abs(nd) * 100:.0f}% of rows" if nd < 0 else f"{nd:.0f}")
            L.append(f"| `{c['name']}` | {c['type']} | {'' if nf is None else f'{nf * 100:.1f}'} | "
                     f"{nd_s} | {_md(c.get('common_values'))[:160]} |")
        if prof.get("sample_rows"):
            L.append(f"\nSample rows: see `schema.json` → `profiled[\"{k}\"].sample_rows`.")
        L.append("")
    return "\n".join(L)


# ─────────────────────────────────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser(description="Read-only discovery of the AugMaint RDS PostgreSQL schema.")
    ap.add_argument("--schemas", help="comma-separated schemas (default: all non-system)")
    ap.add_argument("--tables", help="comma-separated schema.table to profile (default: top candidates)")
    ap.add_argument("--profile-top", type=int, default=15, help="profile the N best-matching tables")
    ap.add_argument("--samples", type=int, default=0, help="sample rows per profiled table (default 0)")
    ap.add_argument("--exact-counts", action="store_true", help="run COUNT(*) on profiled tables")
    ap.add_argument("--no-minmax", action="store_true", help="skip min/max on date/time columns")
    ap.add_argument("--timeout", type=int, default=30, help="per-statement timeout in seconds")
    ap.add_argument("--out", default="rds_discovery", help="output folder (git-ignored)")
    args = ap.parse_args()

    schemas = [s.strip() for s in args.schemas.split(",")] if args.schemas else None

    conn, info = connect(args.timeout)
    server_version = q(conn, "SELECT version()")[0][0]
    print(f"Connected to {info['db']} on {info['host']} (read-only session)")

    tables = discover(conn, schemas)
    print(f"Found {len(tables)} tables/views")

    if args.tables:
        targets = [s.strip() for s in args.tables.split(",") if s.strip()]
        unknown = [x for x in targets if x not in tables]
        if unknown:
            print(f"  WARNING: not found: {', '.join(unknown)}")
        targets = [x for x in targets if x in tables]
    else:
        ranked = sorted(tables, key=lambda k: sum(tables[k]["categories"].values()), reverse=True)
        targets = [k for k in ranked if tables[k]["categories"]][: args.profile_top]

    profiled = {}
    for i, k in enumerate(targets, 1):
        print(f"  [{i}/{len(targets)}] profiling {k}")
        profiled[k] = profile(conn, tables[k], args.exact_counts, args.samples, not args.no_minmax)
    conn.close()

    meta = {"generated": datetime.now().isoformat(timespec="seconds"),
            "server_version": server_version, **{k: v for k, v in info.items() if k != "port"}}
    out_dir = Path(args.out) / datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "schema.json").write_text(
        json.dumps({"meta": meta, "tables": tables, "profiled": profiled}, indent=2, default=str),
        encoding="utf-8")
    (out_dir / "SCHEMA_REPORT.md").write_text(build_report(meta, tables, profiled), encoding="utf-8")
    print(f"\nWrote {out_dir / 'SCHEMA_REPORT.md'}\n      {out_dir / 'schema.json'}")
    if args.samples:
        print("NOTE: sample rows may contain plant data. Do not commit or share the output folder.")


if __name__ == "__main__":
    main()
