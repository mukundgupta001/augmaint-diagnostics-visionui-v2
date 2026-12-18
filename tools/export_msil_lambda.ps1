# Copy the AI Diagnostics API code into the MSIL backend repo (msil-iot-augmaint) as a Lambda folder.
# Python packages are NOT copied: CDK installs them at synth time from lambda/requirements.txt (cdk/utils/functions/lambda.ts).
#   pwsh -NoProfile -File tools/export_msil_lambda.ps1 -Target "<path to msil-iot-augmaint>"
param([Parameter(Mandatory = $true)][string]$Target)
$ErrorActionPreference = "Stop"
$src = Split-Path -Parent $PSScriptRoot
$fn = Join-Path $Target "augmaint\cloud\augmaint\lambdas_ai\msil-iot-am-ai-diagnostics-api"
$code = Join-Path $fn "lambda"
if (-not (Test-Path (Join-Path $Target "cdk\lib\lambda_functions"))) { throw "Not the msil-iot-augmaint repo: $Target" }
if (Test-Path $code) { Remove-Item $code -Recurse -Force }
New-Item -ItemType Directory -Force $code | Out-Null
Copy-Item (Join-Path $src "deploy\msil_lambda\lambda_function.py") $code
Copy-Item (Join-Path $src "deploy\msil_lambda\requirements.txt") $code
# top-level modules that rca/ imports (machine_rca_pipeline and report_generator need matplotlib, which is left out for size)
foreach ($m in "masters_context.py", "kb_manager.py", "cross_alarm.py") { Copy-Item (Join-Path $src $m) $code }
foreach ($d in "rca", "kb") {
    robocopy (Join-Path $src $d) (Join-Path $code $d) /E /XD __pycache__ runs_cache /XF *.pyc /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "copy of $d failed ($LASTEXITCODE)" }
}
$mb = (Get-ChildItem $code -Recurse -File | Measure-Object Length -Sum).Sum / 1MB
Write-Output ("exported to {0} ({1:N1} MB code + KB, packages added at cdk synth)" -f $fn, $mb)
