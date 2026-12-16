"""
kb_manager.py
=============
Structured Knowledge Base loader for AugMaint (v3).

Replaces the old flat KnowledgeBasePDFLoader + hardcoded alarm maps with a
file-based, code-free KB that has three dimensions:

    1. usecases/<ID>/   -> how each ML model works, what to check, common causes
    2. machines/<TYPE>/ -> machine-type context (subsystems, data source)
    3. standards/*.yaml -> MSIL spec guidelines, indexed by subsystem

Routing (equipment_id -> cluster -> applicable use-cases, and the reverse
short-name lookup used to parse anomaly image filenames) lives in
cluster_map.yaml.

Design goals
------------
* Adding a new use-case or machine = drop a folder + edit YAML. No code change.
* Everything degrades gracefully: if kb/ is missing or a use-case has no KB,
  we fall back to embedded defaults so the pipeline never hard-crashes.
* Plain-language content only (audience = line technicians / management).

Backward compatibility
-----------------------
This module RE-EXPORTS get_alarm_acronym / get_alarm_display_name /
get_alarm_pdf so existing callers keep working while machine_rca_pipeline.py
migrates to KBLoaderV2.
"""

from __future__ import annotations

import os
import re
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

logger = logging.getLogger("KB_Manager")

# PyYAML is required for the structured KB. If it is somehow missing we fall
# back to the hardcoded maps below so the system still runs.
try:
    import yaml
    _YAML_OK = True
except Exception as _e:  # pragma: no cover
    _YAML_OK = False
    logger.warning("PyYAML not available (%s) - KB will use hardcoded fallback maps", _e)


# ─────────────────────────────────────────────────────────────────────────────
# Hardcoded fallback maps (mirror the original machine_rca_pipeline.py maps).
# Used only when kb/ or PyYAML is unavailable.
# ─────────────────────────────────────────────────────────────────────────────
# Order matters: more specific keys first (the first key contained in the alarm text wins).
# Codes match kb/kb_manifest.yaml v2 (SPIM/SIM/PGAN replace the old SIA/SRI/GHM).
_FALLBACK_ACRONYM_MAP: dict[str, str] = {
    "atc gearbox monitoring alarm":    "AGM",
    "gearbox":                         "AGM",
    "spindle alignment":               "SAM",
    "spindle health monitoring alarm": "SHM",
    "spindle health":                  "SHM",
    "spindle insulation":              "SPIM",
    "servo insulation":                "SIM",
    "washing axis health":             "WAHM",
    "plc gantry":                      "PGAN",
    "gantry health monitoring":        "GAHM",
    "gantry axis health":              "GAHM",
    "robot axis":                      "RAHM",
    "axis health":                     "AHM",
    "fan health":                      "FHM",
    "jig cylinder stroke":             "JCS",
    "jig proximity":                   "JPS",
    "induction motor":                 "IMHM",
    "casting hydraulic pressure":      "CHPM",
    "hydraulic equipment monitoring":  "HEV",
    "ladle health":                    "LHM",
    "vacuum system health":            "VSHM",
    "tiebar health":                   "TIEBAR",
    "door servo":                      "DOOR_SERVO",
    "filling health":                  "FILLING",
    "door health monitoring":          "FURNACE_DOOR",
    "heater health monitoring":        "FURNACE_HEATER",
    "hydraulic cylinder response":     "HYD_CYL_RESP",
    "paint startup":                   "PAINT_STARTUP",
    "shuttle cylinder":                "SHUTTLE_CYL",
    "shuttle motor":                   "SHUTTLE_MOTOR",
    "analytical":                      "ANALYTICAL",
}

