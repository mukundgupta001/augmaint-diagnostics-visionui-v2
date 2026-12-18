"""
Build one Excel questionnaire per use case (to send to the person who knows the machine) plus an index / tracker.

Each workbook is pre-filled with what the system already holds (draft KB from code, data and database comments) in grey
columns, so the expert only confirms, corrects or adds in the yellow columns. Nothing the expert writes goes into the
knowledge base before the KB owner has reviewed it.

  uv run --no-project --with openpyxl --with pyyaml python tools/make_kb_questionnaires.py
Output: docs/kb_questionnaires/KB_<CODE>_<Name>.xlsx  and  _Index_and_tracker.xlsx
"""
import os
import re
import sys
from pathlib import Path

import yaml
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(os.getenv("KBQ_OUT", ROOT / "docs" / "kb_questionnaires"))
OUT.mkdir(parents=True, exist_ok=True)

NAVY, BLUE, GREY_T = "1C1F8A", "1D4ED8", "475569"
F_HEAD = PatternFill("solid", fgColor=NAVY)
F_DRAFT = PatternFill("solid", fgColor="EEF1F6")
F_INPUT = PatternFill("solid", fgColor="FFF7D6")
F_SEC = PatternFill("solid", fgColor="DBE4FF")
F_NOTE = PatternFill("solid", fgColor="F8FAFC")
THIN = Side(style="thin", color="C7CDD9")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
WRAP = Alignment(wrap_text=True, vertical="top")
CENTER = Alignment(wrap_text=True, vertical="center", horizontal="center")

LISTS = {
    "review": "Correct as written,Needs change,Delete it,Not sure",
    "freq": "Common,Sometimes,Rare,Never seen",
    "sev": "Critical,High,Medium,Low",
    "yn": "Yes,No,Not sure",
    "who": "Operator,Maintenance technician,Maintenance engineer,Process engineer,Supplier / OEM,Other",
    "infl": "High,Medium,Low,None,Not sure",
    "fixed": "Yes,No,Partly,Not known",
}

ROLE = {"CNC_Fanuc": "Machining shop (CNC) maintenance engineer", "CNC_Mitsubishi": "Machining shop (CNC) maintenance engineer",
        "HPDC_PLC": "Casting shop (HPDC) maintenance engineer", "Furnace": "Furnace / casting maintenance engineer",
        "Paint_Oven": "Paint shop maintenance engineer", "Filling_Machine": "Assembly / filling process engineer",
        "Weld_Jig_PLC": "Body shop (weld) maintenance engineer", "Conveyor_PLC": "Conveyor / line maintenance engineer",
        "Gantry_PLC": "Gantry / material-handling maintenance engineer", "Gantry_CNC": "Gantry / material-handling maintenance engineer",
        "Forging_Press": "Forging maintenance engineer", "Robot_Fanuc": "Robot maintenance engineer"}


def txt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        return "; ".join(txt(x) for x in v if x not in (None, ""))
    if isinstance(v, dict):
        return "; ".join(f"{k}: {txt(x)}" for k, x in v.items())
    return re.sub(r"[ \t]+", " ", str(v)).strip()


def load_yaml(p: Path) -> dict:
    try:
        return yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def first_existing(d: Path, *names) -> Path | None:
    for n in names:
        if (d / n).exists():
            return d / n
    return None


def review_questions(p: Path | None) -> list[str]:
    """The 'still needs an engineer to confirm' bullets from the header comment of a generated KB file."""
    if not p:
        return []
    out, cur, on = [], None, False
    for ln in p.read_text(encoding="utf-8").splitlines():
        if not ln.startswith("#"):
            break
        s = ln[1:].rstrip()
        if re.search(r"REVIEW REQUIRED|Still needs|needs a process engineer", s, re.I):
            on = True
        m = re.match(r"\s{2,}-\s+(.*)", s)
        if on and m:
            if cur:
                out.append(cur)
            cur = m.group(1).strip()
        elif on and cur and re.match(r"\s{4,}\S", s):
            cur += " " + s.strip()
        elif on and cur and not s.strip():
            out.append(cur); cur = None
        elif on and cur and re.match(r"\S", s.strip()) and not re.match(r"\s{2,}-", s):
            out.append(cur); cur = None
    if cur:
        out.append(cur)
    return [re.sub(r"\s+", " ", q) for q in out if len(q) > 15]


# ── sheet helpers ───────────────────────────────────────────────────────────────────────────────────────
def setw(ws, widths):
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w


