# AugMaint Diagnostics: User Flow and Hallucination Review

This document maps how a user moves through the system today, marks every point
where the system can show false or invented information, and proposes a revised
flow that keeps the AI grounded in real data.

Diagrams use Mermaid. They render in GitHub, GitLab, and most Markdown previews.

---

## 1. What the system does (one paragraph)

A planner picks a date and plant in the web UI (`static/`). The FastAPI backend
(`main.py`) calls `MachineDiagnosticsPipeline` (`machine_rca_pipeline.py`), which
reads alarm XLSX files from S3 bucket A, counts alarms per machine and alarm type
(Pareto), takes the top N pairs, finds an anomaly chart PNG for each in S3 bucket
B, loads plain-language KB context from `kb/` (`kb_manager.py`), lists other
alarms on the same machine that day (`cross_alarm.py`), and sends chart + KB +
alarm details to Claude on Bedrock. Claude returns an RCA JSON, which is saved to
`rca_output/` and later rolled up into HTML/PDF reports (`report_generator.py`).
A chat tab lets the user ask follow-up questions.

---

## 2. Current user flow with hallucination hotspots

Red nodes are hotspots. The `H` numbers link to the table in section 3.

```mermaid
flowchart TD
    classDef user fill:#1e3a8a,color:#fff,stroke:#1e3a8a
    classDef sys fill:#334155,color:#fff,stroke:#334155
    classDef ai fill:#6d28d9,color:#fff,stroke:#6d28d9
    classDef risk fill:#b91c1c,color:#fff,stroke:#7f1d1d,stroke-width:2px
    classDef out fill:#065f46,color:#fff,stroke:#065f46

    U1["Planner opens UI<br/>picks date / range + plant + top N"]:::user
    U1 --> A1["POST /api/run"]:::sys
    A1 --> P1["ParetoAnalyzer<br/>reads ALL alarm XLSX from S3 bucket A"]:::sys
    P1 --> R1["H1 Plant is never used as a filter"]:::risk
    P1 --> D1{"Rows for<br/>requested date?"}:::sys
    D1 -- no --> R2["H2 Silently uses NEAREST date<br/>range mode repeats a neighbour day"]:::risk
    D1 -- yes --> C1{"Any counts?"}:::sys
    R2 --> C1
    C1 -- no --> R3["H3 Invents a row:<br/>JCH_100A / ATC Gearbox / count 1"]:::risk
    C1 -- yes --> T1["Top N machine + alarm pairs"]:::sys
    R3 --> T1

    T1 --> LOOP["For each top-N pair"]:::sys
    LOOP --> I1["AnomalyImageFetcher<br/>exact key, then proximity scan"]:::sys
    I1 --> R4["H4 Alarm text is generic 'ANALYTICAL'<br/>exact key never matches"]:::risk
    I1 --> R5["H5 Wrong / fake image reaches the AI:<br/>no time tolerance, any old PNG,<br/>navy placeholder, or primary machine's image"]:::risk
    I1 --> K1["KBLoaderV2.load_context<br/>use-case from image prefix or alarm text"]:::sys
    K1 --> R6["H6 Loose use-case matching<br/>substring / initials / raw prefix"]:::risk
    K1 --> R7["H7 Only SHM has KB<br/>all 15 saved RCAs: kb_source = none"]:::risk
    K1 --> R8["H8 No check that chart type matches KB<br/>e.g. SHM text vs servo-zone chart"]:::risk
    LOOP --> X1["CrossAlarmCorrelator"]:::sys
    X1 --> R9["H9 Excludes by acronym; all rows are 'ANALYTICAL'<br/>prompt is told 'standalone issue'"]:::risk

    R5 --> L1["Bedrock Claude 3.5 Sonnet<br/>image + KB + cross-alarm + prompt"]:::ai
    R8 --> L1
    R9 --> L1
    L1 --> R10["H10 Prompt asks AI to invent<br/>confidence, severity, priority, downtime,<br/>PM frequencies, tools, minutes"]:::risk
    L1 --> R11["H11 Only json.loads, no validation<br/>templated fallback looks like AI output"]:::risk
    R11 --> S1["rca_*.json saved"]:::sys
    S1 --> R12["H12 No provenance stored<br/>image key, prompt, model, KB version"]:::risk

    S1 --> UI1["UI: Pareto, image, RCA tab"]:::user
    UI1 --> R14["H14 UI reads old field names<br/>RCA tab near-empty, confidence = NaN"]:::risk
    UI1 --> CH1["Chat tab"]:::user
    CH1 --> R13["H13 Chat sees no RCA body, no KB, no image<br/>suggests 'Spare parts?' 'Cost?'"]:::risk
    UI1 --> REP["Range report / per-machine PDF"]:::out
    REP --> R15["H15 Report averages AI self-reported confidence<br/>ranks by AI priority; no grounding flag"]:::risk
    REP --> TECH["Technician acts on the PDF at the line"]:::user
```

