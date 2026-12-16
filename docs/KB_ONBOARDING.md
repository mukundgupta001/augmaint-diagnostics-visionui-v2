# Knowledge Base Onboarding Guide

The AugMaint Knowledge Base lives under `kb/` as plain YAML files. You can add
new machines, new analytical use-cases (ML models), and new maintenance
standards **without touching any Python code**. The pipeline reads these files
at runtime via `kb_manager.py`.

There is **no parts/inventory data** in the KB by design - it holds diagnostic
knowledge only.

---

## The three KB dimensions

```
kb/
├── kb_manifest.yaml      ← master registry: alarm categories, machine types, use-cases
├── cluster_map.yaml      ← routing: equipment id → cluster → applicable use-cases
├── machines/             ← 1. machine-type context (subsystems, data source)
│   └── <MACHINE_TYPE>/machine_info.yaml
├── usecases/             ← 2. per ML model: how it works, what to check, causes
│   └── <USECASE_ID>/
│       ├── model_doc.yaml
│       ├── checking_steps.yaml
│       └── root_causes.yaml
└── standards/            ← 3. MSIL spec guidelines, indexed by subsystem
    └── <subsystem>.yaml
```

At RCA time the loader:
1. Finds the use case: exact alarm name (`ml.mlinference.alarmname`, listed in
   `alarm_names` in the manifest), else the anomaly image prefix (only for use cases
   whose PNG starts with the code, e.g. `SHM_...png`), else the display name.
2. Resolves the machine → cluster → machine type via `cluster_map.yaml`, then
   `kb/platform/crosswalk/machines.yaml` (all machines, local only).
3. Loads that use case's `usecases/<CODE>/*` + the machine type's `machine_info.yaml`
   + the MSIL standards relevant to that use case / subsystem.
4. Adds facts from the Augmaint masters for that machine (see below).
5. Merges everything into plain-language prompt context for Claude.

---

## Masters used by the RCA (Equipment, Parameter, Threshold, Life Cycle)

`masters_context.py` adds four sections to every RCA prompt, from a read-only snapshot
in `kb/platform/masters/*.csv` (git-ignored, prod data):

| Master (MASTER tab) | Table | What the RCA uses |
|---|---|---|
| Equipment Master | `"iot-augmaint-equipment-master"` (is_latest) | machine name, description, line, shop, make, model, controller |
| Parameter Master | `"iot-augmaint-parameter-master"` (is_latest, is_active) | **Display Name** of every signal the model reads, unit, LCL/UCL. The answer uses these operator names instead of tag names |
| Threshold Alert Master | `"iot-augmaint-threshold-master"` (is_latest) | limit rules on the same subsystem, so the RCA can check for related THRESHOLD alarms |
| Life Cycle Master | `iot_clm_component_master` (available_in_current_master) | usage- and time-based maintenance / replacement items in the same area. Parts named as causes or spares must come from here or the KB |

The CLM module's runtime tables (`iot_clm_component`, `_maintenance`, `_daywise_usage`) are a
separate module and are not used.

Which threshold elements and life-cycle component families belong to a use case is set per
subsystem in `kb/masters_map.yaml` (keyword lists, no code change to extend).

Refresh the snapshot (needs `aws sso login`): `pwsh -File tools/export_masters.ps1`

---

## Adding a KB that was built from a model PDF or pipeline code

New KBs arrive as drafts. A draft is three `*.generated.yaml` files in `kb/usecases/<CODE>/`
plus a PDF in `docs/platform/usecase_pdfs/`.

1. **Send the material.** Put team PDFs / posters in `_research/raw/modelops_pdfs/` (any name).
   The extraction follows `_research/raw/modelops_kb/BRIEF.md` (ModelOps) or
   `_research/raw/glue_streams/BRIEF.md` (Glue jobs). Code wins over a document; conflicts
   are listed in the KB.
2. **Review the draft** with the process engineer: `model_doc.generated.yaml`,
   `checking_steps.generated.yaml`, `root_causes.generated.yaml`. Each file's header lists
   what still needs a decision.
3. **Activate it.** Rename the three files to `model_doc.yaml`, `checking_steps.yaml`,
   `root_causes.yaml`, then in `kb/kb_manifest.yaml` set `kb_status: reviewed` and
   `has_kb: true` for that code.
4. **Restart** the app. `GET /api/kb/status` lists it under `usecases_with_kb`.

To use drafts in the RCA before review, set `KB_ALLOW_DRAFT=true`. The report then shows
`kb_source: <CODE>/model_doc.generated.yaml (DRAFT - not reviewed)`, and the prompt tells
the model to treat the draft causes as likely, not confirmed.

---

## How to add a NEW machine

1. Find (or create) the cluster it belongs to in `kb/cluster_map.yaml`:

   ```yaml
   clusters:
     MAC_DRI_CNC_HOW_FAN:
       machine_type: CNC_Fanuc
       usecases: [SHM, AHM, AGM, SAM, SPIM, SIM, WAHM, FHM]
       equipment_ids:
         - 1KCLCBMAC000050
         - <NEW_EQUIPMENT_ID>        # ← add here
   ```

