"""
check_setup.py
==============
Pre-flight check for an AugMaint deployment. Run this ONCE on the deployment
machine after filling in .env, BEFORE starting the app. It verifies each
dependency the pipeline needs and prints a clear PASS / FAIL for each, so you
know exactly what is (or isn't) wired.

  python check_setup.py

It checks:
  1. Python dependencies importable
  2. .env loaded + which credentials are present (values are NEVER printed)
  3. Knowledge Base loads (manifest + use-cases + standards)
  4. S3 access to the alarm bucket (Account A) + list a few keys
  5. S3 access to the anomaly-image bucket (Account B/data account)
  6. Bedrock model access (a tiny InvokeModel/Converse ping)

Exit code 0 = all critical checks passed; non-zero = something needs fixing.
"""

from __future__ import annotations

import os
import sys

PASS = "PASS"
FAIL = "FAIL"
WARN = "WARN"

results = []


def record(name, status, detail=""):
    results.append((name, status, detail))
    icon = {"PASS": "[ok]", "FAIL": "[XX]", "WARN": "[--]"}[status]
    print(f"{icon} {name}: {status}" + (f" - {detail}" if detail else ""))


def check_deps():
    missing = []
    for mod in ["yaml", "pandas", "boto3", "PIL", "matplotlib", "dotenv"]:
        try:
            __import__(mod)
        except Exception:
            missing.append(mod)
    if missing:
        record("Python dependencies", FAIL, f"missing: {', '.join(missing)} (pip install -r requirements.txt)")
        return False
    record("Python dependencies", PASS)
    return True


def check_env():
    try:
        from dotenv import load_dotenv
        load_dotenv(override=True)
    except Exception as e:
        record(".env load", WARN, f"could not load .env: {e}")
    # Report presence only, never values
    a_key = os.getenv("ACCOUNT_A_ACCESS_KEY_ID")
    b_key = os.getenv("ACCOUNT_B_ACCESS_KEY_ID")
    region = os.getenv("AWS_DEFAULT_REGION", "ap-south-1")
    detail = (f"region={region} | "
              f"AccountA(S3) keys={'set' if a_key else 'NOT set (will use instance role/default chain)'} | "
              f"AccountB(Bedrock) keys={'set' if b_key else 'NOT set (will use instance role/default chain)'}")
    record("Environment / credentials", PASS, detail)
    if a_key and a_key.startswith("ASIA"):
        record("Account A key type", WARN, "temporary ASIA... key - will expire. Use long-lived AKIA for a running PoC.")


def check_kb():
    try:
        from kb_manager import get_manifest, KBLoaderV2
        man = get_manifest()
        st = man.status()
        if not st["kb_available"]:
            record("Knowledge Base", FAIL, "kb_manifest.yaml not found / not loaded")
            return
        # Try a real context load for a known machine if any short name exists
        detail = (f"use-cases with KB={st['usecases_with_kb']} | "
                  f"clusters={st['clusters_total']} | machines_mapped={st['machines_mapped']}")
        record("Knowledge Base", PASS, detail)
    except Exception as e:
        record("Knowledge Base", FAIL, str(e))


def _s3_client_for(cfg, account: str):
    import boto3
    kwargs = dict(region_name=cfg.AWS_REGION)
    if account == "A" and cfg.ACC_A_KEY:
        kwargs["aws_access_key_id"] = cfg.ACC_A_KEY
        kwargs["aws_secret_access_key"] = cfg.ACC_A_SECRET
        if cfg.ACC_A_TOKEN:
            kwargs["aws_session_token"] = cfg.ACC_A_TOKEN
    return boto3.client("s3", **kwargs)