---

## 3. Hotspot table (evidence from the code)

| # | Where | What happens | Why it matters | Evidence |
|---|-------|--------------|----------------|----------|
| H1 | Pareto | `target_plant` is stored but never applied. `PLANT_COLS` is defined and unused. | Every report says "Plant: X" for data that was never filtered by plant. | `machine_rca_pipeline.py:197-204` |
| H2 | Pareto | No data for the date, so the nearest date is used. In range mode, each missing day repeats a neighbour's incident. | The per-day table and headline day can show the same incident on several days. The UI shows a banner only in single-day mode. | `machine_rca_pipeline.py:300-323`, `main.py` range branch |
| H3 | Pareto | If counts are empty, the code inserts `JCH_100A / ATC GEARBOX MONITORING ALARM / 1`. | A machine and alarm that do not exist get a full AI RCA. | `machine_rca_pipeline.py:338-344` |
| H4 | Image fetch | Saved RCAs all have `alarm_type = "ANALYTICAL"`, so the acronym is `ANALYTICAL` and the exact key `ANALYTICAL_<machine>_<ts>.png` never exists. | Every lookup falls to the weaker proximity scan. | `rca_output/*.json`, `build_anomaly_png_key` |
| H5 | Image fetch | `tolerance_minutes=60` is never used. If no timestamped match, any PNG of that machine is used. If none, a solid navy 800x600 image is sent. If fetch throws, the #1 machine's image is used for another machine. | The AI analyses a chart from another day or machine, or a blank image. `rca_SCH260_*.json` shows the result: "Display or data transmission malfunction", 60% confidence, spare parts "Display cable". | `machine_rca_pipeline.py:390, 439-446, 866` |
| H6 | KB routing | `get_alarm_acronym` uses two-way substring matching (`dn in key or key in dn`), then builds an acronym from word initials. An unknown image prefix is kept as the use-case id (e.g. `SYNTHETIC`). | Short or partial alarm text can map to the wrong use-case, and the AI then receives that use-case's KB. | `kb_manager.py:394, 495, 500, 504` |
| H7 | KB coverage | `has_kb: true` only for SHM. `cluster_map.yaml` maps 5 short names. Machines in the saved outputs (LCH_30A, LCH_60B, LCB_80, SCH260, SCA-040-1, LCR_60-1, JCH_110B, JCH_180A, LCH_150B, LCH_80A, LCH_90B, LCH_100B) are unmapped. All 15 saved RCAs have `kb_source: none`. | With no KB, the AI writes causes, steps, and PM schedules from general knowledge. | `kb/kb_manifest.yaml`, `kb/cluster_map.yaml`, `rca_output/` |
| H7b | KB data | `JCH_100A -> 1KCJCHMAC00010B` and `LCH_10B -> 1KCJCHMAC00170A` look mismatched (100A vs 10B, LCH vs JCH). | Wrong machine type or cluster context. Needs confirmation from the data owner. | `kb/cluster_map.yaml` |
| H8 | KB vs chart | No check that the chart matches the KB. The sample `rca_LCH_10B_*.png` is "ServoLoad vs AbsPos" with a ±25% threshold and tool removal / insertion zones. The SHM KB describes spindle load lines and a 35-40% threshold. | If SHM context is attached to this chart, the prompt contradicts the image and the model has to pick one. | `kb/usecases/SHM/model_doc.yaml`, sample PNG |
| H9 | Cross-alarm | Rows with the same acronym as the current alarm are excluded. Every row is `ANALYTICAL`, so every other alarm is excluded and the prompt says "This appears to be a standalone issue." Only the ModuleAlarms report is read, so CLM / threshold / controller alarms may not be in the data at all. | "No data" becomes "no other alarms" stated as fact. | `cross_alarm.py:60, 138, 145` |
| H10 | Prompt | The model must fill `confidence`, `severity`, `priority_score`, `estimated_downtime_hours`, PM frequencies, `tool`, `time_minutes`. The schema example `"e.g. 85%"` anchors the value. The prompt says "Be specific... say exactly what to check" with no allowance for "unknown". | Confidence in saved outputs is only 85, 92, 95, or 60. Downtime ranges from 2 to 24 h with no source. Old outputs list spare parts although the KB has no parts data by design. | `machine_rca_pipeline.py:520-562` |
| H11 | Output | Only `json.loads`. No schema, enum, or range check. No check that the stated cause exists in the KB or that numbers quoted from the chart are real. `MAX_TOKENS=3000` can cut the JSON. The templated fallback sets `severity: HIGH`, `priority_score: 6`, `downtime: 2`, and the first KB cause as "what went wrong". | A templated guess is stored and reported exactly like an AI diagnosis. | `machine_rca_pipeline.py:652, 717, 740-777` |
| H12 | Storage | Saved JSON omits image key, image time offset, use-case resolution path, model id, prompt version, KB hash, and fallback flags. | No way to audit a wrong RCA or measure accuracy. | `machine_rca_pipeline.py:901-915` |
| H13 | Chat | Context is built from `root_cause_summary` / `immediate_actions` (v2 names). For v3 RCAs the chat gets only date, plant, machine, alarm, count. No KB and no image. Suggested buttons are "Spare parts needed?" and "Repair time & cost?". | The chat answers from general knowledge, and the buttons ask for data the system does not have. | `main.py:398-436`, `static/script.js:403` |
| H14 | UI | `confidence` is a string like `"85%"`, and the UI multiplies it by 100, giving `NaN%`. The RCA tab renders only `root_cause_summary`, `failure_mode`, `severity`, `immediate_actions`. Downtime reads `estimated_downtime` instead of `estimated_downtime_hours`. | For v3 RCAs the user sees blanks and NaN, which pushes them to the chat (H13). | `static/script.js:174-187, 380-388, 399` |
| H15 | Reports | "Avg AI confidence" averages self-reported numbers. Priority ranking weights AI `priority_score` x2. The report does not show `kb_source`, image match quality, or whether the RCA was templated. | Management sees ungrounded numbers as KPIs. | `report_generator.py:442, 458-487, 886` |

