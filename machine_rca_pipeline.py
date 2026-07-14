"""
machine_rca_pipeline.py
=======================
AugMaint RCA pipeline — AWS Bedrock Claude (split-credential architecture).

  ACCOUNT A creds  →  S3Client  (reads telemetry + anomaly images)
  ACCOUNT B creds  →  BedrockVisionRCA  (runs Claude inference)

.env keys used
──────────────
  ACCOUNT_A_ACCESS_KEY_ID / ACCOUNT_A_SECRET_ACCESS_KEY / ACCOUNT_A_SESSION_TOKEN
  ACCOUNT_B_ACCESS_KEY_ID / ACCOUNT_B_SECRET_ACCESS_KEY
  BEDROCK_MODEL_ID   (default: apac.anthropic.claude-3-5-sonnet-20240620-v1:0)
  AWS_DEFAULT_REGION (default: ap-south-1)
"""

import os
import io
import re
import sys
import json
import logging
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import boto3
from botocore.exceptions import ClientError
import pandas as pd
import matplotlib.pyplot as plt
import matplotlib.gridspec as gridspec
from PIL import Image
from dotenv import load_dotenv

load_dotenv(override=True)

# ──────────────────────────────────────────────────────────────────────────────
# Logging
# ──────────────────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("RCA_Pipeline")


# ──────────────────────────────────────────────────────────────────────────────
# Configuration
# ──────────────────────────────────────────────────────────────────────────────
class Config:
    # ── Shared region ──────────────────────────────────────────────────────────
    AWS_REGION = os.getenv("AWS_DEFAULT_REGION", "ap-south-1")

    # ── Account A — Production S3 (telemetry + anomaly images) ────────────────
    ACC_A_KEY    = os.getenv("ACCOUNT_A_ACCESS_KEY_ID")
    ACC_A_SECRET = os.getenv("ACCOUNT_A_SECRET_ACCESS_KEY")
    ACC_A_TOKEN  = os.getenv("ACCOUNT_A_SESSION_TOKEN")

    # ── Account B — Sandbox Bedrock (Claude inference) ─────────────────────────
    ACC_B_KEY    = os.getenv("ACCOUNT_B_ACCESS_KEY_ID")
    ACC_B_SECRET = os.getenv("ACCOUNT_B_SECRET_ACCESS_KEY")
    ACC_B_TOKEN  = None  # permanent IAM user — no session token needed

    # ── Bedrock model & inference knobs ────────────────────────────────────────
    BEDROCK_MODEL_ID = os.getenv(
        "BEDROCK_MODEL_ID",
        "apac.anthropic.claude-3-5-sonnet-20240620-v1:0",
    )
    MODELS_POOL = {
        "Claude 3.5 Sonnet (default)": "apac.anthropic.claude-3-5-sonnet-20240620-v1:0",
        "Claude 3 Haiku (fast)":       "apac.anthropic.claude-3-haiku-20240307-v1:0",
        "Claude 3 Opus (deep)":        "apac.anthropic.claude-3-opus-20240229-v1:0",
    }
    TEMPERATURE  = 0.2
    MAX_TOKENS   = 1500

    # ── S3 Bucket A — Alarm reports / telemetry ────────────────────────────────
    BUCKET_A             = os.getenv("BUCKET_A", "de-iot-prod-s3-augmaint-kepware-augmaint")
    ALARM_REPORTS_PREFIX = "Reports/ModuleAlarms/gurgaon/"
    SENSOR_DATA_PREFIX   = "JCH/JCH_220/Alarm"

    # ── S3 Bucket B — Anomaly images ───────────────────────────────────────────
    BUCKET_B       = os.getenv("BUCKET_B", "de-iot-prod-s3-augmaint-anomaly-data")
    ANOMALY_PREFIX = "anomaly/"

    # ── Pipeline defaults ──────────────────────────────────────────────────────
    TOP_N_MACHINES = 4
    OUTPUT_DIR     = Path("./rca_output")
    FIGURE_DPI     = 150


# ──────────────────────────────────────────────────────────────────────────────
# Alarm display-name + acronym maps
# ──────────────────────────────────────────────────────────────────────────────
ALARM_ACRONYM_MAP: dict[str, str] = {
    "atc gearbox monitoring alarm":    "AGM",
    "gearbox":                         "AGM",
    "spindle alignment":               "SAM",
    "spindle health monitoring alarm": "SHM",
    "spindle insulation alarm":        "SIA",
    "washing axis health alarm":       "WAH",
    "gantry health monitoring":        "GHM",
    "axis health":                     "AHM",
    "analytical":                      "ANALYTICAL",
}

ALARM_DISPLAY_MAP: dict[str, str] = {
    "AGM":        "ATC Gearbox Monitoring Alarm",
    "SAM":        "Spindle Alignment",
    "SHM":        "Spindle Health Monitoring Alarm",
    "SIA":        "Spindle Insulation Alarm",
    "WAH":        "Washing Axis Health Alarm",
    "GHM":        "Gantry Health Monitoring",
    "AHM":        "Axis Health Monitoring",
    "ANALYTICAL": "ANALYTICAL",
}

ALARM_PDF_MAP: dict[str, str] = {
    "AGM": "Gearbox_Monitoring.pdf",
    "SAM": "Spindle_Alignment_KB.pdf",
    "SHM": "SHM.pdf",
    "SIA": "SHM.pdf",
    "WAH": "AHM.pdf",
    "GHM": "Gantry_Health_Monitoring.pdf",
    "AHM": "AHM.pdf",
}


def get_alarm_acronym(alarm_string: str) -> str:
    key = str(alarm_string).strip().lower()
    for map_key, acronym in ALARM_ACRONYM_MAP.items():
        if map_key in key or key in map_key:
            return acronym
    words = key.replace("_", " ").replace("-", " ").split()
    return "".join(w[0].upper() for w in words if w)[:6] or "UNK"


def get_alarm_display_name(alarm_raw: str) -> str:
    acronym = get_alarm_acronym(alarm_raw)
    return ALARM_DISPLAY_MAP.get(acronym, str(alarm_raw).strip())


def get_alarm_pdf(alarm_raw: str) -> Optional[str]:
    acronym = get_alarm_acronym(alarm_raw)
    return ALARM_PDF_MAP.get(acronym)


