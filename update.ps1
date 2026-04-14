# ==============================================================
#  RFQ Automation - Update / Redeploy Script
#  Run whenever you push new code and want the server to pick it up.
#  Run as Administrator in PowerShell.
# ==============================================================

#Requires -RunAsAdministrator
$ErrorActionPreference = "Stop"

$APP_DIR = "C:\apps\rfq"
$NSSM_EXE = "C:\tools\nssm\nssm.exe"
$PY  = "$APP_DIR\venv\Scripts\python.exe"
$PIP = "$APP_DIR\venv\Scripts\pip.exe"
$SVC_API  = "rfq-api"
$SVC_CRON = "rfq-cron"

function OK   ($m) { Write-Host "  [OK] $m" -ForegroundColor Green  }
function Info ($m) { Write-Host "  $m"       -ForegroundColor Cyan   }
function Warn ($m) { Write-Host "  [!] $m"   -ForegroundColor Yellow }

Write-Host ""
Write-Host "  RFQ Automation — Update" -ForegroundColor White
Write-Host "  ───────────────────────" -ForegroundColor DarkCyan

Set-Location $APP_DIR

# 1. Stop services
Info "Stopping services..."
foreach ($svc in @($SVC_API, $SVC_CRON)) {
    $s = Get-Service -Name $svc -ErrorAction SilentlyContinue
    if ($s -and $s.Status -eq "Running") {
        & $NSSM_EXE stop $svc confirm 2>$null
        OK "Stopped: $svc"
    }
}

# 2. Pull latest code
Info "Pulling latest code from GitHub..."
git pull origin main
OK "Code updated"

# 3. Install any new/changed dependencies
Info "Syncing dependencies..."
& $PIP install -r requirements.txt --quiet
OK "Dependencies synced"

# 4. Run DB migrations (safe — only applies changes, won't drop data)
Info "Applying database changes..."
& $PY init_db.py
OK "Database up to date"

# 5. Restart services
Info "Restarting services..."
foreach ($svc in @($SVC_API, $SVC_CRON)) {
    & $NSSM_EXE start $svc 2>$null
    Start-Sleep -Seconds 2
    $s = Get-Service -Name $svc
    if ($s.Status -eq "Running") { OK "$svc running" }
    else { Warn "$svc did not start — check $APP_DIR\logs\" }
}

# 6. Health check
Start-Sleep -Seconds 3
try {
    $r = Invoke-WebRequest -Uri "http://localhost:5000/health" -UseBasicParsing -TimeoutSec 8
    OK "Health check: $($r.Content)"
} catch {
    Warn "Health check failed — app may still be warming up."
}

Write-Host ""
OK "Update complete."
Write-Host "  Live logs:  Get-Content $APP_DIR\logs\rfq-api-stdout.log -Wait -Tail 50" -ForegroundColor Gray
Write-Host ""