---

## 4. User journey view (who sees what)

```mermaid
journey
    title Today: where each user meets ungrounded output
    section Planner (runs pipeline)
      Pick date and plant: 4: Planner
      See Pareto (plant not applied, date may shift): 2: Planner
      Open RCA tab (near empty, NaN confidence): 1: Planner
      Ask chat (no RCA context): 1: Planner
    section Manager (range report)
      Read exec summary: 3: Manager
      Trust avg AI confidence and priority: 1: Manager
    section Technician (incident PDF)
      Follow steps: 3: Technician
      Steps and downtime invented when kb_source is none: 1: Technician
```

---

## 5. Proposed grounded flow

Principle: the AI explains and connects evidence. It does not invent facts,
numbers, or scores. Every gate that fails lowers what the system is allowed to
say, and the UI shows that level.

```mermaid
flowchart TD
    classDef user fill:#1e3a8a,color:#fff
    classDef gate fill:#b45309,color:#fff
    classDef det fill:#334155,color:#fff
    classDef ai fill:#6d28d9,color:#fff
    classDef ok fill:#065f46,color:#fff
    classDef stop fill:#7f1d1d,color:#fff

    U["Planner picks date / range + plant"]:::user --> G1{"G1 Data gate<br/>rows for this plant AND this exact date?"}:::gate
    G1 -- no --> N1["Mark day 'no data'<br/>no fallback, no invented rows"]:::stop
    G1 -- yes --> PA["Pareto (deterministic)"]:::det
    PA --> G2{"G2 Evidence gate<br/>image for same machine + use-case<br/>within tolerance?"}:::gate
    G2 -- no --> N2["Status: NO_EVIDENCE<br/>show KB checklist only, no AI RCA"]:::stop
    G2 -- yes --> G3{"G3 Use-case gate<br/>exact prefix in manifest AND has_kb?"}:::gate
    G3 -- "no KB" --> LIM["Restricted mode<br/>AI may describe the chart only<br/>no cause, no severity, flag for review"]:::ai
    G3 -- yes --> EX["Step A: extract observations<br/>prefer model output numbers from source data;<br/>else AI reads chart into a fixed schema<br/>(zones, deviation %, threshold, direction)"]:::ai
    EX --> G4{"G4 Consistency gate<br/>chart threshold / signal matches KB?"}:::gate
    G4 -- no --> LIM
    G4 -- yes --> RS["Step B: reasoning<br/>pick cause IDs from KB root_causes or UNKNOWN<br/>each claim cites an observation or KB ref"]:::ai
    RS --> RULES["Deterministic scoring<br/>severity / priority from rules (deviation, count, trend)<br/>downtime from KB decision_after_inspection<br/>confidence = evidence match, not AI opinion"]:::det
    RULES --> V{"G5 Validation<br/>pydantic schema, enums, cause IDs exist,<br/>quoted numbers exist in observations"}:::gate
    V -- fail --> RETRY["Retry once with errors<br/>then status NEEDS_REVIEW"]:::stop
    V -- pass --> SAVE["Save RCA + provenance<br/>image key, time offset, use-case path,<br/>model, prompt version, KB hash, grounding level"]:::ok
    LIM --> SAVE
    N2 --> SAVE
    SAVE --> UI["UI and reports show grounding badge<br/>KB-backed / chart-only / no evidence / templated"]:::user
    UI --> CHAT["Chat grounded on full RCA JSON + KB<br/>says 'not in the data' for parts / cost"]:::ai
    UI --> FB["Technician confirms actual cause"]:::user
    FB --> KBH["Feeds historical_example + eval set"]:::ok
```

