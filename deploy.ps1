# ==============================================================
#  RFQ Automation - Windows Server Production Deployment Script
#  Run as Administrator in PowerShell:
#    Right-click PowerShell -> Run as Administrator
#    .\deploy.ps1
# ==============================================================

#Requires -RunAsAdministrator
$ErrorActionPreference = "Stop"
Set-StrictMode -Off

# ── Colours ───────────────────────────────────────────────────
function Info  ($m) { Write-Host "  $m" -ForegroundColor Cyan    }
function OK    ($m) { Write-Host "  [OK] $m" -ForegroundColor Green  }
function Warn  ($m) { Write-Host "  [!]  $m" -ForegroundColor Yellow }
function Err   ($m) { Write-Host "  [X]  $m" -ForegroundColor Red; exit 1 }
function Title ($m) {
    Write-Host ""
    Write-Host "═══════════════════════════════════════════" -ForegroundColor DarkCyan
    Write-Host "  $m" -ForegroundColor White
    Write-Host "═══════════════════════════════════════════" -ForegroundColor DarkCyan
}
function Ask ($prompt) {
    Write-Host "  >> $prompt : " -ForegroundColor Yellow -NoNewline
    return (Read-Host).Trim()
}
function AskSecret ($prompt) {
    Write-Host "  >> $prompt : " -ForegroundColor Yellow -NoNewline
    $ss = Read-Host -AsSecureString
    return [Runtime.InteropServices.Marshal]::PtrToStringAuto(
        [Runtime.InteropServices.Marshal]::SecureStringToBSTR($ss))
}
function Pause-For-User ($msg) {
    Write-Host ""
    Warn $msg
    Write-Host "  Press ENTER when ready..." -ForegroundColor DarkYellow -NoNewline
    Read-Host | Out-Null
}

# ── Config ────────────────────────────────────────────────────
$APP_DIR    = "C:\apps\rfq"
$REPO_URL   = "https://github.com/rokaderani12-rgb/rfq_automation_through_sfdc_dev.git"
$PYTHON_VER = "3.11"
$NSSM_ZIP   = "$env:TEMP\nssm.zip"
$NSSM_DIR   = "C:\tools\nssm"
$NSSM_EXE   = "$NSSM_DIR\nssm.exe"
$SVC_API    = "rfq-api"
$SVC_CRON   = "rfq-cron"


# ╔══════════════════════════════════════════════════════════╗
# ║  PHASE 1 — PREREQUISITES                                ║
# ╚══════════════════════════════════════════════════════════╝
Title "PHASE 1 — Prerequisites"

# --- Python ---
$pythonCmd = $null
foreach ($cmd in @("python", "python3", "py")) {
    try {
        $v = & $cmd --version 2>&1
        if ($v -match "Python 3\.(1[1-9]|[2-9]\d)") {
            $pythonCmd = $cmd; break
        }
    } catch {}
}

if (-not $pythonCmd) {
    Warn "Python 3.11+ not found."
    Info "Opening Python download page..."
    Start-Process "https://www.python.org/downloads/release/python-3119/"
    Pause-For-User "Install Python 3.11. Tick 'Add Python to PATH'. Then come back."
    $pythonCmd = "python"
}
$pyVersion = & $pythonCmd --version
OK "Python: $pyVersion"

# --- Git ---
try {
    $gitV = git --version 2>&1
    OK "Git: $gitV"
} catch {
    Warn "Git not found."
    Info "Opening Git download page..."
    Start-Process "https://git-scm.com/download/win"
    Pause-For-User "Install Git. Keep all defaults. Then come back."
}

