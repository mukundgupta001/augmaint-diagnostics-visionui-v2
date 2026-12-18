"""
Build ONE central Excel to collect knowledge-base input for every use case, from many people.

  Sheet "Central"    one row per use case, one yellow column per question (the questions are the same for every use case).
  Sheet "Draft KB"   the draft causes / steps / decisions of every use case, one row each: confirm or correct.
  Sheet "Past cases" real cases, one row per case, use case chosen from a list.
  Sheet "Questions"  the question list with the reason for each question and an example answer.
Every sheet has a "Respondent role" column, so several people can fill the same file (or each fills a copy and the
KB owner stacks the rows: all sheets have the same columns).

  uv run --no-project --with openpyxl --with pyyaml python tools/make_kb_central.py
Output: docs/kb_questionnaires/KB_Central_Questionnaire.xlsx
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import make_kb_questionnaires as q  # noqa: E402  (shared helpers and styles)
from openpyxl import Workbook  # noqa: E402
from openpyxl.styles import Alignment, Font, PatternFill  # noqa: E402
from openpyxl.utils import get_column_letter as L  # noqa: E402
from openpyxl.worksheet.datavalidation import DataValidation  # noqa: E402

ROOT, OUT = q.ROOT, q.OUT
F_Q = PatternFill("solid", fgColor="B45309")

# (section, id, short title, question, why we ask, example answer)
QUESTIONS = [
    ("A. The alarm", "Q01", "Why it matters", "Why does this alarm matter? What happens if nobody reacts (quality, production, safety, cost)?", "Shows the user why to act.", "Spindle bearing can seize in 2 to 3 weeks: 8 h stop and about 2 lakh repair."),
    ("A. The alarm", "Q02", "Known false alarms", "In which situations is the alarm NOT a real problem? Which machines behave differently?", "Stops wrong advice. Very valuable.", "After tool change; old line 3 machines run hotter by about 5 C."),
    ("B. Signals", "Q03", "Key signals", "Which signals (parameters) matter most, and what is the normal range of each?", "Decides which graphs the AI offers first.", "Spindle load 20 to 60 %, temperature below 55 C."),
    ("C. Causes and checks", "Q04", "Top causes", "List the usual causes behind this alarm, most common first.", "Basis of the cause list. See also sheet 'Draft KB'.", "1 Worn bearing, 2 Low lubricant, 3 Loose clamp."),
    ("C. Causes and checks", "Q05", "First checks", "What are the first 3 things a technician should check, in order, and which value means OK or problem?", "The AI shows these first and can say how to decide.", "1 Listen at idle, 2 Lube level, 3 Load trend; temp above 60 C = problem."),
    ("C. Causes and checks", "Q06", "Downtime", "How long does a typical fix take (hours) for the common causes?", "Used in the downtime estimate on the card.", "Bearing 8 h, lubricant 1 h."),
    ("D. Decide", "Q07", "Stop or escalate", "When must the machine be stopped, and when should it be escalated (and to whom)?", "Safety and cost decision.", "Stop if noise plus load above 80 %; supplier if bearing replaced twice in 6 months."),
    ("E. Prevention", "Q08", "Preventive tasks", "Which regular tasks prevent this problem, and how often?", "Fills the preventive maintenance list.", "Grease every 500 h; check clamp every month."),
    ("E. Prevention", "Q09", "Spare parts", "Which spare parts are needed (item code, lead time)?", "Links the card to the Life Cycle Master.", "Bearing 7014, code xxxx, 14 days."),
    ("F. Safety", "Q10", "Safety and documents", "Which safety steps (PPE, lock-out) and which manuals or MSIL specs apply?", "Safety first; the AI can point to the source.", "Lock-out before opening spindle cover; OEM manual p. 112."),
]
CASES_PER_USECASE = 30
ROLES_LIST = "Operator,Maintenance technician,Maintenance engineer,Process engineer,Supplier / OEM,Shop head,Other"


def collect():
    import yaml
    man = yaml.safe_load((ROOT / "kb" / "kb_manifest.yaml").read_text(encoding="utf-8"))
    mm = q.load_yaml(ROOT / "kb" / "masters_map.yaml")
    rows = []
    for code, uc in (man.get("usecases") or {}).items():
        d = ROOT / "kb" / "usecases" / code
        if not d.is_dir():
            continue
        facts = q.load_yaml(ROOT / "kb" / "platform" / "usecases" / f"{code}.yaml")
        md_p = q.first_existing(d, "model_doc.yaml", "model_doc.generated.yaml")
        rc_p = q.first_existing(d, "root_causes.yaml", "root_causes.generated.yaml")
        cs_p = q.first_existing(d, "checking_steps.yaml", "checking_steps.generated.yaml")
        md, rc, cs = (q.load_yaml(p) if p else {} for p in (md_p, rc_p, cs_p))
        name = uc.get("display_name") or md.get("display_name") or code
        mtypes = uc.get("machine_types") or []
        alarms = uc.get("alarm_names") or facts.get("alarm_text_in_db") or []
        by_shop = {}
        for m in facts.get("machines") or []:
            if isinstance(m, dict):
                by_shop.setdefault(m.get("shop") or "?", []).append(m.get("name") or m.get("equipment_id"))
        machines = " | ".join(f"{s}: {len(ns)} machines" for s, ns in by_shop.items()) or q.txt(facts.get("plant_shop"))
        causes = [c for c in rc.get("causes") or [] if isinstance(c, dict)]
        steps = [s for s in cs.get("when_alarm_fires") or [] if isinstance(s, dict)]
        dec = [x for x in (cs.get("decision_after_inspection") or []) if isinstance(x, dict)] if isinstance(cs.get("decision_after_inspection"), list) else []
        esc = cs.get("escalate_if") or []
        esc = esc if isinstance(esc, list) else [esc]
        rows.append(dict(code=code, name=name, alarm_list=[str(a) for a in (uc.get("alarm_names") or [])], alarms=q.txt(alarms), mtypes=q.txt(mtypes), machines=machines,
                         role=q.ROLE.get((mtypes or [""])[0], "Maintenance engineer of the shop"),
                         monitors=q.txt(md.get("what_this_monitors")), rule=q.txt(md.get("alarm_trigger")),
                         causes=causes, steps=steps, dec=dec, esc=[q.txt(e) for e in esc if e],
                         open_q=q.review_questions(md_p)))
    return rows


def hdr(ws, row, headers, input_from):
    for j, h in enumerate(headers, 1):
        c = ws.cell(row=row, column=j, value=h)
        c.font = Font(bold=True, color="FFFFFF", size=10.5)
        c.fill = F_Q if j >= input_from else q.F_HEAD
        c.alignment = q.CENTER
        c.border = q.BORDER
    ws.row_dimensions[row].height = 54


def cell(ws, r, j, v, fill=None, bold=False, h=None):
    c = ws.cell(row=r, column=j, value=v if v != "" else None)
    c.alignment = q.WRAP
    c.border = q.BORDER
    c.font = Font(size=10, bold=bold)
    if fill:
        c.fill = fill
    return c


def main():
    uc = collect()
    n = len(uc)
    wb = Workbook()

    # ── Read me ──
    ws = wb.active
    ws.title = "Read me"
    q.setw(ws, [34, 100])
    ws.sheet_view.showGridLines = False
    ws["A1"] = "AugMaint AI Diagnostics: knowledge base questionnaire (all use cases)"
    ws["A1"].font = Font(size=18, bold=True, color=q.NAVY)
    r = 3
    for sec, lines in [
        ("Why we ask", ["When an alarm fires, the AI writes a root-cause card for the maintenance engineer: likely cause, what to check, in which order. It can only be as good as the knowledge behind it.",
                        "We hold a first draft for each use case, built from model code, alarm data and technician comments. Nobody with hands-on experience has reviewed it. Your experience makes it right."]),
        ("The sheets", ["Central: one row per use case, one column per question. The same questions apply to every use case. Fill the yellow cells for the use cases you know.",
                        "Draft KB: the draft causes, checks and decisions of each use case, one per row. Say if the draft is right and write the correction.",
                        "Past cases: feedback technicians already wrote on closed alarms (pre-filled). Tell us the real cause and what was done; add cases you remember.",
                        "Questions: the list of questions with the reason for each and an example answer.",
                        "Use cases: the list of use cases, with a status for the KB owner."]),
        ("How to fill (several people can use the same file)", ["Answer only for the use cases you know. Leave the others empty.",
                                                                 "Write your ROLE in the column 'Respondent role' (for example 'Maintenance engineer, Gurgaon machining'). No names, no phone numbers.",
                                                                 "Two people answer the same use case: on 'Central', copy the whole row, paste it into the empty rows at the bottom, and answer there. Each row keeps its own role. The use-case code in column A stays the same.",
                                                                 "Each person can also fill a separate copy of this file. The KB owner then stacks the rows; all copies have the same columns.",
                                                                 "Write short, plain sentences. If you do not know, write 'don't know' rather than guess. Real numbers and examples beat general rules.",
                                                                 "Grey cells = what the system holds now. Do not change them. Yellow cells = your answers."]),
        ("What happens with the answers", ["The KB owner reviews every answer. Nothing goes into the knowledge base, a threshold or a master without that review."]),
    ]:
        c = ws.cell(row=r, column=1, value=sec)
        c.font = Font(bold=True, color=q.NAVY, size=12)
        c.fill = q.F_SEC
        ws.cell(row=r, column=2).fill = q.F_SEC
        r += 1
        for t in lines:
            a = ws.cell(row=r, column=2, value=t)
            a.alignment = q.WRAP
            ws.row_dimensions[r].height = 32 if len(t) > 110 else 18
            r += 1
        r += 1
    ws.cell(row=r, column=1, value="Progress").font = Font(bold=True, color=q.NAVY, size=12)
    prog = r + 1
    ws.cell(row=prog, column=1, value="Use cases listed")
    ws.cell(row=prog + 1, column=1, value="Answers entered on 'Central'")
    ws.cell(row=prog + 2, column=1, value="Draft items reviewed on 'Draft KB'")
    ws.cell(row=prog + 3, column=1, value="Past cases with a real cause written")

    # ── Questions ──
    sq = wb.create_sheet("Questions")
    q.setw(sq, [8, 22, 26, 70, 52, 52])
    q.title(sq, "Questions asked for every use case", "These questions are the yellow columns on 'Central'. The reason shows what the answer is used for.", 6)
    hdr(sq, 4, ["No.", "Section", "Topic", "Question", "Why we ask", "Example answer"], 99)
    for i, (sec, qid, short, text, why, ex) in enumerate(QUESTIONS):
        for j, v in enumerate([qid, sec, short, text, why, ex], 1):
            cell(sq, 5 + i, j, v, q.F_DRAFT)
    sq.freeze_panes = "A5"

    # ── Use cases ──
    su = wb.create_sheet("Use cases")
    q.setw(su, [10, 34, 34, 28, 40, 34, 9, 9, 9, 18, 28])
    q.title(su, "Use cases", "List of use cases with what the system holds today. Suggested role is only a hint on whom to ask.", 11)
    hdr(su, 4, ["Code", "Use case", "Alarm name(s)", "Machine types", "Machines covered now", "Suggested person (role)", "Draft causes", "Draft steps", "Open questions", "Status (KB owner)", "Notes"], 10)
    for i, u in enumerate(uc):
        vals = [u["code"], u["name"], u["alarms"], u["mtypes"], u["machines"], u["role"], len(u["causes"]), len(u["steps"]), len(u["open_q"]), "Not sent", ""]
        for j, v in enumerate(vals, 1):
            cell(su, 5 + i, j, v, q.F_INPUT if j >= 10 else q.F_DRAFT)
    dv = DataValidation(type="list", formula1='"Not sent,Sent,In progress,Returned,Reviewed by KB owner,Merged into KB"', allow_blank=True)
    su.add_data_validation(dv)
    dv.add(f"J5:J{4 + n}")
    su.freeze_panes = "C5"
    code_rng = f"'Use cases'!$A$5:$A${4 + n}"

    # ── Central ──
    sc = wb.create_sheet("Central", 1)
    sc.sheet_view.showGridLines = False
    nq = len(QUESTIONS)
    fixed = ["Use case code", "Use case", "Alarm name(s)", "What the system holds now (draft summary)", "Respondent role"]
    widths = [10, 28, 28, 52, 28] + [46] * nq + [46]
    q.setw(sc, widths)
    sc["A1"] = "Central sheet: one row per use case, one column per question"
    sc["A1"].font = Font(size=16, bold=True, color=q.NAVY)
    sc["A2"] = ("Fill the yellow cells for the use cases you know. Write your role in 'Respondent role'. Two people for one use case: copy the row into the empty rows at the bottom. "
                "Questions are in the header row.")
    sc["A2"].font = Font(size=10.5, color=q.GREY_T)
    sc["A2"].alignment = q.WRAP
    sc.merge_cells(start_row=2, start_column=1, end_row=2, end_column=8)
    sc.row_dimensions[2].height = 34
    # section band (row 4), then header (row 5)
    col = len(fixed) + 1
    prev, start = None, col
    for k, (sec, *_rest) in enumerate(QUESTIONS):
        cc = sc.cell(row=4, column=col + k, value=sec if sec != prev else None)
        cc.fill = q.F_SEC
        cc.font = Font(bold=True, color=q.NAVY)
        prev = sec
    for j in range(1, len(fixed) + 1):
        sc.cell(row=4, column=j).fill = q.F_SEC
    c = sc.cell(row=4, column=len(fixed) + nq + 1, value="Other")
    c.fill = q.F_SEC
    c.font = Font(bold=True, color=q.NAVY)
    heads = fixed + [f"{qid}  {text}" for _s, qid, _sh, text, _w, _e in QUESTIONS] + ["Anything else we should know about this use case"]
    hdr(sc, 5, heads, 5)
    sc.row_dimensions[5].height = 92
    for i, u in enumerate(uc):
        r = 6 + i
        summ = (u["monitors"] or "(no draft text)")
        if u["rule"]:
            summ += "\nRule: " + u["rule"]
        cell(sc, r, 1, u["code"], q.F_DRAFT, True)
        cell(sc, r, 2, u["name"], q.F_DRAFT, True)
        cell(sc, r, 3, u["alarms"], q.F_DRAFT)
        cell(sc, r, 4, summ[:900], q.F_DRAFT)
        for j in range(5, len(heads) + 1):
            cell(sc, r, j, None, q.F_INPUT)
        sc.row_dimensions[r].height = 120
    extra = 40
    for i in range(extra):
        r = 6 + n + i
        for j in range(1, len(heads) + 1):
            cell(sc, r, j, None, q.F_INPUT if j >= 5 else None)
        sc.row_dimensions[r].height = 60
    last_c = 5 + n + extra
    d1 = DataValidation(type="list", formula1=f"={code_rng}", allow_blank=True, showErrorMessage=False)
    sc.add_data_validation(d1)
    d1.add(f"A{6 + n}:A{last_c}")
    sc.freeze_panes = "E6"
    sc.auto_filter.ref = f"A5:{L(len(heads))}{last_c}"

    # ── Draft KB ──
    sd = wb.create_sheet("Draft KB", 2)
    sd.sheet_view.showGridLines = False
    q.setw(sd, [10, 28, 12, 8, 60, 52, 52, 20, 52, 26])
    sd["A1"] = "Draft knowledge base of every use case: confirm or correct, one row each"
    sd["A1"].font = Font(size=16, bold=True, color=q.NAVY)
    sd["A2"] = "Grey = draft from the system. Choose 'Is the draft right?' and write the corrected text. Add missing items in the empty rows at the bottom (choose the use case code)."
    sd["A2"].font = Font(size=10.5, color=q.GREY_T)
    hdr(sd, 4, ["Use case code", "Use case", "Type", "ID", "Draft: cause / action / finding", "Draft: how to verify or what it means", "Draft: how to fix or what to do", "Is the draft right?", "Your corrected or new wording", "Respondent role"], 8)
    r = 5
    for u in uc:
        for c_ in u["causes"]:
            vals = [u["code"], u["name"], "Root cause", c_.get("id"), q.txt(c_.get("cause")), q.txt(c_.get("how_to_verify")) or q.txt(c_.get("how_it_shows")), q.txt(c_.get("how_to_fix"))]
            _row(sd, r, vals)
            r += 1
        for s in u["steps"]:
            vals = [u["code"], u["name"], "Check step", s.get("step"), q.txt(s.get("action")), q.txt(s.get("what_it_means")), q.txt(s.get("tool"))]
            _row(sd, r, vals)
            r += 1
        for d in u["dec"]:
            vals = [u["code"], u["name"], "Decision", None, q.txt(d.get("finding")), None, q.txt(d.get("action") or d.get("decision") or d.get("then"))]
            _row(sd, r, vals)
            r += 1
        for e in u["esc"]:
            vals = [u["code"], u["name"], "Escalate when", None, e, None, None]
            _row(sd, r, vals)
            r += 1
    first_blank = r
    for i in range(120):
        for j in range(1, 11):
            cell(sd, r, j, None, q.F_INPUT if j >= 8 or j in (1, 3, 5, 6, 7) else None)
        r += 1
    last_d = r - 1
    dvr = DataValidation(type="list", formula1=f'"{q.LISTS["review"]}"', allow_blank=True, showErrorMessage=False)
    dvt = DataValidation(type="list", formula1='"Root cause,Check step,Decision,Escalate when,Preventive task,Spare part,Safety"', allow_blank=True, showErrorMessage=False)
    dvc = DataValidation(type="list", formula1=f"={code_rng}", allow_blank=True, showErrorMessage=False)
    for d in (dvr, dvt, dvc):
        sd.add_data_validation(d)
    dvr.add(f"H5:H{last_d}")
    dvt.add(f"C{first_blank}:C{last_d}")
    dvc.add(f"A{first_blank}:A{last_d}")
    sd.freeze_panes = "E5"
    sd.auto_filter.ref = f"A4:J{last_d}"

    # ── Past cases ──
    import json
    cache = ROOT / "runs_cache" / "kb" / "past_cases.json"
    by_alarm = {}
    for u in uc:
        for a in u["alarm_list"]:
            by_alarm[a] = u
    cases, per = [], {}
    for rw in (json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else []):
        u = by_alarm.get(rw.get("alarmname"))
        if not u or per.get(u["code"], 0) >= CASES_PER_USECASE:
            continue
        per[u["code"]] = per.get(u["code"], 0) + 1
        cases.append((u, rw))
    cases.sort(key=lambda x: x[0]["code"])
    sp = wb.create_sheet("Past cases", 3)
    sp.sheet_view.showGridLines = False
    q.setw(sp, [10, 26, 14, 24, 17, 10, 52, 17, 40, 40, 11, 28])
    sp["A1"] = "Past cases: feedback already written on closed alarms"
    sp["A1"].font = Font(size=16, bold=True, color=q.NAVY)
    sp["A2"] = (f"Grey = what technicians wrote on the dashboard when closing the alarm (up to {CASES_PER_USECASE} latest per use case). Tell us what it really was and what was done. "
                "Add cases you remember in the empty rows at the bottom: pick the use case code. False alarms count too.")
    sp["A2"].font = Font(size=10.5, color=q.GREY_T)
    sp["A2"].alignment = q.WRAP
    sp.merge_cells("A2:H2")
    sp.row_dimensions[2].height = 34
    hdr(sp, 4, ["Use case code", "Use case", "Shop", "Machine", "Alarm date", "False alarm? (flag on dashboard)", "Comment on the dashboard", "Is the comment right?",
                "What it really was (cause)", "What was done, parts used", "Downtime (h)", "Respondent role"], 8)
    r = 5
    for u, rw in cases:
        ts = (rw.get("anomalystarttimestamp") or "")[:10]
        fa = "Yes" if str(rw.get("falsealarm")).lower() in ("t", "true", "1") else "No"
        vals = [u["code"], u["name"], rw.get("shop_name"), rw.get("equipment_name") or rw.get("equipment_id"), ts, fa, rw.get("comment")]
        for j, v in enumerate(vals, 1):
            cell(sp, r, j, v, q.F_DRAFT)
        for j in range(8, 13):
            cell(sp, r, j, None, q.F_INPUT)
        r += 1
    first_new = r
    for i in range(100):
        for j in range(1, 13):
            cell(sp, r, j, None, q.F_INPUT)
        r += 1
    last_p = r - 1
    dpc = DataValidation(type="list", formula1=f"={code_rng}", allow_blank=True, showErrorMessage=False)
    dpr = DataValidation(type="list", formula1=f'"{q.LISTS["review"]}"', allow_blank=True, showErrorMessage=False)
    dpy = DataValidation(type="list", formula1=f'"{q.LISTS["yn"]}"', allow_blank=True, showErrorMessage=False)
    for d in (dpc, dpr, dpy):
        sp.add_data_validation(d)
    dpc.add(f"A{first_new}:A{last_p}")
    dpr.add(f"H5:H{last_p}")
    dpy.add(f"F{first_new}:F{last_p}")
    sp.freeze_panes = "E5"
    sp.auto_filter.ref = f"A4:L{last_p}"
    # progress formulas
    ws.cell(row=prog, column=2, value=n)
    ws.cell(row=prog + 1, column=2, value=f"=COUNTA(Central!F6:{L(5 + nq + 1)}{last_c})")
    ws.cell(row=prog + 2, column=2, value=f"=COUNTA('Draft KB'!H5:H{last_d})")
    ws.cell(row=prog + 3, column=2, value=f"=COUNTA('Past cases'!I5:I{last_p})")
    for k in range(4):
        ws.cell(row=prog + k, column=2).alignment = Alignment(horizontal="left")

    for sh in wb.worksheets:
        sh.page_setup.orientation = "landscape"
        sh.page_setup.fitToWidth = 1
        sh.page_setup.fitToHeight = 0
        sh.sheet_properties.pageSetUpPr.fitToPage = True
    out = OUT / "KB_Central_Questionnaire.xlsx"
    wb.save(out)
    print("saved", out, "use cases", n, "questions", nq, "draft rows", first_blank - 5)


def _row(ws, r, vals):
    for j, v in enumerate(vals, 1):
        cell(ws, r, j, v, q.F_DRAFT)
    for j in (8, 9, 10):
        cell(ws, r, j, None, q.F_INPUT)


if __name__ == "__main__":
    main()




