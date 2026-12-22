"""
Read-only access to the Augmaint database for the RCA graph.

Queries live as .sql files in kb/platform/queries/ (git-ignored: prod schema). Parameters use the
":name" style of those files and are rendered as typed SQL literals here, because the local backend
(rds-tunnel CLI) only accepts a finished SQL string.

Backends
  rds-tunnel  local developer machine; opens the SSM tunnel and forces a READ ONLY session
  psycopg2    Lambda / server; RDS_HOST, RDS_PORT, RDS_DB, RDS_USER, RDS_PASSWORD env, session set read only
"""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import socket
import subprocess
import threading
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Optional

from .config import Settings

logger = logging.getLogger("rca.db")

_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")
_PARAM = re.compile(r"(?<![:\w]):([a-z_][a-z0-9_]*)\b")
_FORBIDDEN = re.compile(r"\b(insert|update|delete|drop|alter|create|grant|revoke|truncate|copy|merge|call)\b", re.I)


class DBError(RuntimeError):
    pass


class _NoDirect(Exception):
    """No open tunnel to talk to directly: use the helper script (it opens one)."""


_TLS = threading.local()
_STATE = os.getenv("RDS_TUNNEL_STATE", r"D:\dev-tools\state\rds-tunnels.json")


def _tunnel_entry(target: str) -> Optional[dict]:
    """The open local tunnel of the target (port, database, user: no password) from the tunnel tool's state file."""
    try:
        data = json.loads(Path(_STATE).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    for e in ([data] if isinstance(data, dict) else data or []):
        if target.lower() in f"{e.get('name')} {e.get('database')}".lower():
            try:
                with socket.create_connection(("localhost", int(e["localPort"])), timeout=1):
                    return {k: e.get(k) for k in ("localPort", "database", "user")}
            except (OSError, KeyError, ValueError):
                return None
    return None


def _literal(v) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, int):
        return str(int(v))
    if isinstance(v, float):
        import math
        if not math.isfinite(v):                     # inf / nan are not SQL literals
            raise DBError("SQL parameter is not a finite number")
        return repr(float(v))
    if isinstance(v, datetime):
        return "'" + v.strftime("%Y-%m-%d %H:%M:%S") + "'"
    if isinstance(v, date):
        return "'" + v.isoformat() + "'"
    s = str(v)
    if "\x00" in s:
        raise DBError("NUL byte in SQL parameter")
    return "'" + s.replace("'", "''") + "'"


def strip_comments(sql: str) -> str:
    out = []
    for line in sql.splitlines():
        if line.strip().startswith("--"):
            continue
        out.append(re.sub(r"\s--\s.*$", "", line))
    return "\n".join(out)


def render(sql: str, params: dict) -> str:
    sql = strip_comments(sql)

    def rep(m):
        k = m.group(1)
        if k not in params:
            raise DBError(f"missing SQL parameter :{k}")
        return _literal(params[k])

    out = _PARAM.sub(rep, sql)
    # Defence in depth only: the real protection is the read-only session (SET ... READ ONLY / readonly=True) and the fixed
    # query files. Quoted values are blanked before the check, so a value that contains a keyword never blocks a query.
    body = re.sub(r"'(?:[^']|'')*'", "''", out)  # ignore words inside string literals
    if _FORBIDDEN.search(body):
        raise DBError("only read queries are allowed")
    return out


@lru_cache(maxsize=None)
def load_query(queries_dir: str, name: str) -> str:
    p = Path(queries_dir) / f"{name}.sql"
    if not p.exists():
        raise DBError(f"query file not found: {p}")
    return p.read_text(encoding="utf-8")


def _as_text(v):
    """Same text the helper script's CSV gives: NULL and empty -> None, booleans t / f, everything else str()."""
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        return "t" if v else "f"
    if isinstance(v, datetime) and v.tzinfo is None:
        frac = f"{v.microsecond:06d}".rstrip("0")                  # psql prints 09:55:25.5, not 09:55:25.500000
        return v.strftime("%Y-%m-%d %H:%M:%S") + (f".{frac}" if frac else "")
    return str(v)