# --- NSSM (runs Python as a Windows Service) ---
if (-not (Test-Path $NSSM_EXE)) {
    Info "Downloading NSSM (service manager)..."
    New-Item -ItemType Directory -Path $NSSM_DIR -Force | Out-Null
    $nssmUrl = "https://nssm.cc/release/nssm-2.24.zip"
    Invoke-WebRequest -Uri $nssmUrl -OutFile $NSSM_ZIP -UseBasicParsing
    Expand-Archive -Path $NSSM_ZIP -DestinationPath "$env:TEMP\nssm_extract" -Force
    $nssmBin = Get-ChildItem "$env:TEMP\nssm_extract" -Recurse -Filter "nssm.exe" |
               Where-Object { $_.FullName -match "win64" } |
               Select-Object -First 1
    if (-not $nssmBin) {
        $nssmBin = Get-ChildItem "$env:TEMP\nssm_extract" -Recurse -Filter "nssm.exe" |
                   Select-Object -First 1
    }
    Copy-Item $nssmBin.FullName $NSSM_EXE -Force
    OK "NSSM installed at $NSSM_EXE"
} else {
    OK "NSSM already present"
}

$env:PATH = "$NSSM_DIR;$env:PATH"


# ╔══════════════════════════════════════════════════════════╗
# ║  PHASE 2 — APP SETUP                                    ║
# ╚══════════════════════════════════════════════════════════╝
Title "PHASE 2 — App Setup"

# Stop existing services if running (so we can overwrite files)
foreach ($svc in @($SVC_API, $SVC_CRON)) {
    $s = Get-Service -Name $svc -ErrorAction SilentlyContinue
    if ($s -and $s.Status -eq "Running") {
        Info "Stopping existing service: $svc"
        & $NSSM_EXE stop $svc confirm 2>$null
    }
}

# Clone or pull
if (-not (Test-Path "$APP_DIR\.git")) {
    Info "Cloning repository to $APP_DIR ..."
    New-Item -ItemType Directory -Path $APP_DIR -Force | Out-Null
    git clone $REPO_URL $APP_DIR
    OK "Repository cloned"
} else {
    Info "Repository already exists — pulling latest..."
    Set-Location $APP_DIR
    git pull origin main
    OK "Repository updated"
}

Set-Location $APP_DIR

# Virtual environment
if (-not (Test-Path "$APP_DIR\venv\Scripts\python.exe")) {
    Info "Creating Python virtual environment..."
    & $pythonCmd -m venv venv
    OK "Virtual environment created"
} else {
    OK "Virtual environment already exists"
}

$PY  = "$APP_DIR\venv\Scripts\python.exe"
$PIP = "$APP_DIR\venv\Scripts\pip.exe"

Info "Installing Python dependencies (this may take a minute)..."
& $PIP install --upgrade pip --quiet
& $PIP install -r requirements.txt --quiet
OK "Dependencies installed"

# Create required directories
foreach ($dir in @("logs", "secrets")) {
    New-Item -ItemType Directory -Path "$APP_DIR\$dir" -Force | Out-Null
}
OK "Directories ready"


# ╔══════════════════════════════════════════════════════════╗
# ║  PHASE 3 — CONFIGURATION (.env)                         ║
# ╚══════════════════════════════════════════════════════════╝
Title "PHASE 3 — Configuration"

$envFile = "$APP_DIR\.env"

if (Test-Path $envFile) {
    $overwrite = Ask ".env already exists. Overwrite? (yes/no)"
    if ($overwrite -ne "yes") {
        OK "Keeping existing .env"
        $skipEnv = $true
    }
}

