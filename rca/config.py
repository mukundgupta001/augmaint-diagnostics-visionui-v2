"""Settings for the RCA graph. Everything comes from environment variables (see .env.example)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    return default if v is None else v.strip().lower() in ("1", "true", "yes")


@dataclass
class Settings:
    region: str = field(default_factory=lambda: os.getenv("AWS_DEFAULT_REGION", "ap-south-1"))

    # Bedrock (local: an SSO profile; Lambda: the function role, leave the profile empty)
    bedrock_profile: str | None = field(default_factory=lambda: os.getenv("RCA_BEDROCK_PROFILE") or None)
    model_id: str = field(default_factory=lambda: os.getenv("RCA_MODEL_ID", "global.anthropic.claude-opus-5-5"))
    # 6000: measured RCA answers are 2.4K-3.5K tokens (20 cards, 2026-12-15); 16000 only allowed runaway cost
    max_tokens: int = field(default_factory=lambda: int(os.getenv("RCA_MAX_TOKENS", "6000")))
    # Some newer models reject temperature with adaptive thinking; leave empty to omit it.
    temperature: float | None = field(default_factory=lambda: float(os.getenv("RCA_TEMPERATURE")) if os.getenv("RCA_TEMPERATURE") else None)

    # Charts (S3, read only)
    s3_profile: str | None = field(default_factory=lambda: os.getenv("RCA_S3_PROFILE") or None)

    # Database (read only). backend = "rds-tunnel" (local CLI) or "psycopg2" (RDS_* env, Lambda)
    db_backend: str = field(default_factory=lambda: os.getenv("RCA_DB_BACKEND", "rds-tunnel"))
    rds_tunnel_cmd: str = field(default_factory=lambda: os.getenv("RDS_TUNNEL_PS1", r"D:\dev-tools\bin\rds-tunnel.ps1"))
    rds_tunnel_target: str = field(default_factory=lambda: os.getenv("RDS_TUNNEL_TARGET", "augmaint"))

    # Files
    kb_dir: Path = field(default_factory=lambda: Path(os.getenv("KB_DIR", str(ROOT / "kb"))))
    queries_dir: Path = field(default_factory=lambda: Path(os.getenv("RCA_QUERIES_DIR", str(ROOT / "kb" / "platform" / "queries"))))
    cache_dir: Path = field(default_factory=lambda: Path(os.getenv("RCA_CACHE_DIR", str(ROOT / "runs_cache" / "rca"))))
    # where the report-compatible rca_*.json copies go (report_generator.py reads this folder)
    legacy_out_dir: Path = field(default_factory=lambda: Path(os.getenv("RCA_LEGACY_OUT", str(ROOT / "rca_output"))))

    # Behaviour
    cross_alarm_hours: int = field(default_factory=lambda: int(os.getenv("RCA_CROSS_ALARM_HOURS", "24")))
    history_days: int = field(default_factory=lambda: int(os.getenv("RCA_HISTORY_DAYS", "90")))
    max_llm_attempts: int = field(default_factory=lambda: int(os.getenv("RCA_MAX_LLM_ATTEMPTS", "2")))
    use_cache: bool = field(default_factory=lambda: _bool("RCA_USE_CACHE", True))


PROMPT_VERSION = "grounded-v1"
RULES_VERSION = "rules-v1"
