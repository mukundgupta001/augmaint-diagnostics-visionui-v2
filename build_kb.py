"""
build_kb.py
===========
Ingestion script: converts the source documents in kb_sources/ into the
structured Knowledge Base under kb/.

Inputs  (kb_sources/):
  cluster_map.xlsx        -> kb/cluster_map.yaml   (equipment -> cluster -> use-cases)
  msil_specs.xlsx         -> kb/standards/*.yaml    (MSIL spec guidelines by subsystem)
  usecase_docs/<ID>.pdf   -> kb/usecases/<ID>/model_doc.yaml  (extracted model text)

It NEVER writes parts/inventory data. It is conservative: it will not overwrite
a hand-authored use-case that already has content unless you pass --force.

Usage:
  python build_kb.py                 # generate everything
  python build_kb.py --dry-run       # show what would happen, write nothing
  python build_kb.py --only cluster  # cluster | standards | usecases
  python build_kb.py --force         # overwrite existing generated files
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

try:
    import yaml
except Exception:
    print("ERROR: PyYAML is required. pip install pyyaml")
    sys.exit(1)

try:
    import pandas as pd
except Exception:
    print("ERROR: pandas is required. pip install pandas openpyxl")
    sys.exit(1)

SRC = Path("kb_sources")
KB = Path("kb")


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────
def _norm(s) -> str:
    return re.sub(r"\s+", " ", str(s)).strip()


def _write_yaml(path: Path, data, dry: bool, force: bool, banner: str = ""):
    if path.exists() and not force:
        print(f"  SKIP (exists, use --force): {path}")
        return
    if dry:
        print(f"  DRY-RUN would write: {path}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        if banner:
            f.write(banner)
        yaml.safe_dump(data, f, sort_keys=False, allow_unicode=True, width=100)
    print(f"  WROTE: {path}")


def _read_excel_sheets(path: Path) -> dict:
    """Return {sheet_name: DataFrame} for all sheets, or {} if file missing."""
    if not path.exists():
        print(f"  (missing) {path}")
        return {}
    try:
        xls = pd.read_excel(path, sheet_name=None, engine="openpyxl", header=None)
        print(f"  read {path} - sheets: {list(xls.keys())}")
        return xls
    except Exception as e:
        print(f"  ERROR reading {path}: {e}")
        return {}


def _pick_sheet(sheets: dict, *candidates) -> pd.DataFrame | None:
    lower = {k.lower(): k for k in sheets}
    for c in candidates:
        for lk, orig in lower.items():
            if c.lower() in lk:
                return sheets[orig]
    return None


# ─────────────────────────────────────────────────────────────────────────────
# 1. Cluster map  (cluster_map.xlsx -> kb/cluster_map.yaml)
# ─────────────────────────────────────────────────────────────────────────────
def build_cluster_map(dry: bool, force: bool):
    print("\n[cluster] building cluster_map.yaml")
    sheets = _read_excel_sheets(SRC / "cluster_map.xlsx")
    if not sheets:
        print("  No cluster_map.xlsx - keeping existing kb/cluster_map.yaml")
        return

    # These sheet-name guesses are based on the shared "RAG cluster info" workbook.
    # Adjust the candidate strings if your sheet names differ - the script prints
    # the sheet names it found above so you can see what to match.
    df_uc = _pick_sheet(sheets, "usecase", "cluster to use", "cluster_usecase")
    df_eq = _pick_sheet(sheets, "equipment", "mapping", "eqpt", "machine")

    if df_uc is None and df_eq is None:
        print("  Could not identify cluster sheets. Sheets found above.")
        print("  Edit build_kb.py _pick_sheet() candidates to match your workbook,")
        print("  or hand-edit kb/cluster_map.yaml directly.")
        return

    # NOTE: because real workbook layouts vary (merged cells, header rows, etc.),
    # this step emits a STARTER cluster_map.yaml with the raw rows captured as
    # comments so a human can finalise it. This is safer than guessing the exact
    # column positions and silently producing a wrong mapping.
    lines = [
        "# ─────────────────────────────────────────────────────────────────\n",
        "# AugMaint Cluster Map - GENERATED STARTER from cluster_map.xlsx\n",
        "# REVIEW REQUIRED: verify equipment_ids and machine_short_names below.\n",
        "# See kb/cluster_map.yaml that already ships as a working example.\n",
        "# ─────────────────────────────────────────────────────────────────\n",
        "version: \"1.0\"\n\n",
        "clusters: {}\n\n",
        "machine_short_names: {}\n\n",
        "# ── Raw rows captured from the workbook for your reference ──\n",
    ]
    for name, df in sheets.items():
        lines.append(f"# --- sheet: {name} ---\n")
        preview = df.head(40).fillna("").astype(str)
        for _, row in preview.iterrows():
            vals = [v for v in row.tolist() if v.strip()]
            if vals:
                lines.append("#   " + " | ".join(vals) + "\n")

    out = KB / "cluster_map.generated.yaml"
    if dry:
        print(f"  DRY-RUN would write: {out}")
        return
    out.write_text("".join(lines), encoding="utf-8")
    print(f"  WROTE STARTER: {out}")
    print("  -> Review it, then rename to kb/cluster_map.yaml when finalised.")


# ─────────────────────────────────────────────────────────────────────────────
# 2. Standards  (msil_specs.xlsx -> kb/standards/*.yaml)
# ─────────────────────────────────────────────────────────────────────────────
_SUBSYSTEM_KEYWORDS = {
    "spindle": ["spindle"],
    "servo": ["servo", "axis", "ball screw", "encoder"],
    "atc": ["atc", "tool changer", "gearbox"],
    "coolant": ["coolant", "chiller", "cooling"],
    "lubrication": ["lube", "lubric", "grease"],
    "safety": ["loto", "lock out", "safety", "interlock", "guard"],
    "electrical": ["plc", "vfd", "cable", "wiring", "servo amp", "insulation",
                   "got", "network", "cc-link", "controller"],
    "general": [],
}


def _classify_subsystem(text: str) -> str:
    t = text.lower()
    for sub, kws in _SUBSYSTEM_KEYWORDS.items():
        if sub == "general":
            continue
        if any(k in t for k in kws):
            return sub
    return "general"


def build_standards(dry: bool, force: bool):
    print("\n[standards] building standards/*.yaml")
    sheets = _read_excel_sheets(SRC / "msil_specs.xlsx")
    if not sheets:
        print("  No msil_specs.xlsx - keeping existing kb/standards/")
        return

    # Use the first sheet with the most rows as the spec list
    df = max(sheets.values(), key=lambda d: len(d))
    df = df.fillna("").astype(str)

    grouped: dict[str, list] = {}
    spec_id = 0
    for _, row in df.iterrows():
        cells = [_norm(c) for c in row.tolist() if _norm(c)]
        if not cells:
            continue
        text = " ".join(cells)
        # Skip obvious header rows
        if len(text) < 12 or text.lower().startswith(("sr", "s.no", "point", "description")):
            continue
        # Try to read a leading number as the spec id
        m = re.match(r"^(\d{1,3})\b", text)
        if m:
            spec_id = int(m.group(1))
            body = _norm(text[m.end():])
        else:
            spec_id += 1
            body = text
        if not body:
            continue
        sub = _classify_subsystem(body)
        grouped.setdefault(sub, []).append({
            "id": spec_id,
            "subsystem": [sub],
            "tags": [],
            "plain_language": body[:600],
            "relevant_to_usecases": [],   # fill in per your judgement
        })

    banner = ("# GENERATED from msil_specs.xlsx by build_kb.py\n"
              "# REVIEW: set relevant_to_usecases and simplify wording to plain English.\n\n")
    for sub, items in grouped.items():
        data = {"category": f"{sub.title()} standards",
                "source": "MSIL Machine Specification Guidelines",
                "standards": items}
        _write_yaml(KB / "standards" / f"{sub}.generated.yaml", data, dry, force, banner)
    print(f"  Grouped {sum(len(v) for v in grouped.values())} specs into "
          f"{len(grouped)} subsystem file(s).")


# ─────────────────────────────────────────────────────────────────────────────
# 3. Use-case model docs  (usecase_docs/<ID>.pdf -> kb/usecases/<ID>/model_doc.yaml)
# ─────────────────────────────────────────────────────────────────────────────
def _extract_pdf_text(path: Path) -> str:
    try:
        import pdfplumber
        parts = []
        with pdfplumber.open(str(path)) as pdf:
            for page in pdf.pages:
                t = page.extract_text()
                if t:
                    parts.append(t)
        return "\n".join(parts)
    except ImportError:
        pass
    try:
        import PyPDF2
        with open(path, "rb") as fh:
            reader = PyPDF2.PdfReader(fh)
            return "\n".join(p.extract_text() or "" for p in reader.pages)
    except Exception as e:
        print(f"    PDF extract failed for {path}: {e}")
        return ""


def build_usecases(dry: bool, force: bool):
    print("\n[usecases] building usecases/<ID>/model_doc.yaml from PDFs")
    doc_dir = SRC / "usecase_docs"
    if not doc_dir.exists():
        print(f"  No {doc_dir} - keeping existing kb/usecases/")
        return

    for pdf in sorted(doc_dir.glob("*.pdf")):
        uid = pdf.stem.upper()
        text = _extract_pdf_text(pdf)
        if not text.strip():
            print(f"  {uid}: no text extracted, skipping")
            continue

        # Emit a model_doc scaffold with the raw extracted text in a review field.
        # A human (or a follow-up LLM pass) turns raw_extract into the plain
        # fields. We DO NOT auto-fill how_it_works etc. from raw PDF text to avoid
        # shipping jargon-heavy content.
        data = {
            "usecase_id": uid,
            "display_name": f"{uid} (set display name)",
            "image_prefix": uid,
            "model_algorithm": "",
            "what_this_monitors": "",
            "how_it_works": "",
            "alarm_trigger": "",
            "how_to_read_the_chart": "",
            "parameters_monitored": [],
            "key_relationship": "",
            "historical_example": "",
            "_raw_extract_review": text[:8000],
        }
        banner = (f"# GENERATED scaffold from usecase_docs/{pdf.name} by build_kb.py\n"
                  f"# REVIEW: fill the plain-language fields from _raw_extract_review,\n"
                  f"# then DELETE _raw_extract_review. Keep language simple (no ML jargon).\n\n")
        _write_yaml(KB / "usecases" / uid / "model_doc.generated.yaml",
                    data, dry, force, banner)


# ─────────────────────────────────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser(description="Build kb/ from kb_sources/")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="overwrite generated files")
    ap.add_argument("--only", choices=["cluster", "standards", "usecases"])
    args = ap.parse_args()

    if not SRC.exists():
        print(f"kb_sources/ not found. Create it and drop your files in (see kb_sources/README.md).")
        sys.exit(1)

    print(f"Ingesting from {SRC.resolve()}  ->  {KB.resolve()}")
    print(f"(dry_run={args.dry_run}, force={args.force})")

    if args.only in (None, "cluster"):
        build_cluster_map(args.dry_run, args.force)
    if args.only in (None, "standards"):
        build_standards(args.dry_run, args.force)
    if args.only in (None, "usecases"):
        build_usecases(args.dry_run, args.force)

    print("\nDone. Generated files use a '.generated' suffix so they never clobber")
    print("hand-authored KB. Review them, then rename (drop '.generated') to activate.")
    print("Verify with: python -c \"from kb_manager import get_manifest; print(get_manifest().status())\"")


if __name__ == "__main__":
    main()