_FALLBACK_DISPLAY_MAP: dict[str, str] = {
    "AGM":        "ATC Gearbox Monitoring",
    "SAM":        "Spindle Alignment Monitoring",
    "SHM":        "Spindle Health Monitoring",
    "SPIM":       "Spindle Insulation Monitoring",
    "SIM":        "Servo Insulation Monitoring",
    "WAHM":       "Washing Axis Health Monitoring",
    "PGAN":       "PLC Gantry Axis Health Monitoring",
    "GAHM":       "Gantry Traverse Axis Monitoring",
    "AHM":        "Axis Health Monitoring",
    "RAHM":       "Robot Axis Health Monitoring",
    "FHM":        "Fan Health Monitoring",
    "TIEBAR":     "Tiebar Health Monitoring",
    "ANALYTICAL": "ANALYTICAL",
}

# Old codes still used in saved reports / older manifests.
_LEGACY_CODES: dict[str, str] = {"SIA": "SPIM", "SRI": "SIM", "GHM": "PGAN"}

# Draft KB files (kb/usecases/<CODE>/*.generated.yaml) are built from code + data but are
# not reviewed yet. They are only used when this is set to true; the RCA then labels its
# kb_source as DRAFT so reports never present them as reviewed.
KB_ALLOW_DRAFT = os.getenv("KB_ALLOW_DRAFT", "false").strip().lower() in ("1", "true", "yes")


# ─────────────────────────────────────────────────────────────────────────────
# KBContext - the structured payload handed to the prompt builder
# ─────────────────────────────────────────────────────────────────────────────
@dataclass
class KBContext:
    """Everything the RCA prompt needs, merged from all three KB dimensions."""
    usecase_id: str = "UNKNOWN"
    usecase_name: str = ""
    model_algorithm: str = ""
    machine_type: str = ""
    cluster_id: str = ""
    equipment_id: str = ""

    machine_info: str = ""               # plain-language machine description
    what_this_monitors: str = ""
    how_it_works: str = ""
    alarm_trigger: str = ""
    how_to_read_the_chart: str = ""
    key_relationship: str = ""
    historical_example: str = ""

    parameters_monitored: list = field(default_factory=list)
    checking_steps: list = field(default_factory=list)
    common_causes: list = field(default_factory=list)
    risk_if_ignored: str = ""
    preventive_maintenance: list = field(default_factory=list)
    standards: list = field(default_factory=list)   # relevant MSIL specs

    kb_source: str = "none"              # which KB file/use-case drove this
    has_structured_kb: bool = False      # False => degraded/fallback content
    kb_status: str = "none"              # reviewed | draft | none
    masters_section: str = ""            # Equipment / Parameter / Threshold / Life Cycle master facts
    masters_used: dict = field(default_factory=dict)   # counts per master, for reports

    def to_prompt_sections(self, max_chars: int = 12000) -> str:
        """Render the context into clearly-labeled prompt sections."""
        parts: list[str] = []

        if self.kb_status == "draft":
            parts.append("--- KB STATUS ---")
            parts.append("The knowledge base below is a DRAFT generated from the pipeline code and data. "
                         "It has not been reviewed by a process engineer. Treat its causes and checks as "
                         "likely, not confirmed, and say so in the answer.")
            parts.append("")

        if self.machine_type or self.cluster_id:
            parts.append("--- ABOUT THIS MACHINE ---")
            mt = self.machine_type or "Unknown machine type"
            cl = f" (cluster: {self.cluster_id})" if self.cluster_id else ""
            parts.append(f"{mt}{cl}")
            if self.machine_info:
                parts.append(self.machine_info.strip())
            parts.append("")

        if self.what_this_monitors or self.how_it_works:
            parts.append(f"--- HOW THE MONITORING SYSTEM WORKS ({self.usecase_id}: {self.usecase_name}) ---")
            if self.model_algorithm:
                parts.append(f"Model: {self.model_algorithm}")
            if self.what_this_monitors:
                parts.append(self.what_this_monitors.strip())
            if self.how_it_works:
                parts.append(self.how_it_works.strip())
            parts.append("")

        if self.how_to_read_the_chart:
            parts.append("--- HOW TO READ THE CHART ---")
            parts.append(self.how_to_read_the_chart.strip())
            parts.append("")

        if self.alarm_trigger:
            parts.append("--- WHEN THE ALARM IS RAISED ---")
            parts.append(self.alarm_trigger.strip())
            parts.append("")

        if self.key_relationship:
            parts.append("--- KEY DIAGNOSTIC CLUE ---")
            parts.append(self.key_relationship.strip())
            parts.append("")

        if self.parameters_monitored:
            parts.append("--- PARAMETERS THE MODEL USES ---")
            for p in self.parameters_monitored:
                nm = p.get("name", "")
                wm = p.get("what_it_measures", "")
                nb = p.get("normal_behaviour", "")
                parts.append(f"- {nm}: {wm}. Normal: {nb}")
            parts.append("")

        if self.checking_steps:
            parts.append("--- WHAT TO CHECK (step by step) ---")
            for s in self.checking_steps:
                step = s.get("step", "")
                act = s.get("action", "")
                mean = s.get("what_it_means", "")
                line = f"{step}. {act}"
                if mean:
                    line += f" ({mean})"
                parts.append(line)
            parts.append("")

        if self.common_causes:
            parts.append("--- COMMON CAUSES ---")
            for c in self.common_causes:
                cause = c.get("cause", "")
                shows = c.get("how_it_shows", "")
                verify = c.get("how_to_verify", "")
                fix = c.get("how_to_fix", "")
                parts.append(f"- {cause}: shows as {shows} | verify: {verify} | fix: {fix}")
            parts.append("")

        if self.standards:
            parts.append("--- MACHINE STANDARDS RELEVANT TO THIS ALARM (MSIL) ---")
            for st in self.standards:
                sid = st.get("id", "")
                txt = st.get("plain_language", "").strip()
                parts.append(f"- (Spec #{sid}) {txt}")
            parts.append("")

        if self.historical_example:
            parts.append("--- SIMILAR PAST CASE ---")
            parts.append(self.historical_example.strip())
            parts.append("")

        text = "\n".join(parts).strip()
        if len(text) > max_chars:
            text = text[:max_chars] + "\n...[KB truncated]"
        # Masters facts have their own budget (row counts are capped in masters_context.py),
        # so a long use-case KB can never push out the machine's display names / limits / parts.
        if self.masters_section:
            text += "\n\n" + self.masters_section.strip()[:6000]
        return text


