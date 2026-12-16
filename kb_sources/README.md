# kb_sources/ — drop your source documents here

`build_kb.py` reads the files in this folder and generates the structured
Knowledge Base under `kb/`. This folder holds the ORIGINAL source documents
(xlsx + pdf); it is the input, `kb/` is the output.

## Where each file goes

```
kb_sources/
├── cluster_map.xlsx        ← the "RAG cluster info" workbook
│                             (Cluster master schema + Cluster→Usecases + equipment ids)
├── msil_specs.xlsx         ← "MSIL machine shop eqpt Specs Guidelines"
│                             (the 386-point spec guidelines)
├── boi.xlsx                ← "Annex Equipment BOI sheet"  (OPTIONAL - not used for
│                             the PoC; kept only for reference, no parts data in KB)
└── usecase_docs/           ← one PDF per analytical use-case (the model documents)
    ├── SHM.pdf             ← Spindle Health Monitoring model doc
    ├── AHM.pdf             ← Axis Health Monitoring   (add as you get them)
    ├── AGM.pdf             ← ATC Gearbox Monitoring
    └── ...                 ← file name (without .pdf) MUST match the use-case id
                              used in kb_manifest.yaml (SHM, AHM, AGM, SAM, SIA,
                              SRI, WAHM, GHM, RAHM, FHM)
```

## File naming rules

- **Use-case PDFs**: name each file `<USECASE_ID>.pdf` — e.g. `SHM.pdf`. The id
  must match the `image_prefix` used in the anomaly image filenames
  (`SHM_FCB_050_...png`) and the id in `kb/kb_manifest.yaml`.
- **Excel workbooks**: exact sheet names can vary; `build_kb.py` tries several
  common names and prints what it found. If it can't find a sheet it will tell
  you which one to check.

## How to run the ingestion

```bash
python build_kb.py            # reads kb_sources/, writes kb/
python build_kb.py --dry-run  # show what WOULD be written, change nothing
```

After it runs, verify:

```bash
python -c "from kb_manager import get_manifest; print(get_manifest().status())"
```

## Important

- No parts / inventory / BOI data is written into the KB (by design).
- All generated text should be plain English for line technicians. `build_kb.py`
  extracts and structures the PDF text; you should review the generated YAML and
  simplify any jargon before relying on it in production.
- These source files may contain confidential info — this folder is git-ignored.
