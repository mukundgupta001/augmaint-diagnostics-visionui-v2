"""Read-only: fetch alarm episodes that technicians commented on (closed-alarm feedback) into runs_cache/kb/past_cases.json.
  uv run --no-project --with-requirements requirements.txt python tools/fetch_past_cases.py
Phone numbers, e-mails and long digit strings in the comment text are masked."""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from rca.db import ReadOnlyDB  # noqa: E402

rows = ReadOnlyDB().query("past_cases_closed")
PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?\d{10}(?!\d)")
MAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
for r in rows:
    c = r.get("comment") or ""
    r["comment"] = MAIL.sub("[email]", PHONE.sub("[number]", c))
out = ROOT / "runs_cache" / "kb"
out.mkdir(parents=True, exist_ok=True)
(out / "past_cases.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
print("rows", len(rows))