if (-not $skipEnv) {
    Info "I will now ask for each setting. Press ENTER to keep the shown default."
    Write-Host ""

    # Generate strong random keys
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $bytes = New-Object byte[] 32
    $rng.GetBytes($bytes)
    $generatedSecret = [BitConverter]::ToString($bytes) -replace "-",""
    $rng.GetBytes($bytes)
    $generatedApiKey = [BitConverter]::ToString($bytes) -replace "-",""

    # -- Core --
    $secretKey  = Ask "SECRET_KEY [generated: press ENTER to use]"
    if (-not $secretKey) { $secretKey = $generatedSecret.ToLower() }

    $apiKey = Ask "API_KEY [generated: press ENTER to use]"
    if (-not $apiKey) { $apiKey = $generatedApiKey.ToLower() }

    $baseUrl = Ask "BASE_URL (e.g. http://your-vm-ip:5000) [http://localhost:5000]"
    if (-not $baseUrl) { $baseUrl = "http://localhost:5000" }

    # -- Database --
    Write-Host ""
    Info "Database — choose option:"
    Info "  1) Local PostgreSQL on this VM (will create DB for you)"
    Info "  2) Azure Database for PostgreSQL (you provide connection string)"
    $dbChoice = Ask "Enter 1 or 2"

    if ($dbChoice -eq "2") {
        $dbUrl = Ask "DATABASE_URL (full postgresql+psycopg2://... string)"
    } else {
        $dbPass = AskSecret "Choose a password for the local rfq_user DB account"
        $dbUrl = "postgresql+psycopg2://rfq_user:$dbPass@localhost:5432/rfq_automation_prod"
        $script:localDbPass = $dbPass   # save for DB creation later
        $script:useLocalDb  = $true
    }

    # -- Microsoft Graph --
    Write-Host ""
    $rfqMailbox    = Ask "RFQ_MAILBOX email [rfq@millenniumsemi.com]"
    if (-not $rfqMailbox) { $rfqMailbox = "rfq@millenniumsemi.com" }
    $tenantId      = Ask "TENANT_ID (Azure AD Tenant ID)"
    $clientId      = Ask "CLIENT_ID (Azure App Registration ID)"
    $clientSecret  = AskSecret "CLIENT_SECRET (Azure App Registration secret)"
    $mailFolder    = Ask "MAIL_FOLDER [Inbox]"
    if (-not $mailFolder) { $mailFolder = "Inbox" }

    # -- Salesforce --
    Write-Host ""
    $sfdcEnabled   = Ask "ENABLE_SFDC (true/false) [true]"
    if (-not $sfdcEnabled) { $sfdcEnabled = "true" }
    $sfdcLogin     = Ask "SFDC_LOGIN_URL [https://login.salesforce.com]"
    if (-not $sfdcLogin) { $sfdcLogin = "https://login.salesforce.com" }
    $sfdcClientId  = Ask "SFDC_CLIENT_ID (Connected App Consumer Key)"
    $sfdcUsername  = Ask "SFDC_USERNAME (e.g. admin@yourorg.com)"
    $sfdcApiVer    = Ask "SFDC_API_VERSION [60.0]"
    if (-not $sfdcApiVer) { $sfdcApiVer = "60.0" }

    # Salesforce private key
    Write-Host ""
    Warn "You need to copy your Salesforce private key to this VM."
    Info "Expected location: $APP_DIR\secrets\salesforce_private.key"
    $keySource = Ask "Full path to salesforce_private.key on THIS machine (or press ENTER to copy manually later)"
    if ($keySource -and (Test-Path $keySource)) {
        Copy-Item $keySource "$APP_DIR\secrets\salesforce_private.key" -Force
        OK "Private key copied"
    } else {
        Warn "Private key not copied. Place it at: $APP_DIR\secrets\salesforce_private.key"
    }

    # -- SFDC objects --
    Write-Host ""
    $sfdcLeadObj   = Ask "SFDC_LEAD_OBJECT [Lead__c]"
    if (-not $sfdcLeadObj) { $sfdcLeadObj = "Lead__c" }
    $sfdcExtId     = Ask "SFDC_LEAD_EXT_ID_FIELD [RFQ_External_Id__c]"
    if (-not $sfdcExtId) { $sfdcExtId = "RFQ_External_Id__c" }
    $sfdcCreateLines = Ask "SFDC_CREATE_LINES (true/false) [true]"
    if (-not $sfdcCreateLines) { $sfdcCreateLines = "true" }
    $sfdcLineObj   = Ask "SFDC_LINE_OBJECT [Lead_Line__c]"
    if (-not $sfdcLineObj) { $sfdcLineObj = "Lead_Line__c" }
    $sfdcLineExtId = Ask "SFDC_LINE_EXT_ID_FIELD [RFQ_Line_Key__c]"
    if (-not $sfdcLineExtId) { $sfdcLineExtId = "RFQ_Line_Key__c" }
    $sfdcLineLookup = Ask "SFDC_LINE_LEAD_LOOKUP_FIELD [Lead__c]"
    if (-not $sfdcLineLookup) { $sfdcLineLookup = "Lead__c" }
    $sfdcDefaultApp = Ask "SFDC_DEFAULT_APPLICATION_ID (Salesforce record ID)"

    # -- Cron --
    Write-Host ""
    $fetchInterval = Ask "RFQ_FETCH_INTERVAL_MINUTES [1]"
    if (-not $fetchInterval) { $fetchInterval = "1" }

    # Write .env
    $envContent = @"
# ── Core ────────────────────────────────────────────────────
FLASK_ENV=production
FLASK_HOST=0.0.0.0
FLASK_PORT=5000
SECRET_KEY=$secretKey
API_KEY=$apiKey
BASE_URL=$baseUrl
LOG_PATH=logs/app.log

# ── Database ────────────────────────────────────────────────
DATABASE_URL=$dbUrl

# ── Microsoft Graph ─────────────────────────────────────────
RFQ_MAILBOX=$rfqMailbox
TENANT_ID=$tenantId
CLIENT_ID=$clientId
CLIENT_SECRET=$clientSecret
AUTHORITY=https://login.microsoftonline.com/$tenantId
GRAPH_SCOPE=https://graph.microsoft.com/.default
MAIL_FOLDER=$mailFolder
MAIL_FETCH_TOP=50

# ── Salesforce ──────────────────────────────────────────────
ENABLE_SFDC=$sfdcEnabled
SFDC_LOGIN_URL=$sfdcLogin
SFDC_CLIENT_ID=$sfdcClientId
SFDC_USERNAME=$sfdcUsername
SFDC_PRIVATE_KEY_PATH=secrets/salesforce_private.key
SFDC_API_VERSION=$sfdcApiVer

SFDC_LEAD_OBJECT=$sfdcLeadObj
SFDC_LEAD_EXT_ID_FIELD=$sfdcExtId
SFDC_CREATE_LINES=$sfdcCreateLines
SFDC_LINE_OBJECT=$sfdcLineObj
SFDC_LINE_EXT_ID_FIELD=$sfdcLineExtId
SFDC_LINE_LEAD_LOOKUP_FIELD=$sfdcLineLookup
SFDC_DEFAULT_APPLICATION_ID=$sfdcDefaultApp

# ── File Uploads ─────────────────────────────────────────────
ENABLE_SFDC_FILES=false

# ── Cron ────────────────────────────────────────────────────
RFQ_FETCH_INTERVAL_MINUTES=$fetchInterval
RFQ_FETCH_RUN_ONCE=0
"@

    $envContent | Out-File -FilePath $envFile -Encoding utf8 -NoNewline
    # Restrict file permissions (owner read/write only)
    $acl = Get-Acl $envFile
    $acl.SetAccessRuleProtection($true, $false)
    $rule = New-Object System.Security.AccessControl.FileSystemAccessRule(
        $env:USERNAME, "FullControl", "Allow")
    $acl.SetAccessRule($rule)
    Set-Acl $envFile $acl
    OK ".env written and permissions locked"
}


