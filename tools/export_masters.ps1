# Export a read-only snapshot of the four Augmaint masters used by the RCA:
#   Equipment Master   -> public."iot-augmaint-equipment-master"   (is_latest)
#   Parameter Master   -> public."iot-augmaint-parameter-master"   (is_latest, is_active)  display_name = operator name
#   Threshold Master   -> public."iot-augmaint-threshold-master"   (is_latest)
#   Life Cycle Master  -> public.iot_clm_component_master          (available_in_current_master)
#                         = MASTER tab "Lifecycle Master" upload (MasterType.LifeCycle, cycle_time_repository.py).
# The CLM module's runtime tables (iot_clm_component, _maintenance, _daywise_usage) are NOT exported:
# CLM is a separate module; the RCA uses only the Life Cycle Master definitions.
#
# Output: kb/platform/masters/*.csv (git-ignored: prod data). Read by masters_context.py.
# Requires: rds-tunnel (D:\dev-tools\bin), AWS SSO session. Read-only session is forced by rds-tunnel.
# Usage:   pwsh -File tools/export_masters.ps1
$ErrorActionPreference = 'Stop'
$env:PATH = "D:\scoop\shims;D:\dev-tools\bin;$env:PATH"
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$out = Join-Path $root 'kb\platform\masters'
New-Item -ItemType Directory -Force $out | Out-Null

$q = [ordered]@{
  equipment = @"
select equipment_index_id, equipment_id, equipment_name, equipment_description, line_name, shop_id, shop_name, plant_name,
       controller_make, controller_model, machine_make, machine_model, commissioning_date::date commissioning_date, is_active, onboarded_status
from public."iot-augmaint-equipment-master" where is_latest is not false order by equipment_id
"@
  parameter = @"
select equipment_id, parameter_name, display_name, "LCL" lcl, "UCL" ucl, "UoM" uom
from public."iot-augmaint-parameter-master" where is_latest is not false and is_active is not false order by equipment_id, parameter_name
"@
  threshold = @"
select equipment_id, model_name, parameter_display_name, alert_type, dynamic_check, value_of_parameter, trigger_tag,
       trigger_tag_condition, trigger_tag_value, frequency_or_delay, value, connected_data, element
from public."iot-augmaint-threshold-master" where is_latest is not false order by equipment_id, element, parameter_display_name
"@
  lifecycle = @"
select equipment_id, equipment_name, zone_name, station_name, component_family_name, component_name, item_code, count_type,
       replacement_schedule_type, is_replacement_required, replacement_overdue, replacement_due_alarm_percentage, replacement_due,
       is_maintenance_required, maintenance_schedule_type, maintenance_overdue, maintenance_due_alarm_percentage, maintenance_due,
       average_usage_per_day, shop_name
from public.iot_clm_component_master where available_in_current_master is not false order by equipment_id, component_family_name, component_name
"@
}
$meta = [ordered]@{ exported_at = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ'); source = 'Augmaint PROD (rds-tunnel, read-only)'; files = [ordered]@{} }
foreach ($k in $q.Keys) {
  $f = Join-Path $out "$k.csv"
  & rds-tunnel query augmaint -Sql $q[$k] -Csv 2>$null | Set-Content -Encoding utf8 $f
  $rows = [Math]::Max(0, (Get-Content $f | Measure-Object -Line).Lines - 1)
  $meta.files[$k] = $rows
  "{0,-10} {1,8} rows -> {2}" -f $k, $rows, $f
}
$meta | ConvertTo-Json | Set-Content -Encoding utf8 (Join-Path $out '_export.json')