# ──────────────────────────────────────────────────────────────────────────────
# Knowledge-Base PDF Loader  (embedded fallback content — up to Common Root Causes)
# ──────────────────────────────────f────────────────────────────────────────────
class KnowledgeBasePDFLoader:
    """
    Tries to read from ./kb/<pdf> on disk first.
    Falls back to rich embedded content (trimmed to COMMON ROOT CAUSES section).
    """

    KB_DIR = Path("./kb")

    _FALLBACK_CONTENT: dict[str, str] = {

        "Gantry_Health_Monitoring.pdf": (
            "GANTRY HEALTH MONITORING (GHM) — DIAGNOSTIC GUIDE\n\n"
            "System: ML-Based Anomaly Detection for CNC Gantry Traverse Axis Motor\n"
            "Algorithm: Isolation Forest (unsupervised anomaly detection)\n\n"
            "KEY PARAMETERS MONITORED:\n"
            "- Absolute Position of Axis (AbsPos)\n"
            "- Pulse Coder Temperature\n"
            "- Servo Current\n"
            "- Servo Load\n"
            "- Servo Speed\n\n"
            "ANOMALY DETECTION LOGIC:\n"
            "- Model flags anomaly if daily outlier % > 1.5%\n"
            "- Scatter plot: Servo Load vs AbsPosition (red = anomaly, blue = normal)\n"
            "- Warning threshold: 1.5% of daily readings classified as anomalous\n\n"
            "COMMON ROOT CAUSES:\n"
            "1. Erratic motion / servo faults — check servo drive parameters, encoder feedback\n"
            "2. Temperature-induced drift — inspect cooling system, check pulse coder temps\n"
            "3. Mechanical binding — inspect ball screw, linear guides for contamination\n"
            "4. Servo load spikes — check counterbalance, lubrication on traverse axis\n"
        ),

        "SHM.pdf": (
            "SPINDLE HEALTH MONITORING (SHM) — DIAGNOSTIC GUIDE\n\n"
            "System: ML-Based Spindle Health Monitoring for CNC Machines\n"
            "Algorithm: LightGBM Regressor (predicts Spindle Load; alarm if deviation >35-40%)\n\n"
            "KEY PARAMETERS MONITORED:\n"
            "- SpindleLoad_0 (primary target)\n"
            "- SpindleSpeed_0\n"
            "- SpindleTemp_0\n"
            "- ServoCurrent_0, ServoCurrent_1, ServoCurrent_2\n"
            "- ServoError_0, ServoError_1, ServoError_2\n"
            "- DaysSinceLastRepair\n\n"
            "ANOMALY DETECTION LOGIC:\n"
            "- Model predicts expected SpindleLoad; alarm triggered if deviation > 35-40%\n"
            "- Time-series chart: Actual vs Predicted Spindle Load plotted continuously\n"
            "- High deviation for several hours = analytical alarm generated\n\n"
            "COMMON ROOT CAUSES:\n"
            "1. Bearing wear — spindle load rises abnormally between auto cycles\n"
            "2. Inadequate lubrication — causes increased friction, higher current draw\n"
            "3. Tool holder contamination — improper clamping causes load irregularity\n"
            "4. Thermal runaway — cooling failure causes temperature-related load drift\n"
            "5. Tight bearing (rear side) — direct cause of extended downtime\n"
        ),

        "AHM.pdf": (
            "AXIS HEALTH MONITORING (AHM) — DIAGNOSTIC GUIDE\n\n"
            "System: ML-Based Servo Axis Health Monitoring for CNC Machines\n"
            "Algorithm: XGBoost Linear Regressor (predicts ServoLoad_mean; R² = 0.950)\n\n"
            "KEY PARAMETERS MONITORED:\n"
            "- ServoLoad_0 (primary target — mean, max, variance)\n"
            "- ServoCurrentPer_0 (strongest predictor)\n"
            "- ServoSpeed_0\n"
            "- PulseCoderTemp_0\n"
            "- ServoTemp_0\n"
            "- ServoLeakResistData_0 (electrical insulation health)\n"
            "- SpindleLoad_0, SpindleTemp_0\n\n"
            "ANOMALY DETECTION LOGIC:\n"
            "- Model predicts expected ServoLoad_mean; alarm if error outside ±0.5 range\n"
            "- ServoLeakResistData = 0 → immediate insulation fault flag\n\n"
            "COMMON ROOT CAUSES:\n"
            "1. Ball screw wear — increased servo current and load at specific positions\n"
            "2. Guide rail contamination — coolant/chip ingress causes mechanical binding\n"
            "3. Motor winding degradation — ServoLeakResistData drops toward 0\n"
            "4. Bearing degradation — high ServoCurrentPer spikes > 25% of max\n"
            "5. Mechanical misalignment — heteroscedastic load pattern in speed plot\n"
        ),

        "Gearbox_Monitoring.pdf": (
            "ATC GEARBOX MONITORING (AGM) — DIAGNOSTIC GUIDE\n\n"
            "System: Predictive Health Monitoring of ATC Gearbox in CNC Machines\n"
            "Algorithm: Polynomial Regression (degree=12) on ServoLoad vs AbsPos\n\n"
            "KEY PARAMETERS MONITORED:\n"
            "- ServoLoad_4 (ATC axis servo load — primary signal)\n"
            "- AbsPos_4 (ATC arm absolute angular position 0°–360°)\n"
            "- Servo current and speed of ATC axis\n\n"
            "ATC OPERATIONAL ZONES:\n"
            "Zone 1 (0–55°):    High speed, free movement — LOW load expected\n"
            "Zone 2 (55–95°):   Medium speed, TOOL REMOVAL — high load zone\n"
            "Zone 3 (95–250°):  High speed, free traverse — LOW load expected\n"
            "Zone 4 (250–303°): Medium speed, TOOL INSERTION — high load zone\n"
            "Zone 5 (303–360°): High speed, return to home — LOW load expected\n\n"
            "ANOMALY DETECTION LOGIC:\n"
            "- Alarm triggered when zone-wise deviation > ±25% from healthy baseline curve\n"
            "- 25% threshold validated against wear studies: >25% = irreversible gear damage\n"
            "- Zone 4 and Zone 2 deviations are most critical (tool engagement phases)\n"
            "- Red scatter points on plot = anomalous load events per cycle\n\n"
            "COMMON ROOT CAUSES (from deviation zone analysis):\n"
            "1. Zone 2/4 high deviation — tool engagement wear, gripper spring fatigue\n"
            "2. Zone 1/3/5 high deviation — cam mechanism wear, backlash in ATC drive\n"
            "3. Suppressed load curve — tool holder contamination, grip force reduction\n"
            "4. Load amplification at specific angles — gear tooth wear, misalignment\n"
            "5. Consistent deviation across all zones — gearbox oil degradation\n"
        ),
    }

    def __init__(self):
        self._cache: dict[str, str] = {}

    def load(self, alarm_raw: str) -> str:
        pdf_name = get_alarm_pdf(alarm_raw)
        if not pdf_name:
            return ""
        if pdf_name in self._cache:
            return self._cache[pdf_name]

        # 1. Try local ./kb/ directory
        pdf_path = self.KB_DIR / pdf_name
        if pdf_path.exists():
            try:
                text = self._extract_pdf(pdf_path)
                self._cache[pdf_name] = text
                return text
            except Exception as e:
                logger.warning("PDF read failed (%s): %s — using embedded fallback", pdf_name, e)

        # 2. Embedded fallback
        text = self._FALLBACK_CONTENT.get(pdf_name, "")
        if text:
            logger.info("Using embedded KB for %s", pdf_name)
        else:
            logger.warning("No KB content for %s", pdf_name)
        self._cache[pdf_name] = text
        return text

    @staticmethod
    def _extract_pdf(path: Path) -> str:
        try:
            import pdfplumber  # type: ignore
            parts = []
            with pdfplumber.open(str(path)) as pdf:
                for page in pdf.pages:
                    t = page.extract_text()
                    if t:
                        parts.append(t)
            return "\n".join(parts)[:8000]
        except ImportError:
            pass
        try:
            import PyPDF2  # type: ignore
            with open(path, "rb") as fh:
                reader = PyPDF2.PdfReader(fh)
                return "\n".join(p.extract_text() or "" for p in reader.pages)[:8000]
        except ImportError:
            pass
        raise RuntimeError("No PDF library available (pdfplumber / PyPDF2)")