def title(ws, text, sub, ncols):
    ws["A1"] = text; ws["A1"].font = Font(size=16, bold=True, color=NAVY)
    ws["A2"] = sub; ws["A2"].font = Font(size=10.5, color=GREY_T); ws["A2"].alignment = Alignment(wrap_text=True, vertical="top")
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=ncols)
    ws.row_dimensions[2].height = 48
    ws.sheet_view.showGridLines = False


def section(ws, row, text, ncols):
    c = ws.cell(row=row, column=1, value=text); c.font = Font(bold=True, color=NAVY, size=12); c.fill = F_SEC
    for j in range(2, ncols + 1):
        ws.cell(row=row, column=j).fill = F_SEC
    return row + 1


def note(ws, row, text, ncols, height=32):
    c = ws.cell(row=row, column=1, value=text); c.font = Font(italic=True, color=GREY_T, size=10); c.alignment = WRAP
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=ncols); ws.row_dimensions[row].height = height
    return row + 1


def table(ws, row, headers, rows, kinds, blank=0, dv=None):
    """headers: list; rows: list of lists; kinds: 'draft' | 'input' | 'plain' per column. Returns (first_data_row, last_data_row, next_row)."""
    for j, h in enumerate(headers, 1):
        c = ws.cell(row=row, column=j, value=h); c.font = Font(bold=True, color="FFFFFF", size=10.5); c.fill = F_HEAD if kinds[j - 1] != "input" else PatternFill("solid", fgColor="B45309")
        c.alignment = CENTER; c.border = BORDER
    ws.row_dimensions[row].height = 34
    first = row + 1
    data = [list(r) for r in rows] + [[""] * len(headers) for _ in range(blank)]
    for i, r in enumerate(data):
        rr = first + i
        for j, v in enumerate(r, 1):
            c = ws.cell(row=rr, column=j, value=v if v != "" else None)
            c.alignment = WRAP; c.border = BORDER; c.font = Font(size=10)
            if kinds[j - 1] == "draft":
                c.fill = F_DRAFT
            elif kinds[j - 1] == "input":
                c.fill = F_INPUT
    last = first + len(data) - 1
    for key, col in (dv or {}).items():
        d = DataValidation(type="list", formula1=f'"{LISTS[key]}"', allow_blank=True, showErrorMessage=False)
        ws.add_data_validation(d); d.add(f"{get_column_letter(col)}{first}:{get_column_letter(col)}{last}")
    return first, last, last + 2


def freeze(ws, cell):
    ws.freeze_panes = cell