# ╔══════════════════════════════════════════════════════════╗
# ║  PHASE 4 — DATABASE                                     ║
# ╚══════════════════════════════════════════════════════════╝
Title "PHASE 4 — Database"

if ($script:useLocalDb) {
    # Check if PostgreSQL is installed
    $pgPath = @(
        "C:\Program Files\PostgreSQL\16\bin",
        "C:\Program Files\PostgreSQL\15\bin",
        "C:\Program Files\PostgreSQL\14\bin"
    ) | Where-Object { Test-Path $_ } | Select-Object -First 1

    if (-not $pgPath) {
        Warn "PostgreSQL not found on this machine."
        Info "Opening PostgreSQL download page..."
        Start-Process "https://www.enterprisedb.com/downloads/postgres-postgresql-downloads"
        Pause-For-User "Install PostgreSQL 16. Note the postgres superuser password. Then come back."
        $pgPath = @(
            "C:\Program Files\PostgreSQL\16\bin",
            "C:\Program Files\PostgreSQL\15\bin"
        ) | Where-Object { Test-Path $_ } | Select-Object -First 1
    }

    if ($pgPath) {
        $env:PATH = "$pgPath;$env:PATH"
        $pgSuperPass = AskSecret "Enter the postgres superuser password (set during PostgreSQL install)"
        $env:PGPASSWORD = $pgSuperPass

        Info "Creating database user and database..."
        $sqlCommands = @"
DO `$`$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'rfq_user') THEN
    CREATE USER rfq_user WITH PASSWORD '$($script:localDbPass)';
  END IF;
END `$`$;
SELECT 'CREATE DATABASE rfq_automation_prod OWNER rfq_user'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'rfq_automation_prod')\gexec
GRANT ALL PRIVILEGES ON DATABASE rfq_automation_prod TO rfq_user;
"@
        $sqlCommands | psql -U postgres 2>&1
        OK "Database and user created"
        Remove-Item Env:\PGPASSWORD -ErrorAction SilentlyContinue
    } else {
        Warn "Could not find psql.exe. Skipping automatic DB creation."
        Warn "Create DB manually: CREATE DATABASE rfq_automation_prod; CREATE USER rfq_user WITH PASSWORD '...';"
    }
}

