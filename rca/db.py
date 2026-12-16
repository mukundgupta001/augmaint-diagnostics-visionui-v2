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
import logging
import os
import re
import subprocess
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path

from .config import Settings

logger = logging.getLogger("rca.db")

_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")
_PARAM = re.compile(r"(?<![:\w]):([a-z_][a-z0-9_]*)\b")
_FORBIDDEN = re.compile(r"\b(insert|update|delete|drop|alter|create|grant|revoke|truncate|copy|merge|call)\b", re.I)


class DBError(RuntimeError):
    pass


def _literal(v) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, int):
        return str(int(v))
    if isinstance(v, float):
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
    # Defence in depth: the session is already read only; refuse anything that is not a read.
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


class ReadOnlyDB:
    def __init__(self, settings: Settings | None = None):
        self.s = settings or Settings()

    def query(self, name: str, **params) -> list[dict]:
        sql = render(load_query(str(self.s.queries_dir), name), params)
        if self.s.db_backend == "psycopg2":
            return self._psycopg2(sql)
        return self._tunnel(sql)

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

        conn = psycopg2.connect(host=os.environ["RDS_HOST"], port=int(os.getenv("RDS_PORT", "5432")),
                                dbname=os.environ["RDS_DB"], user=os.environ["RDS_USER"],
                                password=os.environ["RDS_PASSWORD"], connect_timeout=15,
                                options="-c default_transaction_read_only=on -c statement_timeout=60000")
        try:
            conn.set_session(readonly=True, autocommit=True)
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql)
                return [{k: (None if v is None else str(v)) for k, v in r.items()} for r in cur.fetchall()]
        finally:
            conn.close()