# ── one workbook ─────────────────────────────────────────────────────────────────────────────────────────
def build(code: str, uc: dict, mm: dict, ucdir: Path, facts: dict):
    md_p = first_existing(ucdir, "model_doc.yaml", "model_doc.generated.yaml")
    rc_p = first_existing(ucdir, "root_causes.yaml", "root_causes.generated.yaml")
    cs_p = first_existing(ucdir, "checking_steps.yaml", "checking_steps.generated.yaml")
    md, rc, cs = (load_yaml(p) if p else {} for p in (md_p, rc_p, cs_p))
    name = uc.get("display_name") or md.get("display_name") or code
    alarms = uc.get("alarm_names") or facts.get("alarm_text_in_db") or []
    mtypes = uc.get("machine_types") or []
    subs = uc.get("subsystems") or []
    machines = facts.get("machines") or []
    by_shop = {}
    for m in machines if isinstance(machines, list) else []:
        if isinstance(m, dict):
            by_shop.setdefault(m.get("shop") or "?", []).append(m.get("name") or m.get("equipment_id"))
    machines_txt = " | ".join(f"{s}: {', '.join(map(str, ns[:14]))}{' ...' if len(ns) > 14 else ''}" for s, ns in by_shop.items()) or txt(facts.get("plant_shop"))
    thr = {k: v for k, v in md.items() if k.startswith("alarm_") and k not in ("alarm_trigger", "alarm_currently_possible")}
    fam = []
    for s in subs:
        sm = (mm.get("subsystems") or {}).get(s) or {}
        fam += list(sm.get("lifecycle_families") or [])
    qs = review_questions(md_p)

    wb = Workbook()
    # ── Read me ──
    ws = wb.active; ws.title = "Read me"
    setw(ws, [30, 70, 22])
    ws["A1"] = f"Knowledge base questionnaire: {name} ({code})"; ws["A1"].font = Font(size=18, bold=True, color=NAVY)
    ws["A2"] = "AugMaint AI Diagnostics | for the person who knows this machine and this alarm best"; ws["A2"].font = Font(color=GREY_T)
    ws.sheet_view.showGridLines = False
    r = 4
    r = section(ws, r, "Why we ask", 3)
    for t in ["When this alarm fires, the AI writes a root-cause card for the maintenance engineer: likely cause, what to check, in which order. It can only be as good as the knowledge behind it.",
              "We already have a first draft of that knowledge, built from the model code, the alarm data and technician comments in the database. It is NOT reviewed. Your knowledge of the machine makes it right.",
              "Please tell us what the draft gets wrong, what is missing, and what real cases you remember. Short, plain sentences are best."]:
        c = ws.cell(row=r, column=1, value=t); c.alignment = WRAP; ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=3); ws.row_dimensions[r].height = 34; r += 1
    r += 1
    r = section(ws, r, "How to fill (about 60 to 90 minutes)", 3)
    for t in ["Grey cells = what the system holds now (draft). Do not type there.", "Yellow cells = your answers. Pick from the drop-down where there is one.",
              "In each table, first use the column 'Is the draft right?' : Correct as written / Needs change / Delete it / Not sure. Then write the corrected text in the yellow columns.",
              "Add missing items in the empty rows at the bottom of each table. If you do not know an answer, write 'don't know' rather than guess.",
              "Real examples are worth more than rules: please fill sheet '9 Past cases' even with only 2 or 3 cases.",
              "Please do not write names of people or phone numbers. Use roles (for example 'shift maintenance technician').",
              "You can paste screenshots of typical alarm pictures into sheet '10 Pictures'."]:
        c = ws.cell(row=r, column=1, value="•  " + t); c.alignment = WRAP; ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=3); ws.row_dimensions[r].height = 30; r += 1
    r += 1
    r = section(ws, r, "What happens with your answers", 3)
    c = ws.cell(row=r, column=1, value="The KB owner reviews every answer. Nothing goes into the knowledge base, a threshold or a master without that review. Your answers are used to write the cause list, the checking steps and the examples the AI is allowed to quote.")
    c.alignment = WRAP; ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=3); ws.row_dimensions[r].height = 46; r += 2
    r = section(ws, r, "Who filled this", 3)
    who_row = r
    for lbl in ["Name (or role)", "Plant / shop / line", "Date filled", "Years of experience with this machine type", "Who can we ask if something is unclear (role or e-mail)"]:
        a = ws.cell(row=r, column=1, value=lbl); a.font = Font(bold=True); a.border = BORDER
        b = ws.cell(row=r, column=2); b.fill = F_INPUT; b.border = BORDER
        r += 1
    r += 1
    prog_row = section(ws, r, "Your progress (fills in by itself)", 3)
    ws.cell(row=prog_row, column=1, value="Sheet").font = Font(bold=True); ws.cell(row=prog_row, column=2, value="What we need").font = Font(bold=True); ws.cell(row=prog_row, column=3, value="Answers entered").font = Font(bold=True)
    prog_first = prog_row + 1

    # ── 1 Use case ──
    s1 = wb.create_sheet("1 Use case"); setw(s1, [34, 62, 62, 18]); title(s1, "1. The use case in plain words", "Check each line. Correct the grey text in the yellow column if it is wrong or incomplete.", 4)
    rows = [
        ["Name of the use case", name, "", "Correct as written"],
        ["Alarm name(s) the user sees on the dashboard", txt(alarms), "", ""],
        ["Machine types / controllers", txt(mtypes) + (f" ({txt(facts.get('machine_types'))})" if facts.get("machine_types") else ""), "", ""],
        ["Plants, shops, lines and machines covered now", machines_txt, "", ""],
        ["What does this alarm watch? (one or two plain sentences)", txt(md.get("what_this_monitors")), "", ""],
        ["How does the system decide to raise the alarm? (plain words)", txt(md.get("alarm_trigger")) or txt(md.get("how_it_works")), "", ""],
        ["Why does it matter? What happens if nobody reacts? (quality, production, safety, cost)", "", "", ""],
        ["Which role should react first, and how fast should they react?", "", "", ""],
        ["How often do you see this alarm per machine and month? (rough number)", "", "", ""],
        ["Situations where the alarm is NOT a real problem (known false alarms)", "", "", ""],
        ["Machines or lines that behave differently (exceptions)", "", "", ""],
        ["Words, short names or abbreviations people use for this problem", "", "", ""],
    ]
    # keep the answer column in the middle: [topic][draft][your answer][draft right?]
    first, last, nxt = table(s1, 4, ["Topic", "What the system holds now (draft)", "Your answer / correction", "Is the draft right?"], rows, ["plain", "draft", "input", "input"], 2, {"review": 4})
    freeze(s1, "A5")
    prog = [("1 Use case", "Your answers in the yellow column", f"=COUNTA('1 Use case'!C{first}:C{last})")]

    # ── 2 Alarm rule and chart ──
    s2 = wb.create_sheet("2 Alarm and chart"); setw(s2, [34, 70, 62, 18]); title(s2, "2. The alarm rule and the alarm picture", "The AI explains the picture to the engineer. Tell us what the rule really is and how a person should read the picture.", 4)
    r = 4
    thr_txt = "; ".join(f"{k.replace('alarm_', '').replace('_', ' ')} = {txt(v)}" for k, v in thr.items())
    rows = [
        ["Alarm rule in simple words", txt(md.get("alarm_trigger")), "", ""],
        ["Limits and thresholds now in use", thr_txt or txt(md.get("model_algorithm")), "", ""],
        ["Are the limits right for every machine type? Which machines need other limits?", "", "", ""],
        ["How long must the problem last before the alarm? Time window used", txt(md.get("how_it_works"))[:600], "", ""],
        ["How the key signals relate to each other (the one relationship that explains most alarms)", txt(md.get("key_relationship")), "", ""],
        ["Known limits of this alarm (what it can NOT see)", txt(md.get("known_limitations")), "", ""],
    ]
    r = section(s2, r, "A. The rule", 4)
    f1, l1, r = table(s2, r, ["Topic", "What the system holds now (draft)", "Your answer / correction", "Is the draft right?"], rows, ["plain", "draft", "input", "input"], 1, {"review": 4})
    r = section(s2, r, "B. How to read the alarm picture", 4)
    rows = [
        ["How the picture is explained to users now", txt(md.get("how_to_read_the_chart")), "", ""],
        ["What does a NORMAL picture look like for this alarm? (no problem)", "", "", ""],
        ["What does a REAL problem look like? Give up to 3 typical patterns", "", "", ""],
        ["What does a FALSE alarm look like in the picture?", "", "", ""],
        ["Which line, colour, axis or number do people often misread?", "", "", ""],
        ["Anything written on the picture that is wrong or misleading?", "", "", ""],
    ]
    f2, l2, r = table(s2, r, ["Topic", "What the system holds now (draft)", "Your answer / correction", "Is the draft right?"], rows, ["plain", "draft", "input", "input"], 1, {"review": 4})
    freeze(s2, "A4")
    prog.append(("2 Alarm and chart", "Your answers in the yellow column", f"=COUNTA('2 Alarm and chart'!C{f1}:C{l1})+COUNTA('2 Alarm and chart'!C{f2}:C{l2})"))

    # ── 3 Signals ──
    s3 = wb.create_sheet("3 Signals"); setw(s3, [34, 42, 36, 14, 34, 16, 40]); title(s3, "3. Signals (parameters) behind the alarm", "For each signal: what it really measures, normal values, where it comes from. Add signals that matter but are missing.", 7)
    rows = []
    for p in md.get("parameters_monitored") or []:
        if isinstance(p, dict):
            rows.append([txt(p.get("name")), txt(p.get("what_it_measures")), txt(p.get("normal_behaviour")), "", "", "", ""])
    f3, l3, _ = table(s3, 4, ["Signal (system name)", "What it measures (draft)", "Normal behaviour (draft)", "Unit", "Your correction: what it really measures, normal range, source (sensor / PLC / controller)", "How much does it matter for this alarm?", "Is the draft right? Comments"],
                      rows, ["draft", "draft", "draft", "input", "input", "input", "input"], 8, {"infl": 6, "review": 7})
    freeze(s3, "B5")
    prog.append(("3 Signals", "Your corrections or new signals", f"=COUNTA('3 Signals'!E{f3}:E{l3})"))

    # ── 4 Root causes ──
    s4 = wb.create_sheet("4 Root causes"); setw(s4, [6, 34, 40, 34, 34, 11, 16, 18, 34, 38, 34, 34, 11, 14, 14, 30, 30]); title(s4, "4. Root causes: what can be behind this alarm", "Left (grey): the draft list of causes. Right (yellow): your review. Add every cause you have seen, in order of how common it is.", 17)
    rows = []
    for c in rc.get("causes") or []:
        rows.append([c.get("id"), txt(c.get("cause")), txt(c.get("how_it_shows")), txt(c.get("how_to_verify")), txt(c.get("how_to_fix")), c.get("downtime_hours") if c.get("downtime_hours") is not None else "",
                     txt(c.get("basis"))[:30], "", "", "", "", "", "", "", "", "", ""])
    hdr = ["ID", "Cause (draft)", "How it shows in the data or picture (draft)", "How to verify (draft)", "How to fix (draft)", "Downtime h (draft)", "Based on (draft)",
           "Is the draft right?", "Your cause (corrected wording)", "How it shows in the data or picture", "How to verify on the machine", "How to fix", "Typical downtime (h)", "How often is it the cause?", "How bad if ignored?", "Parts needed (name / item code)", "A real example (date, machine)"]
    kinds = ["draft"] * 7 + ["input"] * 10
    f4, l4, _ = table(s4, 4, hdr, rows, kinds, 8, {"review": 8, "freq": 14, "sev": 15})
    freeze(s4, "C5")
    prog.append(("4 Root causes", "Reviews, corrections and new causes (column 'Is the draft right?')", f"=COUNTA('4 Root causes'!H{f4}:H{l4})+COUNTA('4 Root causes'!I{f4 + len(rows)}:I{l4})"))

    # ── 5 Checking steps ──
    s5 = wb.create_sheet("5 Checking steps"); setw(s5, [6, 46, 26, 9, 36, 18, 46, 26, 10, 22, 12, 30, 22]); title(s5, "5. What the technician should do, in order", "The AI hands these steps to the engineer. Keep each step one clear action. Say what result means 'OK' and what means 'problem'.", 13)
    rows = []
    steps = cs.get("when_alarm_fires") or []
    for s in steps:
        if isinstance(s, dict):
            rows.append([s.get("step"), txt(s.get("action")), txt(s.get("tool")), s.get("time_minutes") if s.get("time_minutes") is not None else "", txt(s.get("what_it_means")), "", "", "", "", "", "", "", ""])
    hdr = ["Step", "Action (draft)", "Where / tool (draft)", "Min (draft)", "What the result means (draft)", "Is the draft right?", "Your action (one clear sentence)", "Where / tool", "Time (min)", "Who does it", "Lock-out needed?", "OK / problem: which value or sign decides?", "If problem, go to cause ID or step"]
    f5, l5, nxt5 = table(s5, 4, hdr, rows, ["draft"] * 5 + ["input"] * 8, 8, {"review": 6, "who": 10, "yn": 11})
    freeze(s5, "C5")
    prog.append(("5 Checking steps", "Reviews, corrections and new steps (column 'Is the draft right?')", f"=COUNTA('5 Checking steps'!F{f5}:F{l5})+COUNTA('5 Checking steps'!G{f5 + len(rows)}:G{l5})"))

    # ── 6 Decisions ──
    s6 = wb.create_sheet("6 Decisions and escalation"); setw(s6, [46, 50, 14, 26, 40]); title(s6, "6. After the checks: what to decide, and when to escalate", "Finding -> action. Include when to stop the machine, when to call the supplier, when to call the analytics team (false alarm).", 5)
    dec = cs.get("decision_after_inspection") or []
    rows = []
    for d in dec if isinstance(dec, list) else []:
        if isinstance(d, dict):
            rows.append([txt(d.get("finding")), txt(d.get("action") or d.get("decision") or d.get("then")), d.get("downtime_hours") if d.get("downtime_hours") is not None else "", "", ""])
    f6, l6, r6 = table(s6, 4, ["If you find ... (draft)", "Then do ... (draft)", "Downtime h (draft)", "Who decides?", "Your correction / addition"], rows, ["draft", "draft", "draft", "input", "input"], 10, {"who": 4})
    r6 = section(s6, r6, "Escalate when (draft)", 5)
    esc = cs.get("escalate_if") or []
    rows = [[txt(e), "", "", "", ""] for e in (esc if isinstance(esc, list) else [esc]) if e]
    f6b, l6b, r6 = table(s6, r6, ["Escalate when ... (draft)", "Is the draft right?", "", "Escalate to (role)", "Your correction / addition"], rows, ["draft", "input", "plain", "input", "input"], 5, {"review": 2, "who": 4})
    freeze(s6, "A4")
    prog.append(("6 Decisions and escalation", "Your corrections or additions", f"=COUNTA('6 Decisions and escalation'!E{f6}:E{l6})+COUNTA('6 Decisions and escalation'!E{f6b}:E{l6b})"))

    # ── 7 Preventive and parts ──
    s7 = wb.create_sheet("7 Preventive and parts"); setw(s7, [44, 20, 24, 30, 12, 34]); title(s7, "7. Prevention and spare parts", "What should be done regularly so this alarm does not happen, and which parts are needed when it does. The AI links these to the Life Cycle Master.", 6)
    r = 4
    r = section(s7, r, "A. Preventive maintenance for this problem", 6)
    f7a, l7a, r = table(s7, r, ["Task (one clear action)", "How often (hours, days, months, cycles)", "Who", "Reference (manual page, MSIL spec no., checklist)", "Time (min)", "Tools or instruments needed"], [], ["input"] * 6, 8, {"who": 3})
    r = section(s7, r, "B. Spare parts", 6)
    f7b, l7b, r = table(s7, r, ["Part name", "Item / part code", "Typical quantity", "Which cause (ID from sheet 4) needs it", "Lead time (days)", "Stock location or supplier"], [], ["input"] * 6, 10)
    r = section(s7, r, "C. Components in the Life Cycle Master that we plan to link to this use case (please confirm or correct)", 6)
    fam_txt = ", ".join(dict.fromkeys(fam)) or "(none proposed: please name the components)"
    c = s7.cell(row=r, column=1, value="Proposed: " + fam_txt); c.alignment = WRAP; c.fill = F_DRAFT; s7.merge_cells(start_row=r, start_column=1, end_row=r, end_column=3); s7.row_dimensions[r].height = 46
    d = s7.cell(row=r, column=4, value=None); d.fill = F_INPUT; s7.merge_cells(start_row=r, start_column=4, end_row=r, end_column=6); r += 1
    s7.cell(row=r, column=4, value="(your correction in the yellow cell above)").font = Font(italic=True, color=GREY_T, size=9)
    freeze(s7, "A4")
    prog.append(("7 Preventive and parts", "Preventive tasks and spare parts entered", f"=COUNTA('7 Preventive and parts'!A{f7a}:A{l7a})+COUNTA('7 Preventive and parts'!A{f7b}:A{l7b})"))

    # ── 8 Severity and safety ──
    s8 = wb.create_sheet("8 Severity and safety"); setw(s8, [14, 56, 22, 28, 40]); title(s8, "8. How urgent is it, and how to do it safely", "The AI shows a severity and a reaction time. Tell us what each level means for this alarm. Safety first.", 5)
    r = 4
    r = section(s8, r, "A. Severity levels for this alarm", 5)
    rows = [["Critical", "", "", "", ""], ["High", "", "", "", ""], ["Medium", "", "", "", ""], ["Low", "", "", "", ""]]
    f8a, l8a, r = table(s8, r, ["Level", "When is it this level? (signs, values, repeat count, time open)", "Latest reaction time", "Who must be told", "What it costs if ignored (production, quality, safety)"], rows, ["draft", "input", "input", "input", "input"], 0)
    r = section(s8, r, "B. Safety for this work", 5)
    f8b, l8b, r = table(s8, r, ["No.", "Hazard (what can hurt a person or damage the machine)", "Protection needed (PPE, lock-out tag-out, permit)", "Applies to which step (number from sheet 5)", "Anything people often forget"], [], ["plain", "input", "input", "input", "input"], 8)
    r = section(s8, r, "C. Standards, specifications, manuals that apply", 5)
    f8c, l8c, r = table(s8, r, ["No.", "Document name and number (MSIL spec, OEM manual, standard)", "Section or page", "What it says that matters here", "Where can we get it?"], [], ["plain", "input", "input", "input", "input"], 6)
    freeze(s8, "A4")
    prog.append(("8 Severity and safety", "Severity levels, hazards and documents", f"=COUNTA('8 Severity and safety'!B{f8a}:B{l8a})+COUNTA('8 Severity and safety'!B{f8b}:B{l8b})+COUNTA('8 Severity and safety'!B{f8c}:B{l8c})"))

    # ── 9 Past cases ──
    s9 = wb.create_sheet("9 Past cases"); setw(s9, [12, 16, 18, 40, 30, 40, 26, 11, 12, 14, 28]); title(s9, "9. Real cases you remember (the most valuable sheet)", "Please give 3 to 10 real cases: what was seen, what was really wrong, what fixed it. Include cases that turned out to be FALSE alarms. The AI may quote them as examples.", 11)
    ex = ["EXAMPLE", "xx-xx", "2026-09-19", "Alarm for 6 days, picture showed the same corner low every day", "Cause ID 3 (or write a new cause)", "Replaced worn part, re-ran 3 cycles, imbalance back to normal", "Part name / code", 3, "Yes", "No", "Work order or dashboard comment no."]
    hdr = ["Case", "Machine", "Alarm date", "What was seen (picture, data, symptoms)", "What it really was (cause ID from sheet 4, or new)", "What was done", "Parts used", "Downtime (h)", "Fixed?", "False alarm?", "Reference (work order / dashboard comment)"]
    f9, l9, _ = table(s9, 4, hdr, [ex], ["draft"] + ["input"] * 10, 14, {"fixed": 9, "yn": 10})
    for j in range(1, 12):
        s9.cell(row=f9, column=j).font = Font(italic=True, color="7A8499", size=10)
    freeze(s9, "A5")
    prog.append(("9 Past cases", "Real cases entered (rows with a machine)", f"=COUNTA('9 Past cases'!B{f9 + 1}:B{l9})"))

    # ── 10 Pictures ──
    s10 = wb.create_sheet("10 Pictures"); s10.sheet_view.showGridLines = False; setw(s10, [60, 60]); title(s10, "10. Example alarm pictures (optional but very useful)", "Paste (Ctrl+V) 2 pictures of a REAL problem and 2 pictures of a FALSE alarm or normal case. Write under each picture what it shows and what the cause was.", 2)
    for i, lbl in enumerate(["Picture 1: real problem", "Picture 2: real problem", "Picture 3: false alarm or normal", "Picture 4: false alarm or normal"]):
        rr = 4 + i * 16
        c = s10.cell(row=rr, column=1, value=lbl); c.font = Font(bold=True, color=NAVY)
        box = s10.cell(row=rr + 1, column=1); box.fill = F_INPUT; s10.merge_cells(start_row=rr + 1, start_column=1, end_row=rr + 12, end_column=1)
        t = s10.cell(row=rr + 13, column=1, value="What it shows and the cause:"); t.font = Font(italic=True, color=GREY_T)
        a = s10.cell(row=rr + 14, column=1); a.fill = F_INPUT; s10.merge_cells(start_row=rr + 14, start_column=1, end_row=rr + 14, end_column=2)

    # ── 11 Open questions ──
    s11 = wb.create_sheet("11 Questions for you"); setw(s11, [6, 80, 70]); title(s11, "11. Questions the draft could not answer", f"These come from the review notes of the draft knowledge base for {name}. Short answers are fine.", 3)
    qs_all = qs + ["Is there anything about this alarm that a new maintenance engineer would get wrong on day one?",
                   "Are there data, signals or checks that would find this problem earlier, but are not used today?",
                   "Is anything in this questionnaire missing, or not asked in the right way?"]
    rows = [[i + 1, q, ""] for i, q in enumerate(qs_all)]
    f11, l11, _ = table(s11, 4, ["No.", "Question", "Your answer"], rows, ["draft", "draft", "input"], 4)
    freeze(s11, "A5")
    prog.append(("11 Questions for you", "Questions answered", f"=COUNTA('11 Questions for you'!C{f11}:C{l11})"))

    # progress table on the Read me sheet
    rr = prog_first
    for sh, what, fml in prog:
        ws.cell(row=rr, column=1, value=sh).border = BORDER
        c = ws.cell(row=rr, column=2, value=what); c.border = BORDER; c.alignment = WRAP
        d = ws.cell(row=rr, column=3, value=fml); d.border = BORDER; d.alignment = Alignment(horizontal="center")
        rr += 1
    ws.cell(row=rr, column=1, value="Total").font = Font(bold=True)
    t = ws.cell(row=rr, column=3, value=f"=SUM(C{prog_first}:C{rr - 1})"); t.font = Font(bold=True); t.alignment = Alignment(horizontal="center")

    # print setup
    for sh in wb.worksheets:
        sh.page_setup.orientation = "landscape"; sh.page_setup.fitToWidth = 1; sh.page_setup.fitToHeight = 0
        sh.sheet_properties.pageSetUpPr.fitToPage = True
    fname = f"KB_{code}_{re.sub(r'[^A-Za-z0-9]+', '_', name).strip('_')}.xlsx"
    wb.save(OUT / fname)
    return {"code": code, "name": name, "file": fname, "alarms": txt(alarms), "mtypes": txt(mtypes), "machines": machines_txt, "pipeline": uc.get("pipeline"),
            "kb_status": uc.get("kb_status"), "causes": len(rc.get("causes") or []), "steps": len(steps), "questions": len(qs),
            "role": ROLE.get((mtypes or [""])[0], "Maintenance engineer of the shop")}


