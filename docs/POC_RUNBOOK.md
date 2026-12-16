# AugMaint PoC Runbook (EC2 sandbox + Bedrock + cross-account prod S3)

Follow these steps in order. Steps marked **[AWS console]** need someone with
access to the sandbox account; **[prod]** needs someone with the prod data
account. The app code needs no changes.

---

## Credential model for this PoC

| What | How it authenticates | Why |
|------|---------------------|-----|
| Bedrock (sandbox account) | EC2 **instance IAM role** with `bedrock:InvokeModel` | You CAN create a role in sandbox |
| Prod S3 (`de-iot-prod-s3-augmaint-*`) | **Long-lived access keys** (`AKIA...`) from prod account, in `.env` as `ACCOUNT_A_*` | You CANNOT create a role in prod, so cross-account role assumption is out |

> ⚠️ The prod S3 keys must be **long-lived `AKIA...`**, not temporary `ASIA...`,
> or the PoC breaks when they expire (a few hours). Ask the prod account owner
> for a read-only IAM user scoped to just the two buckets.

---

## Step 0 — [prod] Get read-only S3 keys

In the prod data account, create an IAM user (e.g. `augmaint-poc-s3-read`) with
this policy, and generate an **access key + secret** (`AKIA...`):

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Action": ["s3:GetObject", "s3:ListBucket"],
    "Resource": [
      "arn:aws:s3:::de-iot-prod-s3-augmaint-kepware-augmaint",
      "arn:aws:s3:::de-iot-prod-s3-augmaint-kepware-augmaint/*",
      "arn:aws:s3:::de-iot-prod-s3-augmaint-anomaly-data",
      "arn:aws:s3:::de-iot-prod-s3-augmaint-anomaly-data/*"
    ]
  }]
}
```

Keep these keys safe - they go into `.env` on the EC2 box only.

---

## Step 1 — [AWS console] Enable Bedrock model access (sandbox)

Bedrock console (region **ap-south-1**) → Model access → enable
`anthropic.claude-3-5-sonnet` (the `apac.anthropic.claude-3-5-sonnet-20240620-v1:0`
inference profile). Without this, every RCA falls back to templated text.

---

## Step 2 — [AWS console] Create the EC2 instance role (sandbox)

Create an IAM role, trusted entity = EC2, with this policy (Bedrock only - S3 is
handled by the prod keys):

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Action": ["bedrock:InvokeModel"],
    "Resource": "*"
  }]
}
```

Name it e.g. `augmaint-poc-ec2-role`.

---

## Step 3 — [AWS console] Launch the EC2 instance (sandbox)

- AMI: Amazon Linux 2023
- Type: `t3.large`
- IAM instance profile: `augmaint-poc-ec2-role` (from step 2)
- Security group: inbound 22 (SSH from your IP), 8000 (from your IP, for the PoC)
- Storage: default 20 GB is fine for a PoC

> For a quick PoC we expose 8000 directly to your IP. For anything beyond a demo,
> front it with nginx + HTTPS (see docs/DEPLOYMENT_AWS.md).

---

## Step 4 — Get the code + KB source files onto the box

SSH in, then:

```bash
sudo dnf update -y
sudo dnf install -y docker git
sudo systemctl enable --now docker

git clone <your-repo-url> augmaint     # or scp the project up
cd augmaint

# Put your KB source documents in place (see kb_sources/README.md):
#   kb_sources/cluster_map.xlsx
#   kb_sources/msil_specs.xlsx
#   kb_sources/usecase_docs/SHM.pdf   (and other use-case PDFs as available)
```

---

## Step 5 — Build the Knowledge Base from your documents

```bash
# generate KB scaffolds from kb_sources/
python3 build_kb.py

# review the *.generated.yaml files, simplify wording, then activate by
# renaming (drop the ".generated"). The shipped SHM use-case is already a
# finished example to copy the style from.

# confirm the KB loads
python3 -c "from kb_manager import get_manifest; print(get_manifest().status())"
```

> The PoC will run even if only SHM is fully populated - other use-cases fall
> back gracefully. Add them over time.

---

