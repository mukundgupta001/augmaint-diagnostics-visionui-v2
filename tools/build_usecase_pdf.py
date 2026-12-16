"""
tools/build_usecase_pdf.py
==========================
Builds one knowledge-base PDF per alarm stream from the extracted facts
(_research/raw/glue_streams/out/<CODE>/facts.json + eda/ + samples/).

The PDF follows the structure of the team's existing use-case documents
(AGM / SHM / AHM / GAHM): field, problem, summary, data collection,
preprocessing, EDA with plots, model / rule selection, alarm trigger,
how the pipeline produces the chart, real-time flow, feedback loop,
plus technician checks, known gaps and an evidence index.

Output is CONFIDENTIAL (prod facts): written to docs/platform/usecase_pdfs/,
which is git-ignored.

Usage:
  uv run --with reportlab --with matplotlib --with pillow python tools/build_usecase_pdf.py            # all streams
  uv run --with reportlab --with matplotlib --with pillow python tools/build_usecase_pdf.py FILLING    # one stream
"""

from __future__ import annotations

import json
import sys
import textwrap
from datetime import date
from html import escape
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch
from PIL import Image as PILImage
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    Image, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
)

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "_research" / "raw" / "glue_streams" / "out"
SRC_MO = ROOT / "_research" / "raw" / "modelops_kb" / "out"  # ModelOps use cases (training + inferencing pipeline)


def src_dir(code: str) -> Path:
    return SRC_MO / code if (SRC_MO / code / "facts.json").exists() else SRC / code
OUT = ROOT / "docs" / "platform" / "usecase_pdfs"

# ── Fonts: DejaVu (ships with matplotlib) covers ≥ ± σ → etc. ────────────────
_FONT_DIR = Path(matplotlib.get_data_path()) / "fonts" / "ttf"
pdfmetrics.registerFont(TTFont("DejaVu", str(_FONT_DIR / "DejaVuSans.ttf")))
pdfmetrics.registerFont(TTFont("DejaVu-Bold", str(_FONT_DIR / "DejaVuSans-Bold.ttf")))
pdfmetrics.registerFont(TTFont("DejaVu-Oblique", str(_FONT_DIR / "DejaVuSans-Oblique.ttf")))
pdfmetrics.registerFont(TTFont("DejaVuMono", str(_FONT_DIR / "DejaVuSansMono.ttf")))
from reportlab.pdfbase.pdfmetrics import registerFontFamily  # noqa: E402

registerFontFamily("DejaVu", normal="DejaVu", bold="DejaVu-Bold", italic="DejaVu-Oblique",
                   boldItalic="DejaVu-Bold")

NAVY = colors.HexColor("#1e3a8a")
GREY = colors.HexColor("#64748b")
LIGHT = colors.HexColor("#eef2ff")

_ss = getSampleStyleSheet()
S = {
    "title": ParagraphStyle("title", parent=_ss["Title"], fontName="DejaVu-Bold", fontSize=17,
                            leading=22, textColor=NAVY, alignment=TA_CENTER),
    "sub": ParagraphStyle("sub", parent=_ss["Normal"], fontName="DejaVu", fontSize=9.5,
                          textColor=GREY, alignment=TA_CENTER, leading=13),
    "h1": ParagraphStyle("h1", parent=_ss["Heading1"], fontName="DejaVu-Bold", fontSize=13,
                         textColor=NAVY, spaceBefore=10, spaceAfter=5),
    "h2": ParagraphStyle("h2", parent=_ss["Heading2"], fontName="DejaVu-Bold", fontSize=10.5,
                         textColor=colors.black, spaceBefore=7, spaceAfter=3),
    "body": ParagraphStyle("body", parent=_ss["Normal"], fontName="DejaVu", fontSize=9,
                           leading=12.5, spaceAfter=4),
    "bul": ParagraphStyle("bul", parent=_ss["Normal"], fontName="DejaVu", fontSize=9,
                          leading=12.5, leftIndent=12, bulletIndent=3, spaceAfter=1.5),
    "small": ParagraphStyle("small", parent=_ss["Normal"], fontName="DejaVu", fontSize=7.5,
                            leading=9.5, textColor=GREY),
    "cell": ParagraphStyle("cell", parent=_ss["Normal"], fontName="DejaVu", fontSize=7.6, leading=9.6),
    "cellb": ParagraphStyle("cellb", parent=_ss["Normal"], fontName="DejaVu-Bold", fontSize=7.6,
                            leading=9.6, textColor=colors.white),
    "cap": ParagraphStyle("cap", parent=_ss["Normal"], fontName="DejaVu-Oblique", fontSize=8,
                          textColor=GREY, alignment=TA_CENTER, spaceAfter=6),
    "mono": ParagraphStyle("mono", parent=_ss["Normal"], fontName="DejaVuMono", fontSize=7.6,
                           leading=10, leftIndent=6, backColor=colors.HexColor("#f8fafc")),
}
PAGE_W = A4[0] - 36 * mm


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────
def txt(v) -> str:
    """Any JSON value -> safe paragraph text."""
    if v is None or v == "" or v == [] or v == {}:
        return "—"
    if isinstance(v, (list, tuple)):
        return "; ".join(txt(x) for x in v)
    if isinstance(v, dict):
        return "; ".join(f"{k}: {txt(x)}" for k, x in v.items())
    return escape(str(v)).replace("\n", "<br/>")