def main():
    man = yaml.safe_load((ROOT / "kb" / "kb_manifest.yaml").read_text(encoding="utf-8"))
    ucs = man.get("usecases") or {}
    mm = load_yaml(ROOT / "kb" / "masters_map.yaml")
    out = []
    for code, uc in ucs.items():
        d = ROOT / "kb" / "usecases" / code
        if not d.is_dir():
            print("skip (no folder):", code); continue
        facts = load_yaml(ROOT / "kb" / "platform" / "usecases" / f"{code}.yaml")
        out.append(build(code, uc, mm, d, facts))
        print("built", out[-1]["file"], f"causes {out[-1]['causes']} steps {out[-1]['steps']} questions {out[-1]['questions']}")
    # ── index and tracker ──
    wb = Workbook(); ws = wb.active; ws.title = "Tracker"; ws.sheet_view.showGridLines = False
    ws["A1"] = "KB questionnaires: one file per use case"; ws["A1"].font = Font(size=16, bold=True, color=NAVY)
    ws["A2"] = "Send each file to the suggested role, collect it back, and track it here. The grey columns are facts from the system; the yellow ones are yours."; ws["A2"].font = Font(color=GREY_T)
    hdr = ["Use case", "Name", "File to send", "Alarm name(s)", "Machine types", "Machines now covered", "Draft causes", "Draft steps", "Open questions", "Suggested person (role)", "Name of expert", "Sent on", "Due", "Returned on", "Status", "Notes"]
    for j, h in enumerate(hdr, 1):
        c = ws.cell(row=4, column=j, value=h); c.font = Font(bold=True, color="FFFFFF"); c.fill = F_HEAD if j < 11 else PatternFill("solid", fgColor="B45309"); c.alignment = CENTER; c.border = BORDER
    for i, o in enumerate(out):
        vals = [o["code"], o["name"], o["file"], o["alarms"], o["mtypes"], o["machines"], o["causes"], o["steps"], o["questions"], o["role"], "", "", "", "", "Not sent", ""]
        for j, v in enumerate(vals, 1):
            c = ws.cell(row=5 + i, column=j, value=v if v != "" else None); c.alignment = WRAP; c.border = BORDER; c.font = Font(size=10)
            c.fill = F_DRAFT if j < 11 else F_INPUT
    dv = DataValidation(type="list", formula1='"Not sent,Sent,In progress,Returned,Reviewed by KB owner,Merged into KB"', allow_blank=True); ws.add_data_validation(dv); dv.add(f"O5:O{4 + len(out)}")
    setw(ws, [13, 30, 44, 30, 20, 50, 9, 9, 9, 34, 20, 12, 12, 12, 20, 30]); ws.freeze_panes = "C5"
    n = 5 + len(out) + 1
    ws.cell(row=n, column=1, value="Returned").font = Font(bold=True); ws.cell(row=n, column=3, value=f'=COUNTIF(O5:O{4 + len(out)},"Returned")+COUNTIF(O5:O{4 + len(out)},"Reviewed by KB owner")+COUNTIF(O5:O{4 + len(out)},"Merged into KB")')
    ws.cell(row=n + 1, column=1, value="Not sent").font = Font(bold=True); ws.cell(row=n + 1, column=3, value=f'=COUNTIF(O5:O{4 + len(out)},"Not sent")')
    # e-mail text
    em = wb.create_sheet("E-mail text"); em.sheet_view.showGridLines = False; em.column_dimensions["A"].width = 120
    body = ["Subject: Help us make the AI diagnosis for <use case> right (60 to 90 minutes)", "",
            "Hello <name>,", "",
            "The AugMaint AI screen explains each alarm and tells the engineer what to check. It is only as good as the knowledge behind it, and for <use case> we have a first draft that nobody with hands-on experience has reviewed.",
            "", "Attached is a short Excel questionnaire. It is pre-filled with the draft (grey cells), so you only confirm, correct or add (yellow cells). Real cases you remember are the most valuable part (sheet 9).",
            "", "Please return it by <date>. Do not write names or phone numbers; roles are fine. Nothing goes into the knowledge base before the KB owner has reviewed it.",
            "", "Thank you,", "<your name>"]
    for i, t in enumerate(body, 1):
        c = em.cell(row=i, column=1, value=t); c.alignment = WRAP
    wb.save(OUT / "_Index_and_tracker.xlsx")
    print(f"done: {len(out)} questionnaires + index in {OUT}")


if __name__ == "__main__":
    main()