2. Add the short name used in anomaly image filenames so images resolve:

   ```yaml
   machine_short_names:
     FCB_050: {equipment_id: 1KCLCBMAC000050, cluster: MAC_DRI_CNC_HOW_FAN}
     <NEW_SHORT>: {equipment_id: <NEW_EQUIPMENT_ID>, cluster: MAC_DRI_CNC_HOW_FAN}
   ```

That's it - the new machine inherits all the use-cases + KB of its cluster.

---

## How to add a NEW machine type

Only needed for a genuinely new kind of machine (e.g. a new robot family).

1. Register it in `kb/kb_manifest.yaml` under `machine_types`.
2. Create `kb/machines/<MACHINE_TYPE>/machine_info.yaml`:

   ```yaml
   machine_type: <MACHINE_TYPE>
   description: "Plain description of this machine"
   data_source: "Where the signals come from"
   subsystems:
     - name: <Subsystem>
       what_it_does: "Plain description"
       common_issues: ["...", "..."]
   ```

---

## How to add a NEW analytical use-case (ML model)

This is the main growth path as new models are onboarded.

1. Register it in `kb/kb_manifest.yaml` under `usecases`:

   ```yaml
   usecases:
     XYZ:                              # short id (also the image filename prefix)
       id: 99
       display_name: "Your Model Display Name"
       machine_types: [CNC_Fanuc]
       model_algorithm: "e.g. LightGBM Regressor"
       alarm_category: ANALYTICAL
       image_prefix: "XYZ"             # must match the anomaly PNG filename prefix
       subsystems: [spindle]           # used to pull relevant MSIL standards
       has_kb: true                    # set true once you add the files below
   ```

2. Create `kb/usecases/XYZ/model_doc.yaml` (plain language, see `SHM` as the
   reference example). Key fields:

   ```yaml
   usecase_id: XYZ
   display_name: "Your Model Display Name"
   image_prefix: "XYZ"
   model_algorithm: "..."
   what_this_monitors: "Plain sentence."
   how_it_works: "Plain paragraph, NO ML jargon."
   alarm_trigger: "When ... crosses ... for ..."
   how_to_read_the_chart: |
     Plain guide to the chart lines/dots and what they mean.
   parameters_monitored:
     - name: <signal>
       what_it_measures: "Plain description"
       normal_behaviour: "Plain description"
   key_relationship: "The single most useful diagnostic clue, in plain words."
   historical_example: "A confirmed past case, if available."
   ```

3. Create `kb/usecases/XYZ/checking_steps.yaml`:

   ```yaml
   usecase_id: XYZ
   when_alarm_fires:
     - step: 1
       action: "Plain instruction"
       tool: "Tool needed"
       time_minutes: 5
       what_it_means: "What this check tells you"
   ```

4. Create `kb/usecases/XYZ/root_causes.yaml`:

   ```yaml
   usecase_id: XYZ
   causes:
     - id: 1
       cause: "Plain cause"
       how_it_shows: "..."
       how_to_verify: "..."
       how_to_fix: "..."
   risk_if_ignored: "Plain consequences."
   preventive_maintenance:
     - task: "Plain task"
       frequency: "Weekly"
       msil_spec: 87        # optional link to a standard id
   ```

Reload (restart the app / rebuild the image) and the new use-case is live.
`GET /api/kb/status` will now list `XYZ` under `usecases_with_kb`.

---

## How to add / update MSIL standards

Standards are grouped by subsystem in `kb/standards/<subsystem>.yaml`. Each entry
is tagged with the use-cases and subsystems it applies to, so the loader pulls
only the relevant ones into any given RCA.

```yaml
category: "Spindle standards"
source: "MSIL Machine Specification Guidelines"
standards:
  - id: 87
    subsystem: [spindle]
    tags: [air_curtain, preventive]
    plain_language: "Plain explanation of the requirement and why it matters."
    troubleshooting_use: "How a technician uses this during diagnosis."
    pm_task: "Related preventive task - frequency."
    relevant_to_usecases: [SHM, SAM]
```

- `relevant_to_usecases` → the use-cases this spec should appear for.
- `subsystem` → also matched against the use-case's subsystems.
- `plain_language` → what actually gets shown to Claude and in the report.

---

## Language rule (important)

All KB text that reaches the report must be **plain English** for line
technicians and management. Avoid ML terms (LightGBM, regression, R-squared,
feature vector). Say "the system expected" / "the spindle is working harder than
normal" / "the bearing may be worn" instead. The system prompt enforces this too,
but starting from plain KB content produces the best results.

---

## Quick checks

```bash
# What use-cases have full KB vs still need content?
curl http://localhost:8000/api/kb/status

# What does the system think a given machine is?
curl http://localhost:8000/api/kb/machine/FCB_050
# → machine_type, cluster, applicable use-cases
```