## Step 6 — Create the .env (prod S3 keys only; Bedrock uses the role)

```bash
cp .env.example .env
```

Edit `.env`:

```
AWS_DEFAULT_REGION=ap-south-1
BEDROCK_MODEL_ID=apac.anthropic.claude-3-5-sonnet-20240620-v1:0

# Prod data account S3 read keys (long-lived AKIA...)
ACCOUNT_A_ACCESS_KEY_ID=AKIA...
ACCOUNT_A_SECRET_ACCESS_KEY=...
# ACCOUNT_A_SESSION_TOKEN=   (leave blank for AKIA keys)

# Bedrock: leave ACCOUNT_B_* BLANK - the EC2 instance role provides it
ACCOUNT_B_ACCESS_KEY_ID=
ACCOUNT_B_SECRET_ACCESS_KEY=

BUCKET_A=de-iot-prod-s3-augmaint-kepware-augmaint
BUCKET_B=de-iot-prod-s3-augmaint-anomaly-data
KB_DIR=./kb
```

---

## Step 7 — Pre-flight check (do this BEFORE starting the app)

```bash
# either in a venv on the host, or inside the container (see step 8)
pip install -r requirements.txt
python3 check_setup.py
```

You want all critical checks green:

```
[ok] Python dependencies: PASS
[ok] Environment / credentials: PASS - region=ap-south-1 | AccountA(S3) keys=set | AccountB(Bedrock) keys=NOT set (will use instance role/default chain)
[ok] Knowledge Base: PASS - use-cases with KB=['SHM'] ...
[ok] S3 alarm bucket (A): PASS - s3://.../Reports/ModuleAlarms/gurgaon/ - sample: [...]
[ok] S3 anomaly bucket (B): PASS - s3://.../anomaly/ - sample: [...]
[ok] Bedrock model access: PASS - model=... replied: 'OK'
```

Fix anything that says FAIL before continuing (the message tells you what).

---

## Step 8 — Run the app (Docker)

```bash
sudo docker build -t augmaint .

sudo docker run -d --name augmaint \
  -p 8000:8000 \
  --env-file .env \
  -v $(pwd)/rca_output:/app/rca_output \
  -v $(pwd)/reports_cache:/app/reports_cache \
  -v $(pwd)/runs_cache:/app/runs_cache \
  -v $(pwd)/kb:/app/kb \
  --restart unless-stopped \
  augmaint

curl http://localhost:8000/api/health
curl http://localhost:8000/api/kb/status
```

> Mounting `-v $(pwd)/kb:/app/kb` lets you edit KB YAML on the host and just
> `docker restart augmaint` - no rebuild needed.

---

## Step 9 — Prove the loop end to end

Open `http://<ec2-public-ip>:8000` in a browser:

1. Pick a **date** that has data (the anomaly bucket is under `anomaly/`).
2. Pick the **plant** and click **Run Pipeline**.
3. Confirm the RCA renders with plain-language sections.
4. Generate a **range report**, and download a **per-machine report**:
   `http://<ip>:8000/api/incident-report/<MACHINE>.pdf`

If the RCA text is templated ("AI analysis was unavailable"), Bedrock isn't
reachable - re-check steps 1-2 and `check_setup.py`'s Bedrock line.

---

## What is intentionally NOT in this PoC

- **RDS** - reference data; export to files later if needed.
- **Machine parameter data** (`processed_data_new/`) - this is the
  detailed-analysis-on-request data, gated behind approval; not needed for the
  image-based RCA loop.
- **Parts / inventory** - out of scope by decision.

---

## Quick reference

| Action | Command |
|--------|---------|
| Health | `curl :8000/api/health` |
| KB coverage | `curl :8000/api/kb/status` |
| Resolve a machine | `curl :8000/api/kb/machine/FCB_050` |
| Per-machine PDF | `curl -o r.pdf ":8000/api/incident-report/FCB_050.pdf"` |
| Logs | `sudo docker logs -f augmaint` |
| Rebuild after code change | `docker build -t augmaint . && docker restart augmaint` |
| KB edit (with volume mount) | edit `kb/...` then `docker restart augmaint` |