# facts.json written by different extractors sometimes holds a plain string where a dict / list of
# dicts is expected. These helpers keep the document builder tolerant of both shapes.
_PRIMARY = {"name", "step", "location", "cause", "action", "element", "topic", "file", "ref", "id", "n"}


class _Str(dict):
    """A string item presented as a dict: its text is returned for the first-column keys."""

    def __init__(self, text):
        super().__init__()
        self._t = text

    def get(self, k, default=None):
        return self._t if k in _PRIMARY else default


def _items(v):
    if v in (None, "", {}):
        return []
    if isinstance(v, dict):
        v = [v]
    if not isinstance(v, (list, tuple)):
        v = [v]
    return [x if isinstance(x, dict) else _Str(x if isinstance(x, str) else txt(x)) for x in v]


def _dict(v):
    if isinstance(v, dict):
        return v
    return {} if v in (None, "", []) else {"value": v}


def P(v, style="body"):
    return Paragraph(txt(v) if not isinstance(v, str) else escape(v).replace("\n", "<br/>"), S[style])


def bullets(items, style="bul"):
    out = []
    for it in items or []:
        if it in (None, ""):
            continue
        out.append(Paragraph(txt(it), S[style], bulletText="•"))
    return out


def table(rows, header, widths=None):
    if not rows:
        return [P("—")]
    data = [[Paragraph(escape(h), S["cellb"]) for h in header]]
    for r in rows:
        data.append([Paragraph(txt(c), S["cell"]) for c in r])
    n = len(header)
    widths = widths or [PAGE_W / n] * n
    t = Table(data, colWidths=widths, repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), NAVY),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#cbd5e1")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
        ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
    ]))
    return [t, Spacer(1, 4)]


def kv_table(d: dict, keys=None):
    keys = keys or list(d.keys())
    rows = [[k.replace("_", " "), d.get(k)] for k in keys if k in d]
    return table(rows, ["Item", "Value"], [38 * mm, PAGE_W - 38 * mm])


def img(path: Path, max_w=PAGE_W, max_h=125 * mm, caption=None):
    if not path or not path.exists():
        return [P(f"(image not found: {path.name if path else '—'})", "small")]
    with PILImage.open(path) as im:
        w, h = im.size
    scale = min(max_w / w, max_h / h)
    flow = [Image(str(path), width=w * scale, height=h * scale)]
    if caption:
        flow.append(Paragraph(escape(caption), S["cap"]))
    return [KeepTogether(flow)]