# ──────────────────────────────────────────────────────────────────────────────
# Timestamp helpers
# ──────────────────────────────────────────────────────────────────────────────
def sanitize_timestamp_for_filename(ts_value) -> str:
    if isinstance(ts_value, pd.Timestamp):
        raw = ts_value.strftime("%Y-%m-%d %H:%M:%S.%f")
    elif isinstance(ts_value, datetime):
        raw = ts_value.strftime("%Y-%m-%d %H:%M:%S.%f")
    else:
        raw = str(ts_value).strip()
    return raw.strip().replace("T", "_").replace(" ", "_").replace(":", "-")


def build_anomaly_png_key(alarm_acronym: str, machine_id: str, raw_timestamp_value) -> str:
    sanitized_ts  = sanitize_timestamp_for_filename(raw_timestamp_value)
    clean_machine = machine_id.replace("JCH/", "").replace("/", "_").strip("_")
    filename      = f"{alarm_acronym}_{clean_machine}_{sanitized_ts}.png"
    logger.info("Deterministic PNG key built: %s", filename)
    return filename


# ──────────────────────────────────────────────────────────────────────────────
# S3 Client  (uses Account A credentials)
# ──────────────────────────────────────────────────────────────────────────────
class S3Client:

    def __init__(self, cfg: Config):
        kwargs = dict(region_name=cfg.AWS_REGION)
        if cfg.ACC_A_KEY:
            kwargs["aws_access_key_id"]     = cfg.ACC_A_KEY
            kwargs["aws_secret_access_key"] = cfg.ACC_A_SECRET
            logger.info("S3 client: using ACCOUNT_A credentials")
        else:
            logger.warning("S3 client: ACCOUNT_A creds not set — using default chain")
        if cfg.ACC_A_TOKEN:
            kwargs["aws_session_token"] = cfg.ACC_A_TOKEN
        self.s3 = boto3.client("s3", **kwargs)
        logger.info("S3 client ready (region=%s)", cfg.AWS_REGION)

    def list_objects(self, bucket: str, prefix: str) -> list[dict]:
        results: list[dict] = []
        paginator = self.s3.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            results.extend(page.get("Contents", []))
        return results

    def read_excel(self, bucket: str, key: str, **kw) -> pd.DataFrame:
        try:
            raw = self.s3.get_object(Bucket=bucket, Key=key)["Body"].read()
            return pd.read_excel(io.BytesIO(raw), engine="openpyxl", **kw)
        except Exception as e:
            raise RuntimeError(f"Cannot read Excel from S3: {key}") from e

    def read_csv(self, bucket: str, key: str, **kw) -> pd.DataFrame:
        try:
            raw = self.s3.get_object(Bucket=bucket, Key=key)["Body"].read()
            return pd.read_csv(io.BytesIO(raw), **kw)
        except Exception as e:
            raise RuntimeError(f"Cannot read CSV from S3: {key}") from e

    def read_bytes(self, bucket: str, key: str) -> bytes:
        return self.s3.get_object(Bucket=bucket, Key=key)["Body"].read()

    def key_exists(self, bucket: str, key: str) -> bool:
        try:
            self.s3.head_object(Bucket=bucket, Key=key)
            return True
        except Exception:
            return False