def _parse_csv(text: str) -> list[dict]:
    lines = text.splitlines()
    start = None
    for i, line in enumerate(lines):
        cols = [c.strip() for c in line.split(",")]
        if cols and all(_IDENT.match(c) for c in cols):
            start = i
            break
    if start is None:
        return []
    rows = list(csv.DictReader(io.StringIO("\n".join(lines[start:]))))
    return [{k: (v if v != "" else None) for k, v in r.items()} for r in rows]


def snapshot_key(name: str, p: dict) -> str:
    """Lookup key for a recorded query result: the query plus the machine / alarm it is about (times are left out, so
    the same rows answer whenever the screen asks)."""
    parts = [name] + [str(p.get(k)) for k in ("inferenceid", "equipment_id", "alarmname") if p.get(k) not in (None, "")]
    return "|".join(parts)


_SNAP: dict = {}


def _snapshot() -> dict:
    """Test data (dev only): RCA_SNAPSHOT_URI = s3://bucket/key or a local path to the db.json of tools/make_dev_snapshot.py."""
    if not _SNAP:
        import json
        uri = os.environ["RCA_SNAPSHOT_URI"]
        if uri.startswith("s3://"):
            import boto3
            b, k = uri[5:].split("/", 1)
            raw = boto3.client("s3").get_object(Bucket=b, Key=k)["Body"].read()
        else:
            raw = open(uri, "rb").read()
        _SNAP.update(json.loads(raw))
    return _SNAP


def _snapshot_query(name: str, p: dict) -> list[dict]:
    s = _snapshot()
    if name != "selfanalysis_episodes":
        return [dict(r) for r in (s.get("replay") or {}).get(snapshot_key(name, p), [])]
    f, t = str(p.get("from_ts") or "")[:19], str(p.get("to_ts") or "9999")[:19]
    any_shop = os.getenv("RCA_SNAPSHOT_ANY_SHOP", "") == "1"   # one test machine: show it whichever shop is selected
    out = []
    for e in s.get("episodes") or []:
        if not any_shop and str(e.get("shop_id")) != str(p.get("shop_id")):
            continue
        if p.get("line") and e.get("line_name") != p.get("line"):
            continue
        if p.get("equipment_id") and e.get("equipment_id") != p.get("equipment_id"):
            continue
        if not p.get("include_closed") and e.get("status") != "OPEN":
            continue
        st, last = str(e.get("anomalystarttimestamp") or "")[:19], str(e.get("last_detection") or "")[:19]
        if (f <= st < t) or (f <= last < t) or (st < f and last >= t):
            out.append(dict(e))
    return out


_SECRET: dict = {}


def _db_secret() -> dict:
    """Read-only DB login from AWS Secrets Manager (secret name in RDS_SECRET_NAME), read once per container.
    Accepts the usual key names (host, port, username / user, password, dbname / database / db_name)."""
    if not _SECRET:
        import json
        from urllib.parse import unquote, urlparse

        import boto3
        raw = boto3.client("secretsmanager").get_secret_value(SecretId=_secret_name())["SecretString"]
        d = json.loads(raw)
        # The Augmaint secret maps (msil_<env>_augmaint_readonlydbsecretmap) hold one connection string per vendor:
        #   {"msil": "postgresql://user:pass@host:5432/db"}. Plain RDS secrets hold host / username / password / dbname.
        uri = d.get(os.getenv("RCA_DB_VENDOR", "msil")) if isinstance(d, dict) else None
        if isinstance(uri, str) and "://" in uri:
            u = urlparse(uri)
            _SECRET.update(host=u.hostname, port=u.port, username=unquote(u.username or ""), password=unquote(u.password or ""),
                           dbname=(u.path or "/").lstrip("/"))
        else:
            _SECRET.update(host=d.get("host") or d.get("hostname"), port=d.get("port"), username=d.get("username") or d.get("user"),
                           password=d.get("password"), dbname=d.get("dbname") or d.get("database") or d.get("db_name"))
    return _SECRET


def _secret_name() -> str:
    """RDS_SECRET_NAME, else the read-only secret map every Augmaint Lambda already gets (AUGMAINT_DB_SECRET_MAP_READONLY)."""
    return os.getenv("RDS_SECRET_NAME") or os.environ["AUGMAINT_DB_SECRET_MAP_READONLY"]