def pipeline_diagram(steps: list, out_png: Path, title: str) -> Path:
    """Vertical flowchart of the Glue job steps (data → features → rule → chart → DB)."""
    steps = steps or []
    n = max(len(steps), 1)
    fig_h = 0.95 * n + 0.8
    fig, ax = plt.subplots(figsize=(8.2, fig_h), dpi=150)
    ax.set_xlim(0, 10)
    ax.set_ylim(0, n + 0.6)
    ax.axis("off")
    palette = ["#1e3a8a", "#0f766e", "#6d28d9", "#b45309", "#065f46"]
    for i, s in enumerate(steps):
        y = n - i - 0.2
        name = str(s.get("name") or f"Step {i + 1}")
        what = textwrap.shorten(str(s.get("what") or ""), width=150, placeholder="…")
        c = palette[min(i * len(palette) // n, len(palette) - 1)]
        ax.add_patch(FancyBboxPatch((0.3, y - 0.72), 9.4, 0.72, boxstyle="round,pad=0.02,rounding_size=0.12",
                                    fc=c, ec=c, alpha=0.93))
        ax.text(0.55, y - 0.24, f"{s.get('n', i + 1)}. {name}", color="white", fontsize=8.6,
                fontweight="bold", va="center")
        ax.text(0.55, y - 0.53, "\n".join(textwrap.wrap(what, 120))[:240], color="white", fontsize=6.4,
                va="center")
        if i < n - 1:
            ax.annotate("", xy=(5, y - 0.95), xytext=(5, y - 0.74),
                        arrowprops=dict(arrowstyle="-|>", color="#334155", lw=1.2))
    ax.set_title(title, fontsize=10, color="#1e3a8a", fontweight="bold")
    fig.tight_layout()
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, bbox_inches="tight")
    plt.close(fig)
    return out_png


def _footer(code):
    def draw(canvas, doc):
        canvas.saveState()
        canvas.setFont("DejaVu", 7.5)
        canvas.setFillColor(colors.HexColor("#2563eb"))
        canvas.drawCentredString(A4[0] / 2, A4[1] - 10 * mm, "Information Classification: Confidential")
        canvas.setFillColor(GREY)
        canvas.drawString(18 * mm, 10 * mm, f"AugMaint KB · {code} · generated {date.today().isoformat()} from code + data")
        canvas.drawRightString(A4[0] - 18 * mm, 10 * mm, f"Page {doc.page}")
        canvas.restoreState()
    return draw


# ─────────────────────────────────────────────────────────────────────────────
# Document
# ─────────────────────────────────────────────────────────────────────────────
def build(code: str) -> Path:
    d = src_dir(code)
    f = json.loads((d / "facts.json").read_text(encoding="utf-8"))
    story: list = []
    H1 = lambda t: story.append(Paragraph(escape(t), S["h1"]))  # noqa: E731
    H2 = lambda t: story.append(Paragraph(escape(t), S["h2"]))  # noqa: E731

    title = f.get("title") or code
    story += [Spacer(1, 6), Paragraph(escape(f"A SYSTEM AND METHOD FOR {title.upper()}"), S["title"]),
              Paragraph(escape(f"AugMaint knowledge base · use-case code {code} · DB use case "
                               f"{textwrap.shorten(str(f.get('db_usecase_id') or 'not registered'), 60, placeholder=' (see §10)')}"
                               f" · alarm text: "
                               f"{', '.join(f.get('alarm_text_in_db') or []) or '—'}"), S["sub"]),
              Paragraph("Generated from the live pipeline code (Glue / training / inferencing), its configuration, the Augmaint PROD "
                        "database (read-only) and a reproduction of the job on its own input data. "
                        "Statements marked <i>engineering judgement</i> need confirmation by a process engineer.",
                        S["sub"]), Spacer(1, 8)]

    jobs = _dict(f.get("glue_jobs"))
    inf = _dict(jobs.get("inference"))
    tr = jobs.get("training")
    story += kv_table({
        "plant / shop": f.get("plant_shop"), "machine type": f.get("machine_type"),
        "machines": [f"{m.get('name') or ''} ({m.get('equipment_id') or ''}, {m.get('line') or ''})"
                     for m in _items(f.get("machines"))],
        "inference job": inf.get("name"), "schedule": f"{inf.get('schedule_cron_utc') or '—'} UTC · {inf.get('schedule_ist') or '—'}",
        "training job": (tr or {}).get("name") if isinstance(tr, dict) else (tr or "none"),
        "model ids written": f.get("model_ids_in_db"),
    })

    H1("1. Field of the Invention")
    story.append(P(f.get("field")))
    H1("2. Problem Statement")
    story.append(P(f.get("problem_statement")))
    H1("3. Summary of the Invention")
    story.append(P(f.get("summary")))

    H1("4. Data Collection and Connectivity")
    dc = _dict(f.get("data_collection"))
    story.append(P(dc.get("connectivity")))
    H2("Input data read by the job")
    story += table([[i.get("location"), i.get("format"), i.get("window"), i.get("evidence")]
                    for i in _items(dc.get("inputs"))],
                   ["Location", "Format", "Window", "Evidence"],
                   [60 * mm, 32 * mm, 38 * mm, PAGE_W - 130 * mm])
    H2("Signals used")
    story += table([[s.get("name"), s.get("meaning"), s.get("unit"), s.get("evidence")]
                    for s in _items(dc.get("signals"))],
                   ["Signal", "Meaning", "Unit", "Evidence"],
                   [48 * mm, 70 * mm, 18 * mm, PAGE_W - 136 * mm])
    if dc.get("sampling"):
        story.append(P(f"Sampling: {dc.get('sampling')}"))

    H1("5. Data Preprocessing")
    story += table([[i + 1, p.get("step"), p.get("detail"), p.get("evidence")]
                    for i, p in enumerate(_items(f.get("preprocessing")))],
                   ["#", "Step", "Detail", "Evidence"], [8 * mm, 36 * mm, 98 * mm, PAGE_W - 142 * mm])

    H1("6. Data Understanding and Exploratory Analysis")
    eda = _dict(f.get("eda"))
    story.append(P(f"Performed by: {txt(eda.get('performed_by'))}. Window: {txt(eda.get('window'))}. "
                   f"Rows: {txt(eda.get('rows'))}. Machines: {txt(eda.get('machines'))}."))
    for i, fig in enumerate(_items(eda.get("figures")), 1):
        story += img(d / fig.get("file", ""), caption=f"Figure 6.{i}: {fig.get('title') or ''}")
        if fig.get("observations"):
            story.append(Paragraph("<b>Key observations</b>", S["body"]))
            story += bullets(fig.get("observations"))
        if fig.get("technical_inference"):
            story.append(Paragraph("<b>Technical inference</b>", S["body"]))
            story += bullets(fig.get("technical_inference"))
        story.append(Spacer(1, 4))
    if eda.get("key_findings"):
        H2("Key findings from the EDA")
        story += bullets(eda.get("key_findings"))
    if eda.get("limitations"):
        H2("Limitations of this analysis")
        story += bullets(eda.get("limitations"))

    H1("7. Model / Rule Selection and Training")
    m = _dict(f.get("model"))
    story += kv_table(m, [k for k in ["type", "algorithm", "features", "target", "baseline",
                                      "training", "why_this_approach", "evidence"] if k in m])

    ts = _items(f.get("training_steps"))
    if ts:
        H2("How the model is trained and registered")
        tdiag = pipeline_diagram(ts, d / "pdf_assets" / "training.png", f"{title}: training flow")
        story += img(tdiag, max_h=150 * mm, caption="Figure 7.1: Training flow, from raw data to the registered model")
        story += table([[x.get("n"), x.get("name"), x.get("what"), x.get("evidence")] for x in ts],
                       ["#", "Step", "What happens", "Evidence"], [8 * mm, 32 * mm, 102 * mm, PAGE_W - 142 * mm])

    H1("8. Predictive Alarm: Explanation of Alarm Trigger")
    ar = _dict(f.get("alarm_rule"))
    story.append(P(ar.get("plain")))
    if ar.get("formula"):
        H2("Formula")
        story.append(Paragraph(txt(ar.get("formula")), S["mono"]))
    H2("Thresholds")
    story += table([[t.get("name"), t.get("value"), t.get("unit"), t.get("evidence")]
                    for t in _items(ar.get("thresholds"))],
                   ["Threshold", "Value", "Unit", "Evidence"], [55 * mm, 40 * mm, 20 * mm, PAGE_W - 115 * mm])
    extra = {k: ar.get(k) for k in ["persistence", "severity_levels", "evidence"] if ar.get(k)}
    if extra:
        story += kv_table(extra)

    story.append(PageBreak())
    H1("9. How the Pipeline Produces the Alarm and the Chart")
    diag = pipeline_diagram(_items(f.get("pipeline_steps")), d / "pdf_assets" / "pipeline.png",
                            f"{title}: Glue job flow (daily)")
    story += img(diag, max_h=210 * mm, caption="Figure 9.1: Steps the Glue job runs, from raw data to the alarm row and chart")
    H2("Pipeline steps with code references")
    story += table([[s.get("n"), s.get("name"), s.get("what"), s.get("evidence")]
                    for s in _items(f.get("pipeline_steps"))],
                   ["#", "Step", "What happens", "Evidence"], [8 * mm, 32 * mm, 102 * mm, PAGE_W - 142 * mm])
    ch = _dict(f.get("chart"))
    H2("Chart produced by the job")
    story += kv_table(ch, [k for k in ["bucket", "key_pattern", "title_pattern", "layout"] if k in ch])
    story += table([[e.get("element"), e.get("meaning")] for e in _items(ch.get("elements"))],
                   ["Chart element", "Meaning"], [55 * mm, PAGE_W - 55 * mm])
    if ch.get("how_generated"):
        H2("How the code draws the chart")
        story += table([[i + 1, s.get("step"), s.get("evidence")] for i, s in enumerate(_items(ch["how_generated"]))],
                       ["#", "Step", "Evidence"], [8 * mm, 120 * mm, PAGE_W - 128 * mm])
    H2("How to read the chart")
    story.append(P(ch.get("how_to_read")))
    samples = ch.get("sample_files") or []
    if samples:
        for i, s in enumerate(samples, 1):
            story += img(d / s, max_h=120 * mm, caption=f"Figure 9.{i + 1}: real anomaly chart from production ({Path(s).name})")
    else:
        story.append(P("No production anomaly chart exists yet for this stream (no alarm has been written).", "small"))

    H1("10. Output Written to Augmaint")
    dw = _dict(f.get("db_write"))
    story += kv_table({k: dw.get(k) for k in ["table", "alarmname_written", "modelid_written", "evidence"]})
    cols = _dict(dw.get("columns"))
    if isinstance(cols, dict) and cols:
        story += table([[k, v] for k, v in cols.items()], ["Column", "Value / source"],
                       [45 * mm, PAGE_W - 45 * mm])

    H1("11. Live Status (Augmaint PROD, read-only)")
    ls = _dict(f.get("live_stats"))
    story += kv_table(ls)

    H1("12. What the Technician Should Check")
    story += table([[c.get("step"), c.get("action"), c.get("tool"), c.get("time_minutes"),
                     c.get("what_it_means"), c.get("basis")] for c in _items(f.get("checks"))],
                   ["#", "Action", "Tool", "Min", "What it means", "Basis"],
                   [7 * mm, 52 * mm, 24 * mm, 10 * mm, 58 * mm, PAGE_W - 151 * mm])
    H2("Likely causes")
    story += table([[c.get("cause"), c.get("how_it_shows"), c.get("how_to_verify"), c.get("how_to_fix"),
                     c.get("basis")] for c in _items(f.get("causes"))],
                   ["Cause", "How it shows", "How to verify", "How to fix", "Basis"],
                   [32 * mm, 38 * mm, 38 * mm, 38 * mm, PAGE_W - 146 * mm])
    H2("Risk if ignored")
    story.append(P(f.get("risk_if_ignored")))

    H1("13. Feedback Loop and Retraining")
    story.append(P(f.get("feedback_loop")))

    H1("14. Team Documents vs Code")
    sd = _items(f.get("source_documents"))
    if sd:
        story += table([[x.get("file"), x.get("what_it_covers"), x.get("used_for")] for x in sd],
                       ["Document", "What it covers", "Used for"], [50 * mm, 70 * mm, PAGE_W - 120 * mm])
    cf = _items(f.get("doc_vs_code_conflicts"))
    if cf:
        story.append(P("Where a document and the code disagree, the code value is used in this knowledge base."))
        story += table([[x.get("topic"), x.get("document_says"), x.get("code_says"), x.get("evidence")] for x in cf],
                       ["Topic", "Document says", "Code does", "Evidence"],
                       [24 * mm, 44 * mm, 52 * mm, PAGE_W - 120 * mm])
    elif not sd:
        story.append(P("No team document was available for this use case."))

    H1("15. Known Gaps, Bugs and Open Questions")
    H2("Gaps and bugs found in code and data")
    story += bullets(f.get("bugs_or_gaps"))
    H2("Open questions for the process / ModelOps owners")
    story += bullets(f.get("open_questions"))

    story.append(PageBreak())
    H1("Appendix A. Glue Job Configuration")
    for label, j in (("Inference", inf), ("Training", tr if isinstance(tr, dict) else None)):
        if j:
            H2(label)
            story += kv_table(j)
    H1("Appendix B. Evidence Index")
    story += table([[e.get("id"), e.get("ref"), e.get("what")] for e in _items(f.get("evidence_index"))],
                   ["ID", "Reference", "What it shows"], [12 * mm, 70 * mm, PAGE_W - 82 * mm])

    OUT.mkdir(parents=True, exist_ok=True)
    out = OUT / f"{code}_knowledge_base.pdf"
    doc = SimpleDocTemplate(str(out), pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
                            topMargin=16 * mm, bottomMargin=16 * mm,
                            title=f"{title} — AugMaint knowledge base", author="AugMaint KB generator")
    doc.build(story, onFirstPage=_footer(code), onLaterPages=_footer(code))
    return out


def main():
    codes = sys.argv[1:] or sorted({p.name for base in (SRC, SRC_MO) if base.exists()
                                    for p in base.iterdir() if (p / "facts.json").exists()})
    for c in codes:
        out = build(c)
        print(f"{c}: {out.relative_to(ROOT)} ({out.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