# ──────────────────────────────────────────────────────────────────────────────
# Step 1 — Pareto Analyzer
# ──────────────────────────────────────────────────────────────────────────────
class ParetoAnalyzer:

    MACHINE_COLS = ["machine_id", "machineid", "asset", "asset_id", "machine",
                    "tag", "source", "device", "unit", "assetid"]
    TIME_COLS    = ["timestamp", "datetime", "time", "date", "alarm_time",
                    "eventtime", "event_time", "created_at", "logged_at"]
    ERROR_COLS   = ["error_code", "error", "alarm_code", "alarm", "fault",
                    "fault_code", "naration", "narration", "description",
                    "message", "remarks", "status", "tag_name"]
    PLANT_COLS   = ["plant", "plant_id", "plant_code", "location", "site",
                    "facility", "area", "zone", "plantid"]

    def __init__(self, s3: S3Client, cfg: Config, target_date: str, target_plant: str):
        self.s3            = s3
        self.cfg           = cfg
        self.target_date   = pd.Timestamp(target_date).normalize()
        self.target_plant  = target_plant.strip()

        # Populated by run() — tells the caller whether the requested date
        # actually had data, or whether we had to fall back to the nearest
        # available date.
        self.resolved_date = self.target_date
        self.date_fallback = False

    def _norm(self, df: pd.DataFrame) -> pd.DataFrame:
        df.columns = [str(c).strip().lower().replace(" ", "_") for c in df.columns]
        return df

    def _find(self, df: pd.DataFrame, candidates: list[str]) -> Optional[str]:
        for c in candidates:
            if c in df.columns:
                return c
        for cand in candidates:
            for col in df.columns:
                if cand in col or col in cand:
                    return col
        return None

    def _machine_from_key(self, key: str) -> str:
        parts = key.replace("\\", "/").split("/")
        for part in reversed(parts[:-1]):
            if part and part.lower() not in ("gurgaon", "modulealarms", "reports", ""):
                return part
        return "Unknown"

    def run(self) -> tuple[pd.DataFrame, pd.DataFrame, pd.Series]:
        objects   = self.s3.list_objects(self.cfg.BUCKET_A, self.cfg.ALARM_REPORTS_PREFIX)
        xlsx_keys = [o["Key"] for o in objects if o["Key"].lower().endswith(".xlsx")]

        if not xlsx_keys:
            raise FileNotFoundError(
                f"No Alarm XLSX files found under "
                f"s3://{self.cfg.BUCKET_A}/{self.cfg.ALARM_REPORTS_PREFIX}"
            )

        logger.info("Alarm XLSX files found: %d", len(xlsx_keys))
        frames: list[pd.DataFrame] = []

        for key in xlsx_keys:
            try:
                df = self._norm(self.s3.read_excel(self.cfg.BUCKET_A, key))

                m = self._find(df, self.MACHINE_COLS)
                if m is None:
                    df["machine_id"] = self._machine_from_key(key)
                elif m != "machine_id":
                    df.rename(columns={m: "machine_id"}, inplace=True)

                t = self._find(df, self.TIME_COLS)
                if t and t != "timestamp":
                    df.rename(columns={t: "timestamp"}, inplace=True)
                    t = "timestamp"
                if t:
                    df["timestamp"]       = pd.to_datetime(df["timestamp"], errors="coerce")
                    df["normalized_date"] = df["timestamp"].dt.normalize()
                else:
                    df["normalized_date"] = pd.NaT
                    df["timestamp"]       = pd.NaT

                e = self._find(df, self.ERROR_COLS)
                if e and e != "error_code":
                    df.rename(columns={e: "error_code"}, inplace=True)
                if "error_code" not in df.columns:
                    df["error_code"] = "UNSPECIFIED"

                df["alarm_display"] = df["error_code"].apply(get_alarm_display_name)
                df["_source_key"]   = key
                frames.append(df)
            except Exception as exc:
                logger.warning("Skipping file %s: %s", key, exc)

        raw = pd.concat(frames, ignore_index=True)

        # ── Filter to the exact requested day ────────────────────────────────
        # NOTE: this analyzer is intentionally single-day only. Multi-day
        # ranges are handled one day at a time by
        # MachineDiagnosticsPipeline.run_range(), which calls this same run()
        # once per calendar day. An earlier version of this class tried to
        # merge an entire date range into one combined Pareto count here —
        # that silently masked per-day variation (e.g. a 9-day range would
        # always surface whichever single machine had the most alarms summed
        # across ALL those days, instead of showing which machine was the
        # top offender on each individual day). Keeping this strictly
        # single-day, and letting run_range() do the looping, is what makes
        # the day-by-day results actually vary the way they should.
        date_filtered = raw[raw["normalized_date"] == self.target_date]

        if not date_filtered.empty:
            raw = date_filtered
            self.resolved_date = self.target_date
            self.date_fallback = False
            logger.info("Matched exact date: %s", self.target_date.date())
        else:
            valid_dates = raw["normalized_date"].dropna()
            if valid_dates.empty:
                raise FileNotFoundError(
                    "No alarm records with a readable timestamp were found in any "
                    "source file — cannot determine which date to show."
                )

            # BUG FIX: this used to always jump to `valid_dates.max()` — i.e.
            # the single latest date anywhere in the whole dataset — no
            # matter how far that was from the date actually requested. That
            # made every "missing" date silently resolve to the exact same
            # fallback day, which looked like the date filter was broken.
            #
            # Correct behaviour: pick whichever available date sits closest
            # (by absolute distance) to the date that was actually requested.
            unique_dates = pd.Series(valid_dates.unique())
            nearest_date = unique_dates.iloc[(unique_dates - self.target_date).abs().argsort().iloc[0]]

            raw = raw[raw["normalized_date"] == nearest_date]
            self.resolved_date = nearest_date
            self.date_fallback = True
            self.target_date   = nearest_date
            logger.warning("No alarm data for requested date — nearest available date: %s",
                            nearest_date.date())

        raw["machine_id"] = raw["machine_id"].astype(str).str.strip()
        raw = raw[raw["machine_id"].str.lower() != "nan"]
        raw["error_code"] = raw["error_code"].astype(str).str.strip()

        counts = (
            raw.groupby(["machine_id", "error_code", "alarm_display"])
               .size()
               .reset_index(name="alarm_count")
               .sort_values("alarm_count", ascending=False)
               .reset_index(drop=True)
        )

        if counts.empty:
            counts = pd.DataFrame([{
                "machine_id":    "JCH_100A",
                "error_code":    "ATC GEARBOX MONITORING ALARM",
                "alarm_display": "ATC Gearbox Monitoring Alarm",
                "alarm_count":   1,
            }])

        top_n_counts = counts.head(self.cfg.TOP_N_MACHINES).reset_index(drop=True)
        top_row      = counts.iloc[0].copy()

        peak_mask = (
            (raw["machine_id"] == top_row["machine_id"]) &
            (raw["error_code"] == top_row["error_code"])
        )
        peak_rows = raw[peak_mask].copy()

        if "timestamp" in peak_rows.columns and not peak_rows.empty:
            peak_rows = peak_rows.dropna(subset=["timestamp"]).sort_values("timestamp", ascending=False)
            top_row["timestamp"]     = peak_rows["timestamp"].iloc[0] if not peak_rows.empty else pd.Timestamp(self.resolved_date)
            top_row["raw_timestamp"] = peak_rows["timestamp"].iloc[0] if not peak_rows.empty else None
        else:
            top_row["timestamp"]     = pd.Timestamp(self.resolved_date)
            top_row["raw_timestamp"] = None

        return top_n_counts, raw, top_row