class ReadOnlyDB:
    def __init__(self, settings: Settings | None = None):
        self.s = settings or Settings()

    def query(self, name: str, **params) -> list[dict]:
        sql = render(load_query(str(self.s.queries_dir), name), params)
        if self.s.db_backend == "none":
            # deployment without data (dev): no database, every query returns no rows, so the screen says "no alarms"
            return []
        if self.s.db_backend == "snapshot":
            return _snapshot_query(name, params)
        if self.s.db_backend == "psycopg2":
            return self._psycopg2(sql)
        if os.getenv("RCA_DB_DIRECT", "1") != "0":
            # One kept-open, read-only connection through the tunnel that is already open (about 0.2 s per query) instead of
            # starting PowerShell + the helper script + psql for every query (10 to 70 s in the trial).
            try:
                return self._direct(sql)
            except _NoDirect:
                pass
            except DBError:
                raise
            except Exception as e:
                logger.warning("direct query failed, using the helper script: %s", str(e)[:150])
        return self._tunnel(sql)

    def _direct(self, sql: str) -> list[dict]:
        import psycopg2
        import psycopg2.extras
        ent = _tunnel_entry(self.s.rds_tunnel_target)
        if not ent:
            raise _NoDirect()
        for attempt in (1, 2):
            conn = getattr(_TLS, "conn", None)
            if conn is None or conn.closed or getattr(_TLS, "ent", None) != ent:
                if conn is not None and not conn.closed:
                    conn.close()
                # no password here: the connection library takes it from the environment of the tunnel tool
                conn = psycopg2.connect(host="localhost", port=int(ent["localPort"]), dbname=ent["database"], user=ent["user"],
                                        sslmode="require", connect_timeout=10, application_name="rca-readonly")
                conn.autocommit = True
                with conn.cursor() as cur:
                    cur.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")     # same rule as the helper script
                    cur.execute("SET statement_timeout = 60000")
                _TLS.conn, _TLS.ent = conn, ent
            try:
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute(sql)
                    rows = cur.fetchall()
                return [{k: _as_text(v) for k, v in r.items()} for r in rows]
            except (psycopg2.OperationalError, psycopg2.InterfaceError):
                try:
                    conn.close()
                except Exception:
                    pass
                _TLS.conn = None
                if attempt == 2:
                    raise
            except psycopg2.Error as e:
                raise DBError(f"query failed: {str(e).strip()[:300]}")
        return []

    def _tunnel(self, sql: str) -> list[dict]:
        cmd = ["pwsh", "-NoProfile", "-File", self.s.rds_tunnel_cmd, "query", self.s.rds_tunnel_target,
               "-Sql", " ".join(sql.split()), "-Csv"]
        for attempt in (1, 2):
            r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240)
            if r.returncode == 0:
                return _parse_csv(r.stdout)
            err = (r.stderr or r.stdout or "")[-500:]
            if "SSO" in err and "expired" in err:
                raise DBError("AWS SSO session expired: run 'aws sso login'")
            if attempt == 1 and ("closed the connection" in err or "could not connect" in err):
                # a stale tunnel: close and retry once
                subprocess.run(["pwsh", "-NoProfile", "-File", self.s.rds_tunnel_cmd, "close", "all"],
                               capture_output=True, timeout=60)
                continue
            raise DBError(f"query failed: {err.strip()[:300]}")
        return []

    def _psycopg2(self, sql: str) -> list[dict]:
        import psycopg2
        import psycopg2.extras

        c = _db_secret() if (os.getenv("RDS_SECRET_NAME") or os.getenv("AUGMAINT_DB_SECRET_MAP_READONLY")) else {}
        conn = psycopg2.connect(host=c.get("host") or os.environ["RDS_HOST"], port=int(c.get("port") or os.getenv("RDS_PORT", "5432")),
                                dbname=c.get("dbname") or os.environ["RDS_DB"], user=c.get("username") or os.environ["RDS_USER"],
                                password=c.get("password") or os.environ["RDS_PASSWORD"], connect_timeout=15)
        # No startup "options": RDS Proxy (the UAT / prod path) refuses them ("doesn't support command-line options").
        # The same two settings are made right after connecting instead.
        try:
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
                cur.execute("SET statement_timeout = 60000")
            conn.set_session(readonly=True, autocommit=True)
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql)
                return [{k: _as_text(v) for k, v in r.items()} for r in cur.fetchall()]
        finally:
            conn.close()
