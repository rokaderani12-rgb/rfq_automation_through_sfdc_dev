# RFQ Automation — Complete Deployment Guide
### Windows Azure VM · Production + Development Environment

---

## Table of Contents

1. [Architecture Overview](#1-architecture-overview)
2. [What You Need Before Starting](#2-what-you-need-before-starting)
3. [Part A — Azure Portal Setup](#3-part-a--azure-portal-setup)
4. [Part B — VM Prerequisites](#4-part-b--vm-prerequisites)
5. [Part C — PostgreSQL Database](#5-part-c--postgresql-database)
6. [Part D — Deploy the Application](#6-part-d--deploy-the-application)
7. [Part E — Configure .env (All Settings Explained)](#7-part-e--configure-env-all-settings-explained)
8. [Part F — Transfer the Salesforce Private Key](#8-part-f--transfer-the-salesforce-private-key)
9. [Part G — Initialise the Database](#9-part-g--initialise-the-database)
10. [Part H — Install NSSM and Create Windows Services](#10-part-h--install-nssm-and-create-windows-services)
11. [Part I — Windows Firewall](#11-part-i--windows-firewall)
12. [Part J — Verify Everything Works](#12-part-j--verify-everything-works)
13. [Automated Deployment (deploy.ps1)](#13-automated-deployment-deployps1)
14. [Development Environment Setup](#14-development-environment-setup)
15. [Day-to-Day Operations](#15-day-to-day-operations)
16. [Updating the Application](#16-updating-the-application)
17. [Troubleshooting](#17-troubleshooting)

---

## 1. Architecture Overview

```
┌─────────────────────────────────────────────────────────────┐
│                    Azure Windows VM                         │
│                                                             │
│   ┌──────────────┐      ┌──────────────────────────────┐   │
│   │  rfq-api     │      │  rfq-cron                    │   │
│   │  (Service)   │      │  (Service)                   │   │
│   │              │      │                              │   │
│   │  Waitress    │      │  fetch_rfq_cron.py           │   │
│   │  Port 5000   │      │  Polls inbox every N minutes │   │
│   └──────┬───────┘      └──────────────────────────────┘   │
│          │                        │                         │
│          │              ┌─────────▼──────────┐             │
│          │              │  PostgreSQL         │             │
│          │              │  rfq_automation_prod│             │
│          └──────────────►  localhost:5432     │             │
│                         └────────────────────┘             │
└─────────────────────────────────────────────────────────────┘
         │                         │
         ▼                         ▼
  Microsoft Graph API       Salesforce (SFDC)
  (Outlook / Exchange)      (Leads, Line Items)
```

**Two Windows Services run permanently:**

| Service | What it does | Entry point |
|---|---|---|
| `rfq-api` | REST API — `/health`, `/run-once` | `waitress-serve run:app` |
| `rfq-cron` | Polls inbox, parses RFQs, pushes to SFDC | `python fetch_rfq_cron.py` |

---

## 2. What You Need Before Starting

Collect these values before you begin. You will be asked for each one.

### Azure / Microsoft Graph

| Value | Where to find it |
|---|---|
| **TENANT_ID** | Azure Portal → Azure Active Directory → Overview → Tenant ID |
| **CLIENT_ID** | Azure Portal → App Registrations → your app → Application (client) ID |
| **CLIENT_SECRET** | Azure Portal → App Registrations → your app → Certificates & secrets → **create a new one** |
| **RFQ_MAILBOX** | The email address your team forwards RFQs to (e.g. `rfq@yourcompany.com`) |

> ⚠️ **Create a new CLIENT_SECRET.** The old one was present in the git repository
> history and must be considered compromised. Rotate it before deploying.

### Salesforce

| Value | Where to find it |
|---|---|
| **SFDC_CLIENT_ID** | Salesforce Setup → App Manager → your Connected App → Consumer Key |
| **SFDC_USERNAME** | The Salesforce username used for JWT auth (e.g. `admin@yourorg.com`) |
| **salesforce_private.key** | The private key file from your Salesforce JWT setup (in `secrets/` folder on your dev machine) |

### Database

You have two options — choose one:

- **Option A — Local PostgreSQL on the VM** *(simpler, no extra cost)*
  — You just need to pick a password for the `rfq_user` database account.

- **Option B — Azure Database for PostgreSQL** *(managed, auto-backup)*
  — You need the full connection string from the Azure portal.

---

## 3. Part A — Azure Portal Setup

### 3.1 Open Port 5000 in the Network Security Group (NSG)

The app runs on port 5000. Azure blocks all ports by default.

1. Go to **Azure Portal** → **Virtual Machines** → click your VM
2. In the left sidebar click **Networking**
3. Click **Add inbound port rule**
4. Fill in:
   - **Source:** Any (or restrict to your office IP for extra security)
   - **Destination port ranges:** `5000`
   - **Protocol:** TCP
   - **Action:** Allow
   - **Name:** `RFQ-App-5000`
5. Click **Add**

> You can restrict this to specific IPs later once you confirm everything works.

### 3.2 Note the VM's Public IP Address

On the same VM page, find **Public IP address** — you will need this for `BASE_URL`.

---

## 4. Part B — VM Prerequisites

Connect to your Azure VM via **Remote Desktop (RDP)**.

Once inside, open **PowerShell as Administrator**:
- Press the `Windows` key
- Type `PowerShell`
- Right-click → **Run as Administrator**

### 4.1 Allow PowerShell scripts to run (one-time)

```powershell
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope LocalMachine -Force
```

### 4.2 Install Python 3.11

Check if Python is already installed:

```powershell
python --version
```

If you see `Python 3.11.x` or higher — skip to step 4.3.

If not installed:
1. Open this URL in the VM's browser:
   `https://www.python.org/downloads/release/python-3119/`
2. Download **Windows installer (64-bit)**
3. Run the installer
4. **Tick "Add Python to PATH"** at the bottom of the first screen
5. Click **Install Now**
6. After install, close and reopen PowerShell as Administrator
7. Verify: `python --version`

### 4.3 Install Git

Check if Git is already installed:

```powershell
git --version
```

If not installed:
1. Open: `https://git-scm.com/download/win`
2. Download and run the installer
3. Keep all default settings and click through
4. After install, close and reopen PowerShell as Administrator
5. Verify: `git --version`

---

## 5. Part C — PostgreSQL Database

### Option A — Install PostgreSQL locally on the VM (recommended)

1. Open `https://www.enterprisedb.com/downloads/postgres-postgresql-downloads`
2. Download **PostgreSQL 16** for Windows x86-64
3. Run the installer:
   - Installation directory: keep default
   - Components: keep all ticked
   - Data directory: keep default
   - **Set a password for the `postgres` superuser** — write this down, you will need it
   - Port: `5432` (default)
   - Locale: keep default
4. Click through to finish. Uncheck "Launch Stack Builder" at the end.

After install, create the application database. Open **PowerShell as Administrator** and run:

```powershell
# Add PostgreSQL to PATH (adjust version if needed)
$env:PATH = "C:\Program Files\PostgreSQL\16\bin;$env:PATH"

# Connect as postgres superuser (it will ask for the password you set)
psql -U postgres
```

Inside the `psql` prompt, paste these commands:

```sql
CREATE USER rfq_user WITH PASSWORD 'YourChosenPassword123!';
CREATE DATABASE rfq_automation_prod OWNER rfq_user;
GRANT ALL PRIVILEGES ON DATABASE rfq_automation_prod TO rfq_user;
\q
```

Replace `YourChosenPassword123!` with a strong password you choose. Note it down — you will put it in `.env`.

Your `DATABASE_URL` will be:
```
postgresql+psycopg2://rfq_user:YourChosenPassword123!@localhost:5432/rfq_automation_prod
```

### Option B — Azure Database for PostgreSQL

1. Go to **Azure Portal** → **Azure Database for PostgreSQL**
2. Copy the connection string from **Connection strings** tab
3. It will look like:
   ```
   postgresql+psycopg2://rfq_user@yourserver:password@yourserver.postgres.database.azure.com:5432/rfq_automation_prod
   ```
4. Make sure port 5432 is open between the VM and the database server in the NSG.

---

## 6. Part D — Deploy the Application

All commands below run in **PowerShell as Administrator** on the VM.

### 6.1 Create the app directory

```powershell
New-Item -ItemType Directory -Path "C:\apps\rfq" -Force
```

### 6.2 Clone the repository

```powershell
git clone https://github.com/rokaderani12-rgb/rfq_automation_through_sfdc_dev.git C:\apps\rfq
```

### 6.3 Go into the app folder

```powershell
Set-Location C:\apps\rfq
```

### 6.4 Create the Python virtual environment

```powershell
python -m venv venv
```

### 6.5 Install all Python dependencies

```powershell
.\venv\Scripts\pip.exe install --upgrade pip
.\venv\Scripts\pip.exe install -r requirements.txt
```

This installs Flask, Waitress, SQLAlchemy, MSAL, and all other packages.
It will take 1–2 minutes.

### 6.6 Create required directories

```powershell
New-Item -ItemType Directory -Path "C:\apps\rfq\logs"    -Force
New-Item -ItemType Directory -Path "C:\apps\rfq\secrets" -Force
```

---

## 7. Part E — Configure .env (All Settings Explained)

The `.env` file holds all secrets and configuration. It is **never in git**.

Create it by running this in PowerShell:

```powershell
notepad C:\apps\rfq\.env
```

Notepad will open a blank file. Paste the entire block below, then **replace every placeholder** with your real values:

```ini
# ═══════════════════════════════════════════════
#  RFQ Automation — Production Configuration
#  DO NOT commit this file to git.
# ═══════════════════════════════════════════════

# ── Core ────────────────────────────────────────
FLASK_ENV=production
FLASK_HOST=0.0.0.0
FLASK_PORT=5000

# Generate with: python -c "import secrets; print(secrets.token_hex(32))"
SECRET_KEY=REPLACE_WITH_64_CHARACTER_HEX_STRING
API_KEY=REPLACE_WITH_64_CHARACTER_HEX_STRING

BASE_URL=http://YOUR_VM_PUBLIC_IP:5000
LOG_PATH=logs/app.log

# ── Database ────────────────────────────────────
# Option A (local): postgresql+psycopg2://rfq_user:PASSWORD@localhost:5432/rfq_automation_prod
# Option B (Azure): postgresql+psycopg2://USER@SERVER:PASSWORD@SERVER.postgres.database.azure.com:5432/DB
DATABASE_URL=postgresql+psycopg2://rfq_user:YourChosenPassword123!@localhost:5432/rfq_automation_prod

# ── Microsoft Graph (Email) ─────────────────────
RFQ_MAILBOX=rfq@millenniumsemi.com
TENANT_ID=YOUR_AZURE_TENANT_ID
CLIENT_ID=YOUR_AZURE_APP_CLIENT_ID
CLIENT_SECRET=YOUR_NEW_CLIENT_SECRET
AUTHORITY=https://login.microsoftonline.com/YOUR_AZURE_TENANT_ID
GRAPH_SCOPE=https://graph.microsoft.com/.default
MAIL_FOLDER=Inbox
MAIL_FETCH_TOP=50

# ── Salesforce ──────────────────────────────────
ENABLE_SFDC=true
SFDC_LOGIN_URL=https://login.salesforce.com
SFDC_CLIENT_ID=YOUR_SALESFORCE_CONNECTED_APP_CONSUMER_KEY
SFDC_USERNAME=admin@yourorg.com
SFDC_PRIVATE_KEY_PATH=secrets/salesforce_private.key
SFDC_API_VERSION=60.0

# Salesforce object API names
SFDC_LEAD_OBJECT=Lead__c
SFDC_LEAD_EXT_ID_FIELD=RFQ_External_Id__c
SFDC_CREATE_LINES=true
SFDC_LINE_OBJECT=Lead_Line__c
SFDC_LINE_EXT_ID_FIELD=RFQ_Line_Key__c
SFDC_LINE_LEAD_LOOKUP_FIELD=Lead__c
SFDC_DEFAULT_APPLICATION_ID=YOUR_SALESFORCE_APPLICATION_RECORD_ID

# ── File Attachments (optional) ──────────────────
ENABLE_SFDC_FILES=false

# ── Email Polling Interval ───────────────────────
RFQ_FETCH_INTERVAL_MINUTES=1
RFQ_FETCH_RUN_ONCE=0
```

**Save and close Notepad** (Ctrl+S then Ctrl+W).

### Generate SECRET_KEY and API_KEY

Run this in PowerShell to generate both keys:

```powershell
Set-Location C:\apps\rfq
.\venv\Scripts\python.exe -c "import secrets; print('SECRET_KEY =', secrets.token_hex(32)); print('API_KEY    =', secrets.token_hex(32))"
```

Copy the two values printed and paste them into the `.env` file, replacing the placeholders.

### Lock the .env file permissions

```powershell
$acl = Get-Acl "C:\apps\rfq\.env"
$acl.SetAccessRuleProtection($true, $false)
$rule = New-Object System.Security.AccessControl.FileSystemAccessRule(
    $env:USERNAME, "FullControl", "Allow")
$acl.SetAccessRule($rule)
Set-Acl "C:\apps\rfq\.env" $acl
```

---

## 8. Part F — Transfer the Salesforce Private Key

The private key file (`salesforce_private.key`) is excluded from git for security.
You must copy it from your development machine to the VM manually.

### Method 1 — Copy via Remote Desktop (easiest)

1. On your **Windows dev machine**, open File Explorer
2. Navigate to `C:\rfq\dev\secrets\salesforce_private.key`
3. Copy the file (Ctrl+C)
4. Open your **RDP session window**
5. Inside the RDP session, open File Explorer
6. Navigate to `C:\apps\rfq\secrets\`
7. Paste the file (Ctrl+V)

> If clipboard file transfer is not working in RDP:
> - In the RDP connection window, click the top bar → **Connection settings**
> - Go to **Local Resources** → **More** → tick **Drives**
> - Reconnect — your local drives will appear in the VM's File Explorer

### Method 2 — Using PowerShell from dev machine

If your VM has WinRM or SSH enabled, run this on your **dev machine**:

```powershell
Copy-Item "C:\rfq\dev\secrets\salesforce_private.key" `
    -Destination "\\YOUR_VM_IP\C$\apps\rfq\secrets\salesforce_private.key"
```

### Verify the key is in place

Run this on the VM:

```powershell
Test-Path "C:\apps\rfq\secrets\salesforce_private.key"
# Should print: True
```

---

## 9. Part G — Initialise the Database

This creates all the database tables. Run once on first deploy.

```powershell
Set-Location C:\apps\rfq
.\venv\Scripts\python.exe init_db.py
```

Expected output:
```
Tables created successfully.
```

If you see a database connection error, double-check the `DATABASE_URL` in `.env`.

---

## 10. Part H — Install NSSM and Create Windows Services

NSSM (Non-Sucking Service Manager) lets you run Python scripts as proper Windows Services
that start automatically on boot and restart on crash.

### 10.1 Download and install NSSM

```powershell
# Create tools directory
New-Item -ItemType Directory -Path "C:\tools\nssm" -Force

# Download NSSM
Invoke-WebRequest `
    -Uri "https://nssm.cc/release/nssm-2.24.zip" `
    -OutFile "$env:TEMP\nssm.zip" `
    -UseBasicParsing

# Extract
Expand-Archive -Path "$env:TEMP\nssm.zip" -DestinationPath "$env:TEMP\nssm_extract" -Force

# Copy the 64-bit exe
$nssmBin = Get-ChildItem "$env:TEMP\nssm_extract" -Recurse -Filter "nssm.exe" |
           Where-Object { $_.FullName -match "win64" } | Select-Object -First 1
Copy-Item $nssmBin.FullName "C:\tools\nssm\nssm.exe" -Force

# Add to PATH for this session
$env:PATH = "C:\tools\nssm;$env:PATH"

# Verify
nssm version
```

### 10.2 Create Service 1 — rfq-api (Flask API via Waitress)

```powershell
# Install the service
nssm install rfq-api "C:\apps\rfq\venv\Scripts\waitress-serve.exe" `
    "--host=0.0.0.0 --port=5000 --threads=4 run:app"

# Set working directory
nssm set rfq-api AppDirectory "C:\apps\rfq"

# Set environment variable so Python output is not buffered
nssm set rfq-api AppEnvironmentExtra "PYTHONUNBUFFERED=1"

# Log output to files
nssm set rfq-api AppStdout "C:\apps\rfq\logs\rfq-api-stdout.log"
nssm set rfq-api AppStderr "C:\apps\rfq\logs\rfq-api-stderr.log"

# Rotate logs at 10 MB
nssm set rfq-api AppRotateFiles 1
nssm set rfq-api AppRotateBytes 10485760

# Start automatically on boot
nssm set rfq-api Start SERVICE_AUTO_START
```

### 10.3 Create Service 2 — rfq-cron (Email Poller)

```powershell
# Install the service
nssm install rfq-cron "C:\apps\rfq\venv\Scripts\python.exe" "fetch_rfq_cron.py"

# Set working directory
nssm set rfq-cron AppDirectory "C:\apps\rfq"

# Set environment
nssm set rfq-cron AppEnvironmentExtra "PYTHONUNBUFFERED=1"

# Log output to files
nssm set rfq-cron AppStdout "C:\apps\rfq\logs\rfq-cron-stdout.log"
nssm set rfq-cron AppStderr "C:\apps\rfq\logs\rfq-cron-stderr.log"

# Rotate logs at 10 MB
nssm set rfq-cron AppRotateFiles 1
nssm set rfq-cron AppRotateBytes 10485760

# Restart automatically if it crashes
nssm set rfq-cron AppRestartDelay 10000

# Start automatically on boot
nssm set rfq-cron Start SERVICE_AUTO_START
```

### 10.4 Start both services

```powershell
nssm start rfq-api
nssm start rfq-cron
```

### 10.5 Verify services are running

```powershell
Get-Service rfq-api, rfq-cron
```

Expected output:
```
Status   Name       DisplayName
------   ----       -----------
Running  rfq-api    rfq-api
Running  rfq-cron   rfq-cron
```

---

## 11. Part I — Windows Firewall

Allow port 5000 through the Windows Firewall (separate from the Azure NSG rule):

```powershell
New-NetFirewallRule `
    -DisplayName "RFQ App Port 5000" `
    -Direction   Inbound `
    -Protocol    TCP `
    -LocalPort   5000 `
    -Action      Allow
```

Verify the rule was created:

```powershell
Get-NetFirewallRule -DisplayName "RFQ App Port 5000" | Select-Object DisplayName, Enabled, Direction, Action
```

---

## 12. Part J — Verify Everything Works

Run each check in order. Fix any failure before moving to the next.

### 12.1 Health check (on the VM itself)

```powershell
Invoke-WebRequest -Uri "http://localhost:5000/health" -UseBasicParsing
```

Expected:
```
StatusCode : 200
Content    : {"status":"ok"}
```

### 12.2 Health check from your browser

Open a browser on **any machine** and go to:
```
http://YOUR_VM_PUBLIC_IP:5000/health
```

You should see: `{"status":"ok"}`

If this does not work, check:
- Azure NSG port 5000 rule (Part A)
- Windows Firewall rule (Part I)
- `rfq-api` service is Running

### 12.3 Test the run-once endpoint

```powershell
$apiKey = (Get-Content "C:\apps\rfq\.env" | Where-Object { $_ -match "^API_KEY=" }) -replace "API_KEY=",""

Invoke-WebRequest `
    -Uri "http://localhost:5000/run-once" `
    -Method POST `
    -Headers @{ "X-Api-Key" = $apiKey } `
    -UseBasicParsing
```

Expected: JSON response showing `processed`, `leads_upserted`, `errors`.

### 12.4 Check the cron is polling

```powershell
Get-Content "C:\apps\rfq\logs\rfq-cron-stdout.log" -Tail 20
```

You should see log lines showing the cron running its fetch cycle.

### 12.5 Check the app log

```powershell
Get-Content "C:\apps\rfq\logs\app.log" -Tail 30
```

---

## 13. Automated Deployment (deploy.ps1)

Instead of running all the above steps manually, you can use the included `deploy.ps1`
script which automates Phases 1–7 with guided prompts.

On the VM in **PowerShell as Administrator**:

```powershell
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope LocalMachine -Force

Invoke-WebRequest `
    -Uri "https://raw.githubusercontent.com/rokaderani12-rgb/rfq_automation_through_sfdc_dev/main/deploy.ps1" `
    -OutFile "C:\deploy.ps1" `
    -UseBasicParsing

C:\deploy.ps1
```

The script will prompt you for each value and do everything automatically.
Use the manual steps above if you need more control or if the script fails at any point.

---

## 14. Development Environment Setup

Your **development machine** (Windows PC) uses a separate configuration:

### 14.1 Run the dev setup script (one-time)

```powershell
cd C:\rfq\dev
.\setup_windows.ps1
```

This creates the venv, installs packages, and creates a `.env` template if one doesn't exist.

### 14.2 Dev .env settings — key differences from production

Open `C:\rfq\dev\.env` and make sure these are set for development:

```ini
FLASK_ENV=development          # Enables DEBUG logging, disables strict key checks
FLASK_HOST=127.0.0.1           # Only accessible from your own machine
SFDC_LOGIN_URL=https://test.salesforce.com   # Use sandbox, not production
ENABLE_SFDC=false              # Don't push to Salesforce while testing parsing
RFQ_FETCH_RUN_ONCE=1           # Fetch emails once and exit (instead of looping forever)
```

### 14.3 Run the app in development

Two separate terminal windows:

**Terminal 1 — Flask API:**
```powershell
cd C:\rfq\dev
.\venv\Scripts\python.exe run.py
```

**Terminal 2 — Cron (run once):**
```powershell
cd C:\rfq\dev
.\venv\Scripts\python.exe fetch_rfq_cron.py
```

### 14.4 Dev vs Production comparison

| Setting | Development (your PC) | Production (Azure VM) |
|---|---|---|
| `FLASK_ENV` | `development` | `production` |
| `FLASK_HOST` | `127.0.0.1` | `0.0.0.0` |
| `SFDC_LOGIN_URL` | `test.salesforce.com` | `login.salesforce.com` |
| `ENABLE_SFDC` | `false` | `true` |
| `RFQ_FETCH_RUN_ONCE` | `1` | `0` |
| `SECRET_KEY` | anything | 32-byte hex (enforced) |
| `API_KEY` | anything | 32-byte hex (enforced) |
| `DATABASE_URL` | `rfq_automation_dev` | `rfq_automation_prod` |
| Log level | DEBUG | INFO |
| App started by | You manually | Windows Service (auto on boot) |

---

## 15. Day-to-Day Operations

All commands run on the **Azure VM** in PowerShell.

### Start / Stop / Restart services

```powershell
# Check status
Get-Service rfq-api, rfq-cron

# Restart both (e.g. after changing .env)
Restart-Service rfq-api, rfq-cron

# Stop both
Stop-Service rfq-api, rfq-cron

# Start both
Start-Service rfq-api, rfq-cron
```

### Watch live logs

```powershell
# API logs
Get-Content C:\apps\rfq\logs\rfq-api-stdout.log -Wait -Tail 50

# Cron logs
Get-Content C:\apps\rfq\logs\rfq-cron-stdout.log -Wait -Tail 50

# App log (structured, includes all modules)
Get-Content C:\apps\rfq\logs\app.log -Wait -Tail 50
```

### Manually trigger one email-fetch cycle (without waiting for cron)

```powershell
$apiKey = (Get-Content "C:\apps\rfq\.env" | Where-Object { $_ -match "^API_KEY=" }) -replace "API_KEY=",""

Invoke-WebRequest `
    -Uri "http://localhost:5000/run-once" `
    -Method POST `
    -Headers @{ "X-Api-Key" = $apiKey } `
    -UseBasicParsing | Select-Object -ExpandProperty Content
```

### Change the polling interval

Edit `.env`:
```powershell
notepad C:\apps\rfq\.env
# Change RFQ_FETCH_INTERVAL_MINUTES=5
```

Then restart the cron service:
```powershell
Restart-Service rfq-cron
```

### Rotate a secret (e.g. new CLIENT_SECRET from Azure)

```powershell
notepad C:\apps\rfq\.env
# Update CLIENT_SECRET=new_value
```

Restart both services to pick up the change:
```powershell
Restart-Service rfq-api, rfq-cron
```

---

## 16. Updating the Application

Whenever you push new code from your dev machine:

### Step 1 — On your dev machine: commit and push

```powershell
cd C:\rfq\dev
git add -A
git commit -m "your change description"
git push origin main
```

### Step 2 — On the Azure VM: run the update script

```powershell
C:\apps\rfq\update.ps1
```

The update script does this automatically:
1. Stops both services
2. `git pull origin main`
3. `pip install -r requirements.txt` (picks up any new packages)
4. `python init_db.py` (applies any new DB columns safely)
5. Starts both services
6. Health check

### Manual update (if you prefer step by step)

```powershell
Set-Location C:\apps\rfq

# 1. Stop services
Stop-Service rfq-api, rfq-cron

# 2. Pull latest code
git pull origin main

# 3. Sync packages
.\venv\Scripts\pip.exe install -r requirements.txt

# 4. Apply DB changes
.\venv\Scripts\python.exe init_db.py

# 5. Restart services
Start-Service rfq-api, rfq-cron

# 6. Verify
Get-Service rfq-api, rfq-cron
Invoke-WebRequest -Uri "http://localhost:5000/health" -UseBasicParsing
```

---

## 17. Troubleshooting

### Service won't start

```powershell
# Check what error NSSM captured
Get-Content C:\apps\rfq\logs\rfq-api-stderr.log -Tail 30
Get-Content C:\apps\rfq\logs\rfq-cron-stderr.log -Tail 30

# Also check the app log
Get-Content C:\apps\rfq\logs\app.log -Tail 30
```

**Common causes:**

| Error message | Fix |
|---|---|
| `SECRET_KEY must be set` | Add `SECRET_KEY` to `.env` |
| `API_KEY must be set` | Add `API_KEY` to `.env` |
| `could not connect to server` | Check PostgreSQL is running: `Get-Service postgresql*` |
| `SFDC_PRIVATE_KEY_PATH not set` | Check `SFDC_PRIVATE_KEY_PATH` in `.env` and that the file exists |
| `ModuleNotFoundError` | Run `.\venv\Scripts\pip.exe install -r requirements.txt` again |
| `Access is denied` | Run PowerShell as Administrator |

### Health endpoint returns nothing / connection refused

```powershell
# Is the service actually running?
Get-Service rfq-api

# Is anything listening on port 5000?
netstat -ano | findstr ":5000"

# Is Windows Firewall blocking it?
Get-NetFirewallRule -DisplayName "RFQ App Port 5000"
```

### Emails not being processed

```powershell
# Watch the cron log live
Get-Content C:\apps\rfq\logs\rfq-cron-stdout.log -Wait -Tail 50
```

Check for:
- `GRAPH TOKEN ERROR` → CLIENT_SECRET is wrong or expired
- `Missing CLIENT_ID / CLIENT_SECRET` → check `.env`
- `isRead eq false` returns 0 messages → no unread emails in the mailbox

### Salesforce upsert failing

```powershell
Get-Content C:\apps\rfq\logs\app.log -Tail 50 | Select-String "sfdc|SFDC|salesforce"
```

Check for:
- `SFDC token request failed` → private key or CLIENT_ID wrong
- `Lead upsert failed` → field API names in `.env` may not match your org

### Database errors

```powershell
# Test connection manually
.\venv\Scripts\python.exe -c "
import os; from dotenv import load_dotenv; load_dotenv()
from sqlalchemy import create_engine, text
e = create_engine(os.getenv('DATABASE_URL'))
with e.connect() as c: print(c.execute(text('SELECT 1')).scalar())
print('DB connection OK')
"
```

### Reopen NSSM GUI to edit a service

```powershell
C:\tools\nssm\nssm.exe edit rfq-api
C:\tools\nssm\nssm.exe edit rfq-cron
```

### Completely reinstall a service

```powershell
$NSSM = "C:\tools\nssm\nssm.exe"
& $NSSM stop  rfq-api confirm
& $NSSM remove rfq-api confirm
# Then re-run the nssm install commands from Part H
```

---

## Quick Reference Card

```
App directory    : C:\apps\rfq\
Virtual env      : C:\apps\rfq\venv\
Configuration    : C:\apps\rfq\.env
Salesforce key   : C:\apps\rfq\secrets\salesforce_private.key
Logs             : C:\apps\rfq\logs\
NSSM             : C:\tools\nssm\nssm.exe

Services         : rfq-api  (Waitress, port 5000)
                   rfq-cron (email poller)

Health check     : GET  http://localhost:5000/health
Manual trigger   : POST http://localhost:5000/run-once
                   Header: X-Api-Key: <your API_KEY from .env>

Update app       : C:\apps\rfq\update.ps1
View API logs    : Get-Content C:\apps\rfq\logs\rfq-api-stdout.log -Wait -Tail 50
View cron logs   : Get-Content C:\apps\rfq\logs\rfq-cron-stdout.log -Wait -Tail 50
```