# ──────────────────────────────────────────────────────────────────────────────
# Step 2 — Anomaly Image Fetcher
# ──────────────────────────────────────────────────────────────────────────────
class AnomalyImageFetcher:

    def __init__(self, s3: S3Client, cfg: Config):
        self.s3  = s3
        self.cfg = cfg

    @staticmethod
    def _ts_from_filename(name: str) -> Optional[datetime]:
        m = re.search(r"_(\d{4}-\d{2}-\d{2})_(\d{2}-\d{2}-\d{2}(?:\.\d+)?)", name)
        if not m:
            return None
        date_s, time_s = m.group(1), m.group(2).replace("-", ":")
        for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.strptime(f"{date_s} {time_s}", fmt)
            except ValueError:
                continue
        return None

    def fetch(self, machine_id: str, alarm_type: str,
              raw_timestamp_value, alarm_ts: datetime,
              tolerance_minutes: int = 60) -> tuple[Image.Image, str]:

        acronym     = get_alarm_acronym(alarm_type)
        exact_fname = build_anomaly_png_key(acronym, machine_id, raw_timestamp_value)
        exact_key   = f"{self.cfg.ANOMALY_PREFIX}{exact_fname}"

        logger.info("Attempting direct key lookup: s3://%s/%s", self.cfg.BUCKET_B, exact_key)
        if self.s3.key_exists(self.cfg.BUCKET_B, exact_key):
            raw   = self.s3.read_bytes(self.cfg.BUCKET_B, exact_key)
            image = Image.open(io.BytesIO(raw)).convert("RGB")
            return image, exact_key

        logger.info("Exact key not found — proximity scan…")
        machine_tag = machine_id.replace("JCH/", "").replace("/", "_").strip("_").lower()

        def _machine_matches(filename: str) -> bool:
            """
            Require the FULL machine tag to appear in the filename as a
            distinct token (bounded by non-alphanumeric chars or string
            edges) — NOT a bare substring. This prevents e.g. 'JCH_90B'
            from matching a file that actually belongs to 'LCH_90B' just
            because both end in '90b'.
            """
            pattern = r'(?<![a-z0-9])' + re.escape(machine_tag) + r'(?![a-z0-9])'
            if re.search(pattern, filename):
                return True
            compact = machine_tag.replace("_", "")
            pattern_compact = r'(?<![a-z0-9])' + re.escape(compact) + r'(?![a-z0-9])'
            return bool(re.search(pattern_compact, filename.replace("_", "")))

        date_prefix = f"{self.cfg.ANOMALY_PREFIX}{alarm_ts.strftime('%Y-%m-%d')}"
        objects     = self.s3.list_objects(self.cfg.BUCKET_B, date_prefix)
        if not objects:
            objects = self.s3.list_objects(self.cfg.BUCKET_B, self.cfg.ANOMALY_PREFIX)

        candidates = []
        for obj in objects:
            key      = obj["Key"]
            filename = key.split("/")[-1].lower()
            if not _machine_matches(filename):
                continue
            img_ts = self._ts_from_filename(filename)
            if img_ts is None:
                continue
            delta = abs((img_ts - alarm_ts).total_seconds())
            candidates.append((delta, key, img_ts))

        if not candidates:
            for obj in objects:
                key      = obj["Key"]
                filename = key.split("/")[-1].lower()
                if _machine_matches(filename) and filename.endswith(".png"):
                    raw   = self.s3.read_bytes(self.cfg.BUCKET_B, key)
                    image = Image.open(io.BytesIO(raw)).convert("RGB")
                    return image, key
            logger.warning("No image found — creating synthetic canvas.")
            return Image.new("RGB", (800, 600), color=(30, 41, 59)), "Synthetic_Placeholder.png"

        candidates.sort(key=lambda x: x[0])
        _, best_key, _ = candidates[0]
        raw   = self.s3.read_bytes(self.cfg.BUCKET_B, best_key)
        image = Image.open(io.BytesIO(raw)).convert("RGB")
        return image, best_key


# ──────────────────────────────────────────────────────────────────────────────
# Step 3 — Diagnostic Dashboard
# ──────────────────────────────────────────────────────────────────────────────
class DiagnosticDashboard:

    PALETTE = ["#ef4444", "#f97316", "#0ea5e9", "#4ade80", "#c084fc"]

    def __init__(self, cfg: Config):
        self.cfg = cfg
        cfg.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    def render(self, machine_id: str, alarm_ts: datetime,
               anomaly_image: Image.Image, top_counts: pd.DataFrame) -> Path:

        fig  = plt.figure(figsize=(18, 7), facecolor="#0f172a")
        outer = plt.GridSpec(1, 2, figure=fig, wspace=0.08,
                             left=0.03, right=0.97, top=0.90, bottom=0.12)

        ax_img = fig.add_subplot(outer[0])
        ax_img.imshow(anomaly_image, aspect="auto")
        ax_img.axis("off")
        ax_img.set_title(
            f"Anomaly Plot — {machine_id}  [{alarm_ts.strftime('%Y-%m-%d %H:%M')}]",
            color="#94a3b8", fontsize=10, pad=8,
        )

        ax_pareto = fig.add_subplot(outer[1])
        ax_pareto.set_facecolor("#1e293b")
        label_col = "alarm_display" if "alarm_display" in top_counts.columns else "error_code"
        labels = [
            f"{r['machine_id']}\n{str(r[label_col])[:14]}"
            for _, r in top_counts.iterrows()
        ]
        colors = self.PALETTE[:len(top_counts)]
        bars   = ax_pareto.bar(range(len(top_counts)), top_counts["alarm_count"],
                               color=colors, edgecolor="#334155", linewidth=0.8)
        for bar, val in zip(bars, top_counts["alarm_count"]):
            ax_pareto.text(
                bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.3,
                str(int(val)), ha="center", va="bottom",
                color="#f8fafc", fontsize=9, fontweight="bold",
            )
        ax_pareto.set_xticks(range(len(top_counts)))
        ax_pareto.set_xticklabels(labels, color="#64748b", fontsize=8)
        ax_pareto.set_xlabel("Machine + Alarm Type", color="#64748b", fontsize=9)
        ax_pareto.set_ylabel("Alarm Count",          color="#64748b", fontsize=9)
        ax_pareto.set_title("Alarm Frequency Pareto", color="#94a3b8", fontsize=10)
        ax_pareto.tick_params(colors="#64748b")
        for spine in ax_pareto.spines.values():
            spine.set_color("#334155")

        out = self.cfg.OUTPUT_DIR / f"rca_{machine_id}_{alarm_ts.strftime('%Y%m%d_%H%M%S')}.png"
        fig.savefig(out, dpi=self.cfg.FIGURE_DPI, bbox_inches="tight",
                    facecolor=fig.get_facecolor())
        plt.close(fig)
        return out