Info "Initialising database schema..."
Set-Location $APP_DIR
& $PY init_db.py
if ($LASTEXITCODE -ne 0) {
    Err "Database initialisation failed. Check your DATABASE_URL in .env"
}
OK "Database schema ready"


# ╔══════════════════════════════════════════════════════════╗
# ║  PHASE 5 — WINDOWS SERVICES                             ║
# ╚══════════════════════════════════════════════════════════╝
Title "PHASE 5 — Windows Services"

$waitressExe = "$APP_DIR\venv\Scripts\waitress-serve.exe"

# Helper: create or reconfigure a service
function Set-NssmService {
    param($Name, $Exe, $Args, $Dir)

    $exists = Get-Service -Name $Name -ErrorAction SilentlyContinue
    if ($exists) {
        Info "Reconfiguring existing service: $Name"
        & $NSSM_EXE stop $Name confirm 2>$null
        & $NSSM_EXE remove $Name confirm 2>$null
    }

    & $NSSM_EXE install $Name $Exe $Args
    & $NSSM_EXE set $Name AppDirectory $Dir
    & $NSSM_EXE set $Name AppEnvironmentExtra "PYTHONUNBUFFERED=1"
    & $NSSM_EXE set $Name AppStdout "$Dir\logs\${Name}-stdout.log"
    & $NSSM_EXE set $Name AppStderr "$Dir\logs\${Name}-stderr.log"
    & $NSSM_EXE set $Name AppRotateFiles 1
    & $NSSM_EXE set $Name AppRotateBytes 10485760    # 10 MB
    & $NSSM_EXE set $Name Start SERVICE_AUTO_START
    & $NSSM_EXE set $Name ObjectName LocalSystem
}

# rfq-api  →  waitress-serve --host 0.0.0.0 --port 5000 --threads 4 run:app
Set-NssmService `
    -Name $SVC_API `
    -Exe  $waitressExe `
    -Args "--host=0.0.0.0 --port=5000 --threads=4 run:app" `
    -Dir  $APP_DIR
OK "Service configured: $SVC_API"

