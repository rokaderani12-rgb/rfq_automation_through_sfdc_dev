# ==============================================================
#  RFQ Automation - LOCAL DEVELOPMENT Setup (Windows)
#  Run once to set up your dev environment.
#  No admin rights needed.
# ==============================================================

$ErrorActionPreference = "Stop"

function OK   ($m) { Write-Host "  [OK] $m" -ForegroundColor Green  }
function Info ($m) { Write-Host "  $m"       -ForegroundColor Cyan   }
function Warn ($m) { Write-Host "  [!] $m"   -ForegroundColor Yellow }

Write-Host ""
Write-Host "  RFQ Automation — Dev Setup" -ForegroundColor White
Write-Host "  ───────────────────────────" -ForegroundColor DarkCyan

# 1. Virtual environment
if (-not (Test-Path "venv\Scripts\python.exe")) {
    Info "Creating virtual environment..."
    python -m venv venv
    OK "Virtual environment created"
} else {
    OK "Virtual environment already exists"
}

# 2. Dependencies
Info "Installing dependencies..."
.\venv\Scripts\pip.exe install --upgrade pip --quiet
.\venv\Scripts\pip.exe install -r requirements.txt --quiet
OK "Dependencies installed"

# 3. Directories
foreach ($d in @("logs", "secrets")) {
    if (-not (Test-Path $d)) {
        New-Item -ItemType Directory -Path $d | Out-Null
    }
}
OK "Directories ready"

# 4. .env template
if (-not (Test-Path ".env")) {
    Warn ".env not found — creating a template. Fill in your credentials."
    @"
# ── Core (dev) ───────────────────────────────────────────────
FLASK_ENV=development
FLASK_HOST=127.0.0.1
FLASK_PORT=5000
SECRET_KEY=dev-secret-change-me
API_KEY=dev-api-key
BASE_URL=http://localhost:5000
LOG_PATH=logs/app.log

# ── Database ────────────────────────────────────────────────
DATABASE_URL=postgresql+psycopg2://rfq_user:password@localhost:5432/rfq_automation_dev

# ── Microsoft Graph ─────────────────────────────────────────
RFQ_MAILBOX=rfq@millenniumsemi.com
TENANT_ID=
CLIENT_ID=
CLIENT_SECRET=
AUTHORITY=https://login.microsoftonline.com/<TENANT_ID>
GRAPH_SCOPE=https://graph.microsoft.com/.default
MAIL_FOLDER=Inbox
MAIL_FETCH_TOP=50

# ── Salesforce (use test.salesforce.com for sandbox) ────────
ENABLE_SFDC=false
SFDC_LOGIN_URL=https://test.salesforce.com
SFDC_CLIENT_ID=
SFDC_USERNAME=
SFDC_PRIVATE_KEY_PATH=secrets/salesforce_private.key
SFDC_API_VERSION=60.0
SFDC_LEAD_OBJECT=Lead__c
SFDC_LEAD_EXT_ID_FIELD=RFQ_External_Id__c
SFDC_CREATE_LINES=true
SFDC_LINE_OBJECT=Lead_Line__c
SFDC_LINE_EXT_ID_FIELD=RFQ_Line_Key__c
SFDC_LINE_LEAD_LOOKUP_FIELD=Lead__c
SFDC_DEFAULT_APPLICATION_ID=

# ── Files / Cron ────────────────────────────────────────────
ENABLE_SFDC_FILES=false
RFQ_FETCH_INTERVAL_MINUTES=1
RFQ_FETCH_RUN_ONCE=1
"@ | Out-File -FilePath ".env" -Encoding utf8 -NoNewline
    Warn "Edit .env now and fill in your credentials before running the app."
} else {
    OK ".env already exists"
}

Write-Host ""
OK "Dev setup complete."
Write-Host ""
Write-Host "  Next steps:" -ForegroundColor DarkCyan
Write-Host "  1. Fill in .env with your credentials" -ForegroundColor Gray
Write-Host "  2. Copy salesforce_private.key to secrets\" -ForegroundColor Gray
Write-Host "  3. Run: .\venv\Scripts\python.exe init_db.py" -ForegroundColor Gray
Write-Host "  4. Run app:  .\venv\Scripts\python.exe run.py" -ForegroundColor Gray
Write-Host "  5. Run cron: .\venv\Scripts\python.exe fetch_rfq_cron.py" -ForegroundColor Gray
Write-Host ""