# ──────────────────────────────────────────────────────────────────────────────
# Step 4 — Bedrock Vision RCA  (Account B credentials)
# ──────────────────────────────────────────────────────────────────────────────
class BedrockVisionRCA:
    """
    Sends anomaly image + KB text to AWS Bedrock Claude and returns a structured RCA dict.
    Accepts optional runtime overrides for model_id, temperature, max_tokens.
    """

    SYSTEM_PROMPT = (
        "You are an expert industrial maintenance engineer specializing in "
        "CNC machining centers at a high-volume manufacturing plant in Gurgaon, India. "
        "Your task is to perform a comprehensive Root Cause Analysis (RCA) on machine anomalies.\n\n"
        "You will be provided with an anomaly image, historical Knowledge Base (KB) text. "
        "Analyze these inputs to generate a complete diagnostic paragraph.\n\n"
        "FOCUS AREAS:\n"
        "1. State Explanation: Assess the machine's complete operational state, factoring in its specific shop floor context and current metadata parameters.\n"
        "2. Alarm Curation: Detail exactly how and why the current alarm was generated. Evaluate the sensor data, threshold breaches, and sequence of events that curated this alert.\n"
        "3. Root Cause Diagnosis: Cross-reference the visual evidence from the anomaly image with the KB text and metadata to determine exactly what is mechanically or electrically failing.\n\n"
        "OUTPUT FORMAT:\n"
        "You must return ONLY a valid, raw JSON object matching the exact structure below. "
        "Do not include markdown fences (e.g., ```json), backticks, or any conversational text. "
        "{\n"
        '  "shop_context": "Briefly explain the machine environment and operational phase.",\n'
        '  "state_explanation": "Extensive summary of the current machine state, specific zone anomalies, and telemetry data deviations. (Minimum 4-5 sentences)",\n'
        '  "alarm_curation_analysis": "Thorough breakdown of the algorithmic or physical triggers that curated the specific alarm, including severity justification. (Minimum 4-5 sentences)",\n'
        '  "identified_root_cause": "The exact mechanical, electrical, or software failure. Explain the physics of the failure, why it happened now, and how the visual/textual evidence proves this conclusion. This MUST be a deep, analytical paragraph of at least 4 to 5 lines.",\n'
        '  "immediate_remediation": ["step 1", "step 2"]\n'
        "}"
    )

    def __init__(self, cfg: Config):
        self.cfg = cfg
        session = boto3.Session(
            aws_access_key_id     = cfg.ACC_B_KEY,
            aws_secret_access_key = cfg.ACC_B_SECRET,
            aws_session_token     = None,
            region_name           = cfg.AWS_REGION,
        )
        self.client    = session.client("bedrock-runtime")
        self.model_id  = cfg.BEDROCK_MODEL_ID
        self.kb_loader = KnowledgeBasePDFLoader()
        logger.info("Bedrock RCA client ready (model=%s, region=%s, key=%s)",
                    self.model_id, cfg.AWS_REGION, (cfg.ACC_B_KEY or "")[:8])

    def _image_to_bytes(self, image: Image.Image) -> bytes:
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        return buf.getvalue()

    def _build_prompt(self, machine_id, alarm_ts, error_code,
                      alarm_count, plant, date, kb_text) -> str:
        alarm_display = get_alarm_display_name(error_code)
        parts = [
            f"Machine: {machine_id}  |  Plant: {plant}  |  Date: {date}",
            f"Alarm: {alarm_display} (raw: {error_code})  |  Count: {alarm_count}",
            "",
        ]
        if kb_text:
            parts += [
                "--- KNOWLEDGE BASE EXCERPT ---",
                kb_text[:6000],
                "--- END KB ---",
                "",
            ]
        parts += [
            "Analyse the anomaly scatter image above and return ONLY a valid JSON object "
            "with these exact keys:",
            "  root_cause_summary   (string — 2-3 sentences referencing image + KB)",
            "  failure_mode         (string)",
            "  severity             (CRITICAL | HIGH | MEDIUM | LOW)",
            "  confidence           (e.g. '87%')",
            "  visual_evidence      (list of 3-5 observations from the scatter plot)",
            "  immediate_actions    (list of corrective steps from the KB guide)",
            "  preventive_maintenance (list of PM tasks with frequencies from KB)",
            "  estimated_downtime_hours (number)",
            "  spare_parts_required (list of parts from KB)",
            "  safety_precautions   (list)",
            "  kb_source            (PDF filename used, or 'none')",
            "",
            "Return ONLY the JSON. No markdown, no extra text.",
        ]
        return "\n".join(parts)

    def analyse(
        self,
        image:       Image.Image,
        machine_id:  str,
        alarm_ts:    datetime,
        error_code:  str = "UNSPECIFIED",
        alarm_count: int = 0,
        plant:       str = "",
        date:        str = "",
        model_id:    Optional[str]   = None,
        temperature: Optional[float] = None,
        max_tokens:  Optional[int]   = None,
    ) -> dict:
        active_model = model_id    or self.cfg.BEDROCK_MODEL_ID
        active_temp  = temperature if temperature is not None else self.cfg.TEMPERATURE
        active_max   = max_tokens  or self.cfg.MAX_TOKENS

        kb_text   = self.kb_loader.load(error_code)
        kb_source = get_alarm_pdf(error_code) or "none"
        prompt    = self._build_prompt(machine_id, alarm_ts, error_code,
                                       alarm_count, plant, date, kb_text)
        img_bytes = self._image_to_bytes(image)

        messages = [{
            "role": "user",
            "content": [
                {"image": {"format": "png", "source": {"bytes": img_bytes}}},
                {"text": prompt},
            ],
        }]

        try:
            logger.info("Calling Bedrock Converse API (model=%s)…", active_model)
            response = self.client.converse(
                modelId=active_model,
                system=[{"text": self.SYSTEM_PROMPT}],
                messages=messages,
                inferenceConfig={"maxTokens": active_max, "temperature": active_temp},
            )
            raw_text = response["output"]["message"]["content"][0]["text"].strip()
            raw_text = re.sub(r"^```(?:json)?\s*", "", raw_text)
            raw_text = re.sub(r"\s*```$", "", raw_text)
            result   = json.loads(raw_text)
            result["kb_source"] = kb_source
            logger.info("Bedrock RCA success.")
            return result

        except ClientError as e:
            ec = e.response["Error"]["Code"]
            logger.error("AWS Bedrock ClientError [%s]: %s", ec, e)
            if ec == "AccessDeniedException":
                note = (
                    f"Bedrock AccessDeniedException — check:\n"
                    f"  1. ACCOUNT_B credentials in .env are correct.\n"
                    f"  2. Model '{active_model}' is enabled in Bedrock console.\n"
                    f"  3. IAM user has bedrock:InvokeModel permission.\n"
                    f"Raw: {str(e)[:200]}"
                )
                return self._fallback_rca(machine_id, error_code, note=note, kb_source=kb_source)
            return self._fallback_rca(machine_id, error_code,
                                      note=f"Bedrock error [{ec}]: {str(e)[:200]}",
                                      kb_source=kb_source)

        except Exception as e:
            # If vision not supported, try text-only
            if "image" in str(e).lower() or "validation" in str(e).lower():
                logger.warning("Vision call failed — retrying text-only: %s", e)
                return self._text_only_fallback(
                    machine_id, alarm_ts, error_code, alarm_count,
                    plant, date, kb_text, kb_source,
                    active_model, active_temp, active_max
                )
            logger.error("Bedrock call failed: %s", e)
            return self._fallback_rca(machine_id, error_code,
                                      note=f"Bedrock error: {str(e)[:200]}",
                                      kb_source=kb_source)

    def _text_only_fallback(self, machine_id, alarm_ts, error_code, alarm_count,
                            plant, date, kb_text, kb_source, model_id, temperature, max_tokens) -> dict:
        prompt   = self._build_prompt(machine_id, alarm_ts, error_code,
                                      alarm_count, plant, date, kb_text)
        messages = [{"role": "user", "content": [{
            "text": prompt + "\n\n(No image available — analyse from KB and alarm metadata only.)"
        }]}]
        try:
            response = self.client.converse(
                modelId=model_id,
                system=[{"text": self.SYSTEM_PROMPT}],
                messages=messages,
                inferenceConfig={"maxTokens": max_tokens, "temperature": temperature},
            )
            raw_text = response["output"]["message"]["content"][0]["text"].strip()
            raw_text = re.sub(r"^```(?:json)?\s*", "", raw_text)
            raw_text = re.sub(r"\s*```$", "", raw_text)
            result   = json.loads(raw_text)
            result["kb_source"] = kb_source
            return result
        except Exception as e:
            logger.error("Text-only fallback failed: %s", e)
            return self._fallback_rca(machine_id, error_code,
                                      note=f"Bedrock text fallback error: {str(e)[:150]}",
                                      kb_source=kb_source)

    def _fallback_rca(self, machine_id: str, error_code: str,
                      note: str = "", kb_source: str = "none") -> dict:
        return {
            "root_cause_summary":       note or f"Manual inspection required for {machine_id}.",
            "failure_mode":             error_code,
            "severity":                 "HIGH",
            "confidence":               "N/A",
            "visual_evidence":          ["AI vision analysis unavailable — inspect machine manually"],
            "immediate_actions":        ["Inspect machine physically",
                                         "Check error logs on HMI",
                                         "Contact maintenance team"],
            "preventive_maintenance":   ["Schedule routine inspection",
                                         "Review maintenance calendar"],
            "estimated_downtime_hours": 2,
            "spare_parts_required":     [],
            "safety_precautions":       ["Follow standard lockout/tagout (LOTO) procedures"],
            "kb_source":                kb_source,
        }