# rfq-cron  →  python fetch_rfq_cron.py
Set-NssmService `
    -Name $SVC_CRON `
    -Exe  $PY `
    -Args "fetch_rfq_cron.py" `
    -Dir  $APP_DIR
OK "Service configured: $SVC_CRON"

# Start services
foreach ($svc in @($SVC_API, $SVC_CRON)) {
    Info "Starting $svc ..."
    & $NSSM_EXE start $svc
    Start-Sleep -Seconds 3
    $s = Get-Service -Name $svc -ErrorAction SilentlyContinue
    if ($s.Status -eq "Running") {
        OK "$svc is RUNNING"
    } else {
        Warn "$svc did not start. Check logs at $APP_DIR\logs\"
    }
}


# ╔══════════════════════════════════════════════════════════╗
# ║  PHASE 6 — WINDOWS FIREWALL                             ║
# ╚══════════════════════════════════════════════════════════╝
Title "PHASE 6 — Windows Firewall"

$fwRuleName = "RFQ App Port 5000"
$existing = Get-NetFirewallRule -DisplayName $fwRuleName -ErrorAction SilentlyContinue
if (-not $existing) {
    New-NetFirewallRule `
        -DisplayName $fwRuleName `
        -Direction   Inbound `
        -Protocol    TCP `
        -LocalPort   5000 `
        -Action      Allow | Out-Null
    OK "Firewall rule created: allow TCP 5000 inbound"
} else {
    OK "Firewall rule already exists"
}


# ╔══════════════════════════════════════════════════════════╗
# ║  PHASE 7 — HEALTH CHECK                                 ║
# ╚══════════════════════════════════════════════════════════╝
Title "PHASE 7 — Health Check"

Start-Sleep -Seconds 4
try {
    $resp = Invoke-WebRequest -Uri "http://localhost:5000/health" -UseBasicParsing -TimeoutSec 10
    if ($resp.StatusCode -eq 200) {
        OK "Health check passed: $($resp.Content)"
    } else {
        Warn "Health check returned HTTP $($resp.StatusCode)"
    }
} catch {
    Warn "Health check failed — app may still be starting. Check logs."
    Info "Log location: $APP_DIR\logs\"
}


# ╔══════════════════════════════════════════════════════════╗
# ║  DONE                                                   ║
# ╚══════════════════════════════════════════════════════════╝
Title "DEPLOYMENT COMPLETE"

$vmIp = (Get-NetIPAddress -AddressFamily IPv4 |
         Where-Object { $_.InterfaceAlias -notmatch "Loopback" } |
         Select-Object -First 1).IPAddress

Write-Host ""
Write-Host "  App URL   : http://${vmIp}:5000" -ForegroundColor White
Write-Host "  Health    : http://${vmIp}:5000/health" -ForegroundColor White
Write-Host "  Run-once  : POST http://${vmIp}:5000/run-once  (Header: X-Api-Key: <your key>)" -ForegroundColor White
Write-Host "  Logs      : $APP_DIR\logs\" -ForegroundColor White
Write-Host ""
Write-Host "  To view live logs:" -ForegroundColor DarkCyan
Write-Host "    Get-Content $APP_DIR\logs\rfq-api-stdout.log -Wait -Tail 50" -ForegroundColor Gray
Write-Host "    Get-Content $APP_DIR\logs\rfq-cron-stdout.log -Wait -Tail 50" -ForegroundColor Gray
Write-Host ""
Write-Host "  To manage services:" -ForegroundColor DarkCyan
Write-Host "    Restart-Service rfq-api, rfq-cron" -ForegroundColor Gray
Write-Host "    Get-Service rfq-api, rfq-cron" -ForegroundColor Gray
Write-Host ""

Warn "IMPORTANT — Azure Portal reminder:"
Write-Host "  Open port 5000 in your VM's Network Security Group (NSG) inbound rules." -ForegroundColor Yellow
Write-Host "  Azure Portal -> VM -> Networking -> Add inbound port rule -> Port 5000" -ForegroundColor Yellow
Write-Host ""
