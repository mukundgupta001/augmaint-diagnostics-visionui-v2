# Deploying AugMaint Diagnostics on AWS (EC2 + Bedrock)

This guide covers hosting the AugMaint app on a single EC2 virtual machine that
calls AWS Bedrock (Claude) for the AI and reads telemetry / anomaly images from
S3. This matches the app's existing FastAPI + Docker design with minimal change.

> **Where things run:** The FastAPI app, the Knowledge Base (`kb/`), the report
> generator (matplotlib + reportlab) and the static frontend all run **on the
> EC2 VM**. **Bedrock is not a host** - it is only the AI model the app calls
> over the network. Same for S3: it stores data, the app reads from it.

---

## 1. Architecture

```
                         ┌──────────────────────────────┐
                         │  EC2 VM (t3.large)            │
   Browser  ──HTTPS──►   │  nginx → uvicorn (FastAPI)    │
                         │   • main.py (API + static UI) │
                         │   • kb/ (knowledge base)      │
                         │   • report_generator.py       │
                         │   • rca_output/ (mounted EBS) │
                         └───────┬───────────────┬───────┘
                                 │               │
                     bedrock:InvokeModel   s3:GetObject / ListBucket
                                 │               │
                         ┌───────▼──────┐ ┌──────▼───────────────┐
                         │ AWS Bedrock  │ │ S3 (telemetry +      │
                         │ (Claude 3.5) │ │ anomaly images)      │
                         └──────────────┘ └──────────────────────┘
```

---

## 2. Prerequisites

- An AWS account with **Bedrock model access enabled** for the Claude model in
  your region (Bedrock console → Model access → request access to
  `anthropic.claude-3-5-sonnet`).
- The S3 buckets holding telemetry spreadsheets and anomaly images.
- Docker knowledge (the app ships a `Dockerfile`).

---

## 3. Create the IAM role (preferred over access keys)

Instead of putting AWS keys in `.env`, attach an **IAM role** to the EC2
instance. The app's `Config` falls back to the default credential chain when no
keys are set, so this works with no code change.

Create a role (trusted entity = EC2) with a policy like:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "BedrockInvoke",
      "Effect": "Allow",
      "Action": ["bedrock:InvokeModel"],
      "Resource": "*"
    },
    {
      "Sid": "S3Read",
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:ListBucket"],
      "Resource": [
        "arn:aws:s3:::de-iot-prod-s3-augmaint-kepware-augmaint",
        "arn:aws:s3:::de-iot-prod-s3-augmaint-kepware-augmaint/*",
        "arn:aws:s3:::de-iot-prod-s3-augmaint-anomaly-data",
        "arn:aws:s3:::de-iot-prod-s3-augmaint-anomaly-data/*"
      ]
    }
  ]
}
```

> If your telemetry S3 (Account A) is a **different AWS account** from the one
> running Bedrock (Account B), you cannot use a single instance role for both.
> Keep the Account A keys in `.env` for S3, and let the instance role handle
> Bedrock (leave Account B keys blank). The split-credential design already
> supports this.

---

## 4. Launch the EC2 instance

1. **AMI:** Amazon Linux 2023 or Ubuntu 22.04.
2. **Size:** `t3.large` (2 vCPU, 8 GB) is a good starting point - matplotlib +
   reportlab + pandas are comfortable here. Scale down to `t3.medium` if usage
   is light.
3. **IAM role:** attach the role from step 3.
4. **Storage:** add an extra EBS volume (e.g. 20 GB) for the RCA archive so it
   survives instance replacement. Mount it at `/data`.
5. **Security group:** allow inbound 443 (HTTPS) and 22 (SSH from your IP only).
   Do NOT expose port 8000 publicly - nginx will front it.

---

## 5. Install Docker and run the app

SSH in, then:

```bash
# Amazon Linux 2023
sudo dnf update -y
sudo dnf install -y docker git
sudo systemctl enable --now docker

# clone your repo (or copy the project up via scp)
git clone <your-repo-url> augmaint
cd augmaint

# build
sudo docker build -t augmaint .

# create the .env (only if you need Account A S3 keys; Bedrock uses the role)
cp .env.example .env
# edit .env - fill ACCOUNT_A_* only if S3 is a separate account; leave the rest blank

# run, mounting the EBS volume for persistent RCA archive + reports
sudo docker run -d --name augmaint \
  -p 8000:8000 \
  --env-file .env \
  -v /data/rca_output:/app/rca_output \
  -v /data/reports_cache:/app/reports_cache \
  -v /data/runs_cache:/app/runs_cache \
  --restart unless-stopped \
  augmaint
```

Check it is up:

```bash
curl http://localhost:8000/api/health
# {"backend_ok": true, ...}
curl http://localhost:8000/api/kb/status
# {"kb_available": true, "usecases_with_kb": ["SHM"], ...}
```

---

## 6. Put nginx in front (HTTPS)

Install nginx and terminate TLS there, proxying to uvicorn on 8000.

```nginx
# /etc/nginx/conf.d/augmaint.conf
server {
    listen 443 ssl;
    server_name augmaint.your-domain.com;

    ssl_certificate     /etc/letsencrypt/live/augmaint.your-domain.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/augmaint.your-domain.com/privkey.pem;

    client_max_body_size 25m;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 300s;   # Bedrock calls can take a while
    }
}
```

Use certbot (Let's Encrypt) for the certificate, or an ACM cert behind an
Application Load Balancer if you prefer.

---

## 7. Verify the full flow

1. Open `https://augmaint.your-domain.com` in a browser.
2. Pick a date + plant, click **Run Pipeline**.
3. Confirm the RCA appears and a report can be generated.
4. Download a per-machine report:
   `GET /api/incident-report/<MACHINE>.pdf` (e.g. `.../FCB_050.pdf`).

---

## 8. Updating the Knowledge Base

The KB is plain files under `kb/`. To add a use-case or machine, or update
standards, you only edit YAML - no code change. See `docs/KB_ONBOARDING.md`.

After editing KB files:

```bash
# rebuild + restart (KB is baked into the image)
sudo docker build -t augmaint .
sudo docker restart augmaint
```

> To avoid rebuilds for frequent KB edits, mount the KB as a volume instead:
> add `-v /data/kb:/app/kb` to the `docker run` command and edit files in
> `/data/kb` directly, then just `docker restart augmaint`.

---

## 9. Logs and troubleshooting

```bash
sudo docker logs -f augmaint            # live logs
curl http://localhost:8000/api/health   # backend/report import status
curl http://localhost:8000/api/kb/status
```

Common issues:

| Symptom | Likely cause | Fix |
|---------|--------------|-----|
| `AccessDeniedException` from Bedrock | model not enabled / role missing `bedrock:InvokeModel` | enable model in Bedrock console; check role policy |
| RCA falls back to templated text | Bedrock unreachable | check region, model id, network egress |
| `kb_available: false` | `kb/` not in image or `KB_DIR` wrong | confirm `kb/` copied; set `KB_DIR=./kb` |
| Report shows "AI unavailable" | same as Bedrock issues above | check logs |
| S3 read errors | Account A creds/role wrong | verify `.env` keys or cross-account access |

---

## 10. Cost note

A `t3.large` running 24/7 is roughly $60-70/month on-demand (region-dependent),
plus EBS and data transfer. Bedrock is billed per token used. Stop the instance
outside working hours to cut cost, or use a smaller instance for light usage.