# ─────────────────────────────────────────────────────────────────────────────
# KBManifest - loads manifest + cluster map, provides routing lookups
# ─────────────────────────────────────────────────────────────────────────────
class KBManifest:
    def __init__(self, kb_dir: Optional[str] = None):
        self.kb_dir = Path(kb_dir or os.getenv("KB_DIR", "./kb"))
        self.manifest: dict = {}
        self.cluster_map: dict = {}
        self._loaded = False
        self._load()

    def _read_yaml(self, path: Path) -> dict:
        if not _YAML_OK or not path.exists():
            return {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                return yaml.safe_load(f) or {}
        except Exception as e:
            logger.warning("Failed to read %s: %s", path, e)
            return {}

    def _load(self):
        self.manifest = self._read_yaml(self.kb_dir / "kb_manifest.yaml")
        self.cluster_map = self._read_yaml(self.kb_dir / "cluster_map.yaml")
        self._loaded = bool(self.manifest)
        if self._loaded:
            logger.info("KB manifest loaded from %s (%d use-cases, %d clusters)",
                        self.kb_dir,
                        len(self.manifest.get("usecases", {})),
                        len(self.cluster_map.get("clusters", {})))
        else:
            logger.warning("KB manifest not found at %s - using hardcoded fallbacks", self.kb_dir)

    @property
    def available(self) -> bool:
        return self._loaded

    # ── Use-case lookups ────────────────────────────────────────────────────
    def usecases(self) -> dict:
        return self.manifest.get("usecases", {})

    def resolve_code(self, code: Optional[str]) -> Optional[str]:
        """Map a use-case code or an old alias (SIA, SRI, GHM) to the manifest key."""
        if not code:
            return code
        up = str(code).strip().upper()
        ucs = self.usecases()
        if up in ucs:
            return up
        for uid, u in ucs.items():
            if up in [str(a).upper() for a in (u.get("aliases") or [])]:
                return uid
        return _LEGACY_CODES.get(up, up)

    def usecase_by_prefix(self, prefix: str) -> Optional[str]:
        """Given an image-filename prefix like 'SHM', return the use-case id.

        Only prefixes declared in the manifest count. Many streams name the PNG after the
        machine (HPDC_B3_..., CCF4_..., JIG_5110_...), and those prefixes must NOT be taken
        as a use-case code; the caller then routes by alarm name instead.
        """
        prefix_up = (prefix or "").strip().upper()
        if not prefix_up:
            return None
        for uid, u in self.usecases().items():
            pref = u.get("image_prefix") if "image_prefix" in u else uid
            if pref and str(pref).upper() == prefix_up:
                return uid
        for uid, u in self.usecases().items():
            if prefix_up in [str(a).upper() for a in (u.get("aliases") or [])]:
                return uid
        return None

    def usecase_meta(self, usecase_id: str) -> dict:
        return self.usecases().get(self.resolve_code(usecase_id) or "", {})

    def usecase_by_alarm_name(self, alarm_name: Optional[str]) -> Optional[str]:
        """Exact (case-insensitive) match on the manifest alarm_names = ml.mlinference.alarmname."""
        key = " ".join(str(alarm_name or "").split()).lower()
        if not key:
            return None
        for uid, u in self.usecases().items():
            for n in u.get("alarm_names") or []:
                if " ".join(str(n).split()).lower() == key:
                    return uid
        return None

    # ── Machine / cluster lookups ─────────────────────────────────────────────
    def _short_names(self) -> dict:
        return self.cluster_map.get("machine_short_names", {})

    def _clusters(self) -> dict:
        return self.cluster_map.get("clusters", {})

    def resolve_machine(self, machine_id: str) -> dict:
        """
        Resolve a machine id (or short name like 'FCB_050') to its cluster and
        machine type. Returns a dict with keys: equipment_id, cluster,
        machine_type, usecases (list). Empty-ish dict if unknown.
        """
        mid = (machine_id or "").strip()
        short = self._short_names()
        clusters = self._clusters()

        # 1. Direct short-name match (e.g. FCB_050)
        entry = short.get(mid)
        # 2. Case-insensitive short-name match
        if entry is None:
            for k, v in short.items():
                if k.upper() == mid.upper():
                    entry = v
                    break
        # 3. Try to match by equipment id contained in any cluster
        cluster_id = None
        equipment_id = None
        if entry:
            cluster_id = entry.get("cluster")
            equipment_id = entry.get("equipment_id")
        else:
            for cid, c in clusters.items():
                if mid in (c.get("equipment_ids") or []):
                    cluster_id = cid
                    equipment_id = mid
                    break

        if not cluster_id:
            # 4. Fallback: full machine crosswalk built from the prod DB (local only, git-ignored)
            m = self._crosswalk_lookup(mid)
            if m:
                return {
                    "equipment_id": m.get("equipment_id", mid),
                    "cluster": m.get("cluster") or "",
                    "machine_type": m.get("machine_type") or "",
                    "usecases": m.get("usecases_configured") or [],
                }
            return {"equipment_id": mid, "cluster": "", "machine_type": "", "usecases": []}

        c = clusters.get(cluster_id, {})
        return {
            "equipment_id": equipment_id or mid,
            "cluster": cluster_id,
            "machine_type": c.get("machine_type", ""),
            "usecases": c.get("usecases", []),
        }

    def _crosswalk_lookup(self, mid: str) -> Optional[dict]:
        """Look a machine up in kb/platform/crosswalk/machines.yaml by equipment id or name."""
        if not hasattr(self, "_xw_index"):
            self._xw_index = {}
            p = self.kb_dir / "platform" / "crosswalk" / "machines.yaml"
            if _YAML_OK and p.exists():
                try:
                    with open(p, "r", encoding="utf-8") as f:
                        data = yaml.safe_load(f) or {}
                    for m in data.get("machines") or []:
                        keys = [m.get("equipment_id"), m.get("name")] + list(m.get("short_names") or [])
                        for k in keys:
                            if k:
                                self._xw_index.setdefault(str(k).strip().upper(), m)
                    logger.info("Machine crosswalk loaded: %d keys", len(self._xw_index))
                except Exception as e:  # pragma: no cover
                    logger.warning("Failed to read machine crosswalk %s: %s", p, e)
        return self._xw_index.get((mid or "").strip().upper())

    def status(self) -> dict:
        """Coverage summary for the /api/kb/status endpoint."""
        ucs = self.usecases()
        covered = [uid for uid, u in ucs.items() if u.get("has_kb")]
        missing = [uid for uid, u in ucs.items() if not u.get("has_kb")]
        drafts = [uid for uid in missing
                  if (self.kb_dir / "usecases" / uid / "model_doc.generated.yaml").exists()]
        return {
            "kb_available": self.available,
            "kb_dir": str(self.kb_dir),
            "usecases_total": len(ucs),
            "usecases_with_kb": covered,
            "usecases_without_kb": missing,
            "usecases_with_draft_kb": drafts,
            "draft_kb_enabled": KB_ALLOW_DRAFT,
            "clusters_total": len(self._clusters()),
            "machines_mapped": len(self._short_names()),
        }


# ─────────────────────────────────────────────────────────────────────────────
# KBLoaderV2 - merges use-case + machine-type + standards into a KBContext
# ─────────────────────────────────────────────────────────────────────────────
class KBLoaderV2:
    # image filename pattern:  SHM_FCB_050_1_2025-01-23 23_58_25_anomaly.png
    _PREFIX_RE = re.compile(r"^([A-Za-z]+)_")

    def __init__(self, manifest: Optional[KBManifest] = None):
        self.manifest = manifest or KBManifest()
        self._cache: dict[str, KBContext] = {}
        self._standards_cache: Optional[list] = None

    # ── helpers ───────────────────────────────────────────────────────────────
    def _read_yaml(self, path: Path) -> dict:
        if not _YAML_OK or not path.exists():
            return {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                return yaml.safe_load(f) or {}
        except Exception as e:
            logger.warning("Failed to read %s: %s", path, e)
            return {}

    @staticmethod
    def usecase_from_image_name(image_name: str) -> Optional[str]:
        """Extract the use-case prefix from an anomaly image filename."""
        if not image_name:
            return None
        base = os.path.basename(str(image_name))
        m = KBLoaderV2._PREFIX_RE.match(base)
        return m.group(1).upper() if m else None

    def _load_standards(self) -> list:
        if self._standards_cache is not None:
            return self._standards_cache
        std_dir = self.manifest.kb_dir / "standards"
        all_std: list = []
        if std_dir.exists():
            for fp in sorted(std_dir.glob("*.yaml")):
                data = self._read_yaml(fp)
                for st in data.get("standards", []):
                    all_std.append(st)
        self._standards_cache = all_std
        return all_std

    def _standards_for(self, usecase_id: str, subsystems: list) -> list:
        out = []
        subs = set(s.lower() for s in (subsystems or []))
        for st in self._load_standards():
            uc_ok = usecase_id in (st.get("relevant_to_usecases") or [])
            sub_ok = bool(subs.intersection(set(str(s).lower() for s in (st.get("subsystem") or []))))
            if uc_ok or sub_ok:
                out.append(st)
        return out

    # ── main entry point ───────────────────────────────────────────────────────
    def load_context(self, machine_id: str, alarm_type: str,
                     image_name: Optional[str] = None) -> KBContext:
        """
        Build a KBContext for an alarm.

        Resolution order for the use-case:
          1. image filename prefix (most reliable: 'SHM_FCB_050_...' -> SHM)
          2. alarm_type text mapped via manifest / fallback acronym map
        """
        # 1. Determine use-case
        usecase_id = None
        # Alarm name first when it is an exact known alarmname (most reliable for streams whose
        # PNG is named after the machine), then the image prefix, then fuzzy alarm-name matching.
        exact = self.manifest.usecase_by_alarm_name(alarm_type)
        if exact:
            usecase_id = exact
        if not usecase_id and image_name:
            prefix = self.usecase_from_image_name(image_name)
            if prefix:
                usecase_id = self.manifest.usecase_by_prefix(prefix)
        if not usecase_id:
            usecase_id = get_alarm_acronym(alarm_type)
        usecase_id = self.manifest.resolve_code(usecase_id) or usecase_id

        cache_key = f"{machine_id}|{usecase_id}"
        if cache_key in self._cache:
            return self._cache[cache_key]

        ctx = KBContext(usecase_id=usecase_id)

        # 2. Resolve machine -> cluster -> machine_type
        resolved = self.manifest.resolve_machine(machine_id)
        ctx.equipment_id = resolved.get("equipment_id", machine_id)
        ctx.cluster_id = resolved.get("cluster", "")
        ctx.machine_type = resolved.get("machine_type", "")

        # 3. Use-case metadata from manifest
        meta = self.manifest.usecase_meta(usecase_id)
        ctx.usecase_name = meta.get("display_name", get_alarm_display_name(alarm_type))
        ctx.model_algorithm = meta.get("model_algorithm", "")
        subsystems = meta.get("subsystems", [])

        # 4. Machine-type context
        if ctx.machine_type:
            mi = self._read_yaml(
                self.manifest.kb_dir / "machines" / ctx.machine_type / "machine_info.yaml"
            )
            if mi:
                subs = mi.get("subsystems", [])
                sub_lines = [f"- {s.get('name')}: {s.get('what_it_does')}" for s in subs]
                ctx.machine_info = (
                    (mi.get("description", "") + "\n" if mi.get("description") else "")
                    + (f"Data source: {mi.get('data_source')}\n" if mi.get("data_source") else "")
                    + ("Subsystems:\n" + "\n".join(sub_lines) if sub_lines else "")
                ).strip()

        # 5. Use-case KB (model_doc / checking_steps / root_causes)
        uc_dir = self.manifest.kb_dir / "usecases" / usecase_id
        model_doc = self._read_yaml(uc_dir / "model_doc.yaml")
        checking = self._read_yaml(uc_dir / "checking_steps.yaml")
        root = self._read_yaml(uc_dir / "root_causes.yaml")
        draft = False
        if not model_doc and KB_ALLOW_DRAFT:
            model_doc = self._read_yaml(uc_dir / "model_doc.generated.yaml")
            checking = checking or self._read_yaml(uc_dir / "checking_steps.generated.yaml")
            root = root or self._read_yaml(uc_dir / "root_causes.generated.yaml")
            draft = bool(model_doc)

        if model_doc:
            ctx.has_structured_kb = True
            ctx.kb_status = "draft" if draft else "reviewed"
            ctx.kb_source = (f"{usecase_id}/model_doc.generated.yaml (DRAFT - not reviewed)" if draft
                             else f"{usecase_id}/model_doc.yaml")
            ctx.what_this_monitors = model_doc.get("what_this_monitors", "")
            ctx.how_it_works = model_doc.get("how_it_works", "")
            ctx.alarm_trigger = model_doc.get("alarm_trigger", "")
            ctx.how_to_read_the_chart = model_doc.get("how_to_read_the_chart", "")
            ctx.key_relationship = model_doc.get("key_relationship", "")
            ctx.historical_example = model_doc.get("historical_example", "")
            ctx.parameters_monitored = model_doc.get("parameters_monitored", [])
            if not ctx.model_algorithm:
                ctx.model_algorithm = model_doc.get("model_algorithm", "")
            if not subsystems:
                subsystems = [model_doc.get("subsystem")] if model_doc.get("subsystem") else []

        if checking:
            ctx.checking_steps = checking.get("when_alarm_fires", [])

        if root:
            ctx.common_causes = root.get("causes", [])
            ctx.risk_if_ignored = root.get("risk_if_ignored", "")
            ctx.preventive_maintenance = root.get("preventive_maintenance", [])

        # 6. Relevant MSIL standards (filtered by use-case + subsystem)
        ctx.standards = self._standards_for(usecase_id, subsystems)

        # 7. Augmaint masters: Equipment / Parameter (display names) / Threshold / Life Cycle
        try:
            import masters_context as mc
            m = mc.for_alarm(ctx.equipment_id or machine_id, usecase_id, subsystems)
            if m.get("equipment") and not ctx.machine_info:
                e = m["equipment"]
                ctx.machine_info = (f"{e.get('equipment_name', '')}: {e.get('equipment_description', '')}").strip(": ")
            ctx.masters_section = mc.to_prompt_section(m)
            ctx.masters_used = {"equipment": int(bool(m.get("equipment"))),
                                "parameters": len(m.get("parameters") or []),
                                "thresholds": len(m.get("thresholds") or []),
                                "lifecycle": len(m.get("lifecycle") or [])}
        except Exception as e:  # never break the RCA because of masters
            logger.warning("Masters context unavailable for %s: %s", machine_id, e)

        if not ctx.has_structured_kb:
            logger.info("No structured KB for use-case %s - degraded context", usecase_id)
            ctx.kb_source = "none"

        self._cache[cache_key] = ctx
        return ctx


# ─────────────────────────────────────────────────────────────────────────────
# Module-level singleton + backward-compatible helper functions
# ─────────────────────────────────────────────────────────────────────────────
_MANIFEST_SINGLETON: Optional[KBManifest] = None


def get_manifest() -> KBManifest:
    global _MANIFEST_SINGLETON
    if _MANIFEST_SINGLETON is None:
        _MANIFEST_SINGLETON = KBManifest()
    return _MANIFEST_SINGLETON


def get_alarm_acronym(alarm_string: str) -> str:
    """
    Map a raw alarm string to a use-case acronym.
    Prefers the manifest; falls back to the hardcoded map.
    """
    key = " ".join(str(alarm_string).split()).lower()

    # Try the manifest first: exact alarmname, code / alias, then the longest display name
    # contained in the alarm text. (The old 'key in display_name' test is gone: short texts
    # such as 'door' would otherwise be classified as an analytical use case.)
    man = get_manifest()
    if man.available:
        exact = man.usecase_by_alarm_name(key)
        if exact:
            return exact
        if key.upper() in man.usecases() or key.upper() in _LEGACY_CODES:
            return man.resolve_code(key.upper())
        for uid, u in man.usecases().items():
            if key.upper() in [str(a).upper() for a in (u.get("aliases") or [])]:
                return uid
        best, best_len = None, 0
        for uid, u in man.usecases().items():
            dn = " ".join(str(u.get("display_name", "")).split()).lower()
            if dn and dn in key and len(dn) > best_len:
                best, best_len = uid, len(dn)
        if best:
            return best

    # Fallback map (only 'known phrase contained in the alarm text'; see note above)
    for map_key, acronym in _FALLBACK_ACRONYM_MAP.items():
        if map_key in key:
            return acronym

    words = key.replace("_", " ").replace("-", " ").split()
    return "".join(w[0].upper() for w in words if w)[:6] or "UNK"


def get_alarm_display_name(alarm_raw: str) -> str:
    acronym = get_alarm_acronym(alarm_raw)
    man = get_manifest()
    if man.available:
        meta = man.usecase_meta(acronym)
        if meta.get("display_name"):
            return meta["display_name"]
    return _FALLBACK_DISPLAY_MAP.get(acronym, str(alarm_raw).strip())


def get_alarm_pdf(alarm_raw: str) -> Optional[str]:
    """
    Backward-compat shim. The old system returned a PDF filename; the new KB
    is folder-based, so we return the use-case KB source path (or None).
    """
    acronym = get_alarm_acronym(alarm_raw)
    man = get_manifest()
    if man.available:
        meta = man.usecase_meta(acronym)
        if meta.get("has_kb"):
            return f"{acronym}/model_doc.yaml"
    return None