---

## 6. Prioritised fixes

Ordered by how much false output each removes per unit of effort.

### P0: stop feeding the AI wrong inputs (small code changes)

1. **Remove the invented Pareto row** (H3). Raise "no alarm data" instead.
2. **Never send a placeholder, stale, or other-machine image** (H5). Enforce
   `tolerance_minutes`, drop the "any PNG" fallback and the primary-image
   fallback, and return `NO_EVIDENCE` instead of calling the model.
3. **Apply the plant filter** (H1), or remove plant from the UI and reports until
   the alarm files carry it.
4. **No silent date fallback in range mode** (H2). Mark the day as no data.
5. **Fix cross-alarm exclusion** (H9). Exclude only the exact current `error_code`.
   When the source has no CLM / threshold / controller data, say "not checked"
   instead of "standalone issue".

### P1: constrain what the AI is allowed to say

6. **Take scores away from the model** (H10). Compute severity, priority, and
   downtime from rules plus KB `decision_after_inspection`. Drop AI `confidence`,
   or replace it with an evidence-match score.
7. **Root cause must be a KB cause ID or `UNKNOWN`** (H10). Add an explicit rule to
   the system prompt: "If the KB or chart does not support a claim, write
   'Not enough information'. Do not invent part names, costs, times, or
   frequencies."
8. **Strict use-case routing** (H6). Exact prefix match only. An unknown prefix
   means restricted mode, not a guessed acronym.
9. **Chart/KB consistency check** (H8). Store the expected chart title, signals,
   and threshold in each `model_doc.yaml`, and compare with the extracted
   observations before reasoning.
10. **Validate the output** (H11). Use a pydantic model, check enums and ranges,
    check that cited numbers appear in Step A observations, retry once, then mark
    `NEEDS_REVIEW`. Label templated fallbacks as `TEMPLATED` everywhere.

### P2: make it auditable and visible

11. **Store provenance** (H12) in every `rca_*.json`.
12. **Fix UI field names** (H14): parse `"85%"`, render v3 fields
    (`what_happened`, `what_went_wrong`, `what_to_do_now`, ...), and read
    `estimated_downtime_hours`.
13. **Ground the chat** (H13). Pass the full RCA JSON plus KB context, add a
    refusal rule for data the system does not hold, and replace the
    "Spare parts" and "Cost" buttons with "What should I check first?" and
    "Why do you think this is the cause?".
14. **Report grounding badges** (H15). Show `kb_source`, grounding level, and
    image match per incident. Remove "Avg AI confidence" from the executive
    summary or replace it with "% of incidents backed by KB".

### P3: content and measurement

15. **KB coverage** (H7). The sample charts look like servo / ATC zone charts
    (ServoLoad vs AbsPos, tool removal / insertion zones, ±25% threshold), so
    the next use-case KB to write is probably AGM or AHM, not more SHM. Confirm
    with the model owners which use-case produces this chart.
16. **Fix and extend `cluster_map.yaml`** (H7, H7b) for the 12 unmapped machines,
    and confirm the two suspicious equipment ids.
17. **Pull numbers from source, not pixels.** The zone table and deviation % are
    produced upstream by the anomaly model. Reading them from the model's output
    file is exact. Reading them from the PNG is a guess.
18. **Build a small eval set**: 20-30 charts with technician-confirmed causes.
    Track cause accuracy, `UNKNOWN` rate, and validation failure rate on each
    prompt or model change. Consider testing a newer Claude model on Bedrock in
    `ap-south-1` against the same set.

---

## 7. Notes and assumptions

- The 15 files in `rca_output/` use the older v2 schema (`root_cause_summary`,
  `immediate_actions`, `spare_parts_required`). They were produced before the
  current v3 prompt, so they show behaviour without KB. Current v3 output was
  not observed because no run was executed for this review.
- The source alarm XLSX files and S3 contents were not inspected. Statements
  about `alarm_type = "ANALYTICAL"` and the missing plant column come from the
  saved outputs and the code.
- The use-case behind the ServoLoad vs AbsPos chart is inferred from its labels
  and needs confirmation.