def check_s3():
    try:
        from machine_rca_pipeline import Config
        cfg = Config()
    except Exception as e:
        record("S3 checks", FAIL, f"could not load Config: {e}")
        return

    import boto3
    from botocore.exceptions import ClientError

    # Bucket A - alarm reports
    try:
        s3 = _s3_client_for(cfg, "A")
        resp = s3.list_objects_v2(Bucket=cfg.BUCKET_A, Prefix=cfg.ALARM_REPORTS_PREFIX, MaxKeys=3)
        n = resp.get("KeyCount", 0)
        keys = [o["Key"] for o in resp.get("Contents", [])][:3]
        if n:
            record("S3 alarm bucket (A)", PASS, f"s3://{cfg.BUCKET_A}/{cfg.ALARM_REPORTS_PREFIX} - sample: {keys}")
        else:
            record("S3 alarm bucket (A)", WARN, f"reachable but no keys under {cfg.ALARM_REPORTS_PREFIX}")
    except ClientError as e:
        record("S3 alarm bucket (A)", FAIL, f"{e.response['Error']['Code']}: check ACCOUNT_A keys + bucket/prefix")
    except Exception as e:
        record("S3 alarm bucket (A)", FAIL, str(e)[:160])

    # Bucket B - anomaly images
    try:
        s3 = _s3_client_for(cfg, "A")  # data account keys read both prod buckets
        resp = s3.list_objects_v2(Bucket=cfg.BUCKET_B, Prefix=cfg.ANOMALY_PREFIX, MaxKeys=3)
        n = resp.get("KeyCount", 0)
        keys = [o["Key"] for o in resp.get("Contents", [])][:3]
        if n:
            record("S3 anomaly bucket (B)", PASS, f"s3://{cfg.BUCKET_B}/{cfg.ANOMALY_PREFIX} - sample: {keys}")
        else:
            record("S3 anomaly bucket (B)", WARN, f"reachable but no keys under {cfg.ANOMALY_PREFIX}")
    except ClientError as e:
        record("S3 anomaly bucket (B)", FAIL, f"{e.response['Error']['Code']}: check keys + bucket/prefix")
    except Exception as e:
        record("S3 anomaly bucket (B)", FAIL, str(e)[:160])


def check_bedrock():
    try:
        from machine_rca_pipeline import Config
        import boto3
        cfg = Config()
        kwargs = dict(region_name=cfg.AWS_REGION)
        if cfg.ACC_B_KEY:
            kwargs["aws_access_key_id"] = cfg.ACC_B_KEY
            kwargs["aws_secret_access_key"] = cfg.ACC_B_SECRET
            if cfg.ACC_B_TOKEN:
                kwargs["aws_session_token"] = cfg.ACC_B_TOKEN
        br = boto3.client("bedrock-runtime", **kwargs)
        resp = br.converse(
            modelId=cfg.BEDROCK_MODEL_ID,
            messages=[{"role": "user", "content": [{"text": "reply with the single word OK"}]}],
            inferenceConfig={"maxTokens": 5, "temperature": 0},
        )
        txt = resp["output"]["message"]["content"][0]["text"].strip()
        record("Bedrock model access", PASS, f"model={cfg.BEDROCK_MODEL_ID} replied: {txt!r}")
    except Exception as e:
        msg = str(e)
        code = ""
        if hasattr(e, "response"):
            code = e.response.get("Error", {}).get("Code", "")
        record("Bedrock model access", FAIL,
               f"{code} {msg[:180]} (enable model in Bedrock console + bedrock:InvokeModel permission)")


def main():
    print("=" * 70)
    print("AugMaint deployment pre-flight check")
    print("=" * 70)
    if not check_deps():
        print("\nInstall dependencies first, then re-run.")
        sys.exit(2)
    check_env()
    check_kb()
    check_s3()
    check_bedrock()

    print("=" * 70)
    fails = [r for r in results if r[1] == FAIL]
    warns = [r for r in results if r[1] == WARN]
    print(f"Summary: {len(results)-len(fails)-len(warns)} passed, {len(warns)} warnings, {len(fails)} failed")
    if fails:
        print("Fix the FAILED items above before starting the app.")
        sys.exit(1)
    print("All critical checks passed. You can start the app:")
    print("  uvicorn main:app --host 0.0.0.0 --port 8000")
    sys.exit(0)


if __name__ == "__main__":
    main()