# Backward-compat alias
GeminiVisionRCA = BedrockVisionRCA


# ──────────────────────────────────────────────────────────────────────────────
# Pipeline Orchestrator
# ──────────────────────────────────────────────────────────────────────────────
class MachineDiagnosticsPipeline:

    def __init__(self, cfg: Optional[Config] = None):
        self.cfg = cfg or Config()
        self.s3  = S3Client(self.cfg)

    def run(
        self,
        target_date:      str,
        target_plant:     str,
        top_n:            int            = 6,
        model_id:         Optional[str]  = None,
        temperature:      Optional[float]= None,
        max_tokens:       Optional[int]  = None,
    ) -> dict:
        self.cfg.TOP_N_MACHINES = top_n

        analyzer = ParetoAnalyzer(
            s3=self.s3, cfg=self.cfg,
            target_date=target_date, target_plant=target_plant,
        )
        top_counts, raw_df, top_row = analyzer.run()

        resolved_date_str = analyzer.resolved_date.strftime("%Y-%m-%d")

        # ── Primary machine (rank #1) — used for live dashboard display ────
        target_machine     = str(top_row["machine_id"])
        target_alarm_type  = str(top_row["error_code"])
        target_alarm_count = int(top_row["alarm_count"])
        raw_ts_value       = top_row.get("raw_timestamp")

        if pd.notna(top_row.get("timestamp")):
            target_ts: datetime = pd.Timestamp(top_row["timestamp"]).to_pydatetime()
        else:
            target_ts = datetime.now()

        fetcher = AnomalyImageFetcher(self.s3, self.cfg)
        anomaly_image, image_key = fetcher.fetch(
            machine_id          = target_machine,
            alarm_type          = target_alarm_type,
            raw_timestamp_value = raw_ts_value if raw_ts_value is not None else target_ts,
            alarm_ts            = target_ts,
        )

        dashboard      = DiagnosticDashboard(self.cfg)
        dashboard_path = dashboard.render(target_machine, target_ts, anomaly_image, top_counts)

        llm = BedrockVisionRCA(self.cfg)
        self.cfg.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

        # ── RCA + JSON for EVERY top-N machine (this is what populates reports) ──
        # We save one rca_*.json per machine+alarm pair so the report generator
        # can show all incidents across the date range, not just the #1 machine.
        primary_rca       = None
        primary_json_path = None

        for _, row in top_counts.iterrows():
            m_machine     = str(row["machine_id"])
            m_alarm_type  = str(row["error_code"])
            m_alarm_count = int(row["alarm_count"])
            m_raw_ts      = row.get("raw_timestamp")

            if pd.notna(row.get("timestamp")):
                m_ts: datetime = pd.Timestamp(row["timestamp"]).to_pydatetime()
            else:
                m_ts = target_ts  # fall back to primary timestamp

            # Fetch anomaly image for this machine (best-effort; fall back to primary)
            try:
                m_image, _ = fetcher.fetch(
                    machine_id          = m_machine,
                    alarm_type          = m_alarm_type,
                    raw_timestamp_value = m_raw_ts if m_raw_ts is not None else m_ts,
                    alarm_ts            = m_ts,
                )
            except Exception:
                m_image = anomaly_image  # use primary image as fallback

            try:
                m_rca = llm.analyse(
                    image        = m_image,
                    machine_id   = m_machine,
                    alarm_ts     = m_ts,
                    error_code   = m_alarm_type,
                    alarm_count  = m_alarm_count,
                    plant        = target_plant,
                    date         = resolved_date_str,
                    model_id     = model_id,
                    temperature  = temperature,
                    max_tokens   = max_tokens,
                )
            except Exception as e:
                m_rca = {"error": str(e), "root_cause_summary": f"RCA failed: {e}"}

            # Sanitise machine_id for filename (replace / \ : with _)
            safe_machine = m_machine.replace("/", "_").replace("\\", "_").replace(":", "_")
            m_json_path = (
                self.cfg.OUTPUT_DIR
                / f"rca_{safe_machine}_{m_ts.strftime('%Y%m%d_%H%M%S')}.json"
            )
            with open(m_json_path, "w") as f:
                json.dump({
                    "date":        resolved_date_str,
                    "plant":       target_plant,
                    "machine_id":  m_machine,
                    "alarm_type":  m_alarm_type,
                    "alarm_ts":    m_ts.isoformat(),
                    "alarm_count": m_alarm_count,
                    "rca":         m_rca,
                }, f, indent=2)

            # Save this machine's anomaly image next to its JSON, using the
            # same basename (just .png instead of .json). report_generator
            # already looks for "<same-name>.png" beside every rca_*.json —
            # it just never had an image to find before, because previously
            # only the #1 (primary) machine's image was ever written to
            # disk. Every machine in the top-N now gets its own image saved,
            # so backfilled days show the anomaly image per incident, the
            # same way a single "Run Pipeline" day already does.
            try:
                if m_image is not None:
                    m_png_path = m_json_path.with_suffix(".png")
                    m_image.save(m_png_path)
            except Exception as e:
                logger.warning("Could not save anomaly image for %s: %s", m_machine, e)

            # Track the primary (rank #1) machine for the live dashboard return value
            if m_machine == target_machine and m_alarm_type == target_alarm_type:
                primary_rca       = m_rca
                primary_json_path = m_json_path

        # Safety fallback — should never be needed
        if primary_rca is None:
            primary_rca       = {}
            primary_json_path = self.cfg.OUTPUT_DIR / "rca_unknown.json"

        # ── Full per-machine alarm breakdown (every alarm type, not just the
        # top-N cut) — built from raw_df, which holds every alarm record for
        # the resolved date across all machines. This is what the frontend's
        # "tap a bar for that machine's full alarm breakdown" panel needs;
        # top_counts alone only has the globally top-N machine+alarm pairs,
        # so most machines had zero rows in it and showed "no breakdown".
        machine_breakdown: dict = {}
        if raw_df is not None and not raw_df.empty:
            per_machine_counts = (
                raw_df.groupby(["machine_id", "error_code", "alarm_display"])
                      .size()
                      .reset_index(name="alarm_count")
                      .sort_values("alarm_count", ascending=False)
            )
            for m_id, grp in per_machine_counts.groupby("machine_id"):
                machine_breakdown[str(m_id)] = [
                    {
                        "alarm_type":    str(r["error_code"]),
                        "alarm_display": str(r["alarm_display"]),
                        "alarm_count":   int(r["alarm_count"]),
                    }
                    for _, r in grp.iterrows()
                ]

        return {
            "top_counts":        top_counts,
            "machine_breakdown": machine_breakdown,
            "target_machine":    target_machine,
            "alarm_type":        target_alarm_type,
            "alarm_ts":          target_ts,
            "alarm_count":       target_alarm_count,
            "dashboard_path":    dashboard_path,
            "rca_json_path":     primary_json_path,
            "rca":               primary_rca,
            "anomaly_image":     anomaly_image,
            "image_key":         image_key,
            "requested_date":    target_date,
            "resolved_date":     resolved_date_str,
            "date_fallback":     analyzer.date_fallback,
        }

    def run_range(
        self,
        start_date:   str,
        end_date:     str,
        target_plant: str,
        top_n:        int            = 6,
        model_id:     Optional[str]  = None,
        temperature:  Optional[float]= None,
        max_tokens:   Optional[int]  = None,
        on_progress                  = None,
    ) -> dict:
        """
        Backfill helper — runs `run()` for every calendar day between
        start_date and end_date (inclusive), so a whole date range can be
        filled in with a single call instead of clicking "Run Pipeline"
        once per day.

        If a given day has no data or the run() call raises an error, that
        day is skipped (logged) and the loop continues with the next day —
        one bad/missing day never aborts the whole backfill.

        `on_progress`, if provided, is called after each day as
        on_progress(current_date_str, index, total, status, detail)
        where status is one of "ok", "error" — this lets a UI (e.g.
        Streamlit) show a live progress log without this method needing to
        know anything about the UI.

        Returns a summary dict:
            {
                "start_date":   "...",
                "end_date":     "...",
                "days_total":   int,
                "days_ok":      int,
                "days_skipped": int,
                "results":      {date_str: run()-result-dict, ...},
                "errors":       {date_str: error_message, ...},
            }
        """
        start_dt = datetime.strptime(start_date, "%Y-%m-%d").date()
        end_dt   = datetime.strptime(end_date, "%Y-%m-%d").date()
        if end_dt < start_dt:
            start_dt, end_dt = end_dt, start_dt

        all_days = []
        d = start_dt
        while d <= end_dt:
            all_days.append(d)
            d += timedelta(days=1)

        results: dict = {}
        errors:  dict = {}
        days_ok = 0
        days_skipped = 0

        for i, day in enumerate(all_days, start=1):
            day_str = day.strftime("%Y-%m-%d")
            try:
                result = self.run(
                    target_date=day_str,
                    target_plant=target_plant,
                    top_n=top_n,
                    model_id=model_id,
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
                results[day_str] = result
                days_ok += 1
                logger.info("run_range: %s completed OK", day_str)
                if on_progress:
                    on_progress(day_str, i, len(all_days), "ok", None)
            except Exception as e:
                days_skipped += 1
                errors[day_str] = str(e)
                logger.warning("run_range: %s skipped — %s", day_str, e)
                if on_progress:
                    on_progress(day_str, i, len(all_days), "error", str(e))
                continue  # keep going — one bad day shouldn't stop the batch

        return {
            "start_date":   start_date,
            "end_date":     end_date,
            "days_total":   len(all_days),
            "days_ok":      days_ok,
            "days_skipped": days_skipped,
            "results":      results,
            "errors":       errors,
        }