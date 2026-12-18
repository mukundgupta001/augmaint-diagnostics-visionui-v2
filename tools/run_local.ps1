# Start the Diagnostics app locally on http://127.0.0.1:8077/diagnostics/
# Temp files go to D: (C: is nearly full). Profiles: Bedrock = sandbox, charts (S3) = IoT PROD read-only.
#   pwsh -File tools/run_local.ps1            # start
#   pwsh -File tools/run_local.ps1 -Build     # rebuild the UI first
param([switch]$Build, [int]$Port = 8077)
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
$env:PATH = "D:\scoop\shims;D:\dev-tools\bin;D:\scoop\apps\nodejs-lts\current;$env:PATH"
$env:TEMP = "D:\dev\scratch\tmp"; $env:TMP = $env:TEMP
New-Item -ItemType Directory -Force $env:TEMP | Out-Null
$env:RCA_BEDROCK_PROFILE = "de-opx1-sandbox-awsadministratoraccess"
$env:BEDROCK_PROFILE = "de-opx1-sandbox-awsadministratoraccess"
$env:RCA_S3_PROFILE = "de-iot-prod-iot-pm-prod-set"
# AWS endpoints are reachable directly from this network. Going around the office proxy is about 3x faster and avoids its
# sporadic 407 / "failed to connect" answers. Remove this line to use the proxy again.
$env:NO_PROXY = ".amazonaws.com,amazonaws.com,localhost,127.0.0.1"
if (-not $env:RCA_LOCAL_ROLE) { $env:RCA_LOCAL_ROLE = "diagnostics_approved" }   # approved user role (local)
if ($Build) { Push-Location "$root\ui"; npx vite build; Pop-Location }
Set-Location $root
uv run --no-project --with-requirements requirements.txt uvicorn main:app --port $Port
