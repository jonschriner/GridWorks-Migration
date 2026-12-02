<#
 Unattended extraction loop. No prompts, no VS Code, no mouse input.
 Prereqs (one time):
   setx SMARTSHEET_TOKEN "<token>"        # persists for future sessions (user env var)
   python scripts\ui_login.py             # saves auth\smartsheet_state.json
 Run:    powershell -ExecutionPolicy Bypass -File scripts\run_extraction.ps1 -WorkspaceId 66900043
 24x7:   register as a Scheduled Task (see end of file) - it resumes where it stopped.
#>
param(
  [Parameter(Mandatory=$true)][string]$WorkspaceId,
  [switch]$SkipApi,
  [int]$MaxPasses = 20,
  [string]$Python = 'python'
)
$ErrorActionPreference = 'Continue'
Set-Location (Split-Path $PSScriptRoot -Parent)
New-Item -ItemType Directory -Force logs | Out-Null
$log = "logs\extraction_$WorkspaceId.log"
function Log($m) { "$(Get-Date -Format s) $m" | Tee-Object -FilePath $log -Append }

if (-not $env:SMARTSHEET_TOKEN) {
  $env:SMARTSHEET_TOKEN = [Environment]::GetEnvironmentVariable('SMARTSHEET_TOKEN','User')
}
if (-not $SkipApi) {
  if (-not $env:SMARTSHEET_TOKEN) { Log 'SMARTSHEET_TOKEN missing'; exit 1 }
  Log 'API export (sheets, automation, sharing, summary)'
  & $Python scripts\smartsheet_sample_export.py --workspace-id $WorkspaceId 2>&1 | Tee-Object -FilePath $log -Append
  Log 'API extras (filters, publish, attachments+files, reports, dashboards, workspace tree)'
  & $Python scripts\smartsheet_sample_export_extras.py --workspace-id $WorkspaceId --download 2>&1 | Tee-Object -FilePath $log -Append
}

& $Python scripts\ui_extract.py targets --workspace-id $WorkspaceId 2>&1 | Tee-Object -FilePath $log -Append
$targets = "sample_export\$WorkspaceId\ui_targets.csv"
$relogins = 0
for ($i = 1; $i -le $MaxPasses; $i++) {
  Log "UI pass $i"
  & $Python scripts\ui_extract.py run --targets $targets 2>&1 | Tee-Object -FilePath $log -Append
  $rc = $LASTEXITCODE
  if ($rc -eq 0) { Log 'UI capture complete'; exit 0 }
  if ($rc -eq 3) {
    # Smartsheet sessions last under a day; the persistent Edge profile re-authenticates silently via Microsoft SSO
    if ($relogins -ge 5) { Log 'Session expired repeatedly; run scripts\ui_login.py interactively'; exit 3 }
    $relogins++
    Log "Session expired: silent re-login ($relogins)"
    & $Python scripts\ui_login.py 2>&1 | Tee-Object -FilePath $log -Append
    if ($LASTEXITCODE -ne 0) { Log 'Silent re-login failed; run scripts\ui_login.py interactively'; exit 3 }
    continue
  }
  Start-Sleep -Seconds 60   # failures are retried on the next pass; finished sheets are skipped
}
Log 'Stopped after max passes; see sample_export\<ws>\ui_errors.log'
exit 2

<# Scheduled Task example (run once, elevated not required):
 $a = New-ScheduledTaskAction -Execute powershell.exe -Argument '-NoProfile -ExecutionPolicy Bypass -File "<project>\scripts\run_extraction.ps1" -WorkspaceId 66900043'
 $t = New-ScheduledTaskTrigger -Daily -At 1am
 Register-ScheduledTask -TaskName SmartsheetExtraction -Action $a -Trigger $t
#>
