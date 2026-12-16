# rca: AugMaint diagnostic RCA on LangGraph (P0 + P1)

Design: `docs/platform/langgraph_framework.md` (local only). This folder is the back end of the Diagnostic
bot; the screen follows the Augmaint Self Analysis Figma. P0 and P1 run on a developer machine with
read-only data.

## What it does for one alarm

```
load_alarm -> route_usecase -+-> fetch_chart --+
                             +-> load_kb ------+-> assemble -> cache_check -> llm_explain -> validate -+-> finalize
                             +-> load_context -+   (G1, G2)                      ^   (G3)              |
                                                                                 +---- retry once -----+
unknown alarm name -> facts_only          no chart (G1 fails) -> finalize as NO EVIDENCE, no AI call
```

| Step | What | Source |
|---|---|---|
| load_alarm | the `ml.mlinference` row by `inferenceid` | `kb/platform/queries/ml_inference_by_id.sql` |
| route_usecase | exact alarm name → use-case code, else image prefix | `kb/kb_manifest.yaml` `alarm_names` |
| fetch_chart | PNG at the exact `anomalygraph` S3 key, never a guessed key | S3 read only |
| load_kb | rule, chart guide, checks, causes, masters (display names, thresholds, life cycle) | `kb/usecases/<CODE>/`, `kb/platform/usecases/<CODE>.yaml`, `masters_context.py` |
| load_context | other alarms and downtime ±24 h, history of the same alarm (repeats, false alarms, technician comments) | `cross_alarms_for_machine.sql`, `alarm_history.sql` |
| assemble | numbered evidence `E-ALARM`, `E-CHART`, `E-KB-RULE`, `E-KB-CAUSE-n`, `E-KB-STEP-n`, `E-MASTERS`, `E-XA-n`, `E-DT-n`, `E-HIST`; gates G1 (chart) and G2 (KB causes + checks); evidence hash | `rca/evidence.py` |
| llm_explain | Claude reads the chart + evidence, picks a KB cause id or UNKNOWN, cites evidence ids | `rca/llm.py` |
| validate (G3) | JSON schema; cause id exists; cited ids exist; check steps exist; quoted limit = KB limit; every % in the text is in the evidence or the chart readings | `rca/validate.py` |
| finalize | badge, rule-based severity / priority / downtime, KB checks, card + report-compatible copy | `rca/rules.py`, `kb/rca_rules.yaml`, `rca/store.py` |

Badges: **KB-BACKED** (validated, KB cause list), **CHART ONLY** (validated, no KB causes yet; cause is
UNKNOWN), **NO EVIDENCE** (chart missing; no AI), **NEEDS REVIEW** (AI answer failed the checks twice;
its text is not shown), **FACTS ONLY** (alarm type not in the KB).

The AI never sets severity, priority, confidence or downtime. Those come from `kb/rca_rules.yaml`
(engineering judgement, to be agreed with maintenance).

## Run locally

Needs valid SSO logins (`aws sso login --sso-session msil`) for the sandbox (Bedrock), IoT PROD (charts)
and the RDS tunnel (DB, read-only session).

```powershell
$env:RCA_BEDROCK_PROFILE = "de-opx1-sandbox-awsadministratoraccess"   # Bedrock
$env:RCA_S3_PROFILE      = "de-iot-prod-iot-pm-prod-set"              # charts, read only
uv run --with-requirements requirements.txt python -m rca.cli diagnose --inferenceid 52339 --draft-kb
uv run --with-requirements requirements.txt python -m rca.cli diagnose --inferenceid 52339 --mode legacy   # P0: today's prompt
uv run --with-requirements requirements.txt python -m rca.cli golden --per-alarm 2 --days 150 --draft-kb --compare-legacy
# no AWS at all:
uv run --with-requirements requirements.txt python -m rca.cli snapshot --alarmname "Axis Health Alarm" --offline --fake-llm
uv run --with-requirements requirements.txt --with pytest python -m pytest tests/test_rca_graph.py -q
```

`--draft-kb` uses the unreviewed `*.generated.yaml` KBs (only SHM is reviewed today); cards then show
`kb_source: <CODE>/model_doc.generated.yaml (DRAFT - not reviewed)`.

Outputs (git-ignored): `runs_cache/rca/cards/<case>.json` (full card with evidence, gates, rules, AI
answer, validation, timings), `runs_cache/rca/eval/<ts>/results.csv` (golden run), and a copy in the
`rca_*.json` shape in `RCA_LEGACY_OUT` (default `rca_output/`) so `report_generator.py` keeps working.

## Next phases

P2 Cognito token check + platform RBAC + shop scope, DynamoDB checkpointer (`langgraph-checkpoint-aws`) and card
table, Lambda behind the Augmaint API. P3 nightly batch + bot chat on a card. P4 approvals through the platform
inbox (`interrupt()` / `Command(resume=...)`): deep analysis, threshold change, KB activation.
