# RFQ Automation v1 (Outlook → Postgres → Salesforce Lead)

This project:
1) Reads **unread** emails from `rfq@millenniumsemi.com` using **Microsoft Graph application permissions**
2) Parses RFQ / project fields from email body
3) Stores RFQ + line items into **Postgres (pgAdmin)**
4) Upserts a **Lead** in Salesforce using an **External ID** field (ex: `msipl__RFQ_ID__c`)
5) Optionally upserts **Lead RFQ Line** custom object records

---

## 1) Prerequisites

### A) Install
- Python 3.10+  
- Postgres + pgAdmin

### B) Create database
Create DB: `rfq_automation`

---

## 2) Setup Project Locally (Windows PowerShell)

```powershell
cd C:\Users\msipl-test\Documents\Projects
# unzip this project folder here

python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Copy `.env.example` → `.env` and fill values.

---

## 3) Create Tables

```powershell
python init_db.py
```

Open pgAdmin → database → Schemas → public → Tables  
You should see: `quotes`, `quote_items`

---

## 4) Microsoft Graph Setup Checklist

Azure AD App Registration:
- Application permission: `Mail.Read` (for mailbox), optionally `Mail.ReadBasic`
- Admin consent granted
- Use **client credentials** flow (CLIENT_ID / CLIENT_SECRET)

Mailbox permissions:
- If `rfq@` is shared mailbox, still works with application permissions.

---

## 5) Salesforce Setup Checklist (JWT Bearer)

### A) External Client App / Connected App
- Upload your **public certificate** in the app
- Ensure it is **Enabled**
- Ensure your integration user has API access

### B) Integration User pre-authorization
If you see: `invalid_grant user hasn't approved this consumer`
- In Setup → **OAuth Usage** / **Connected Apps OAuth Usage**
- Add the user / permission set so it is **pre-authorized**

### C) Lead External ID field
Create a custom Text field on Lead:
- Label: RFQ ID
- API Name should be something like: `msipl__RFQ_ID__c`
- Mark it as **External ID** + **Unique**

Update `.env`:
`SFDC_LEAD_EXT_ID_FIELD=msipl__RFQ_ID__c`

---

## 6) Create the fields you requested (Lead)

Create these on **Lead** (Object Manager → Lead → Fields & Relationships → New):

Recommended types:
- End Customer Name: Text(255)
- Annual Quantity: Text(100) or Number (if consistent)
- Stage of Project: Picklist (or Text)
- Application: Text Area
- SOP Date: Date (or Text if formats vary)
- Segment: Picklist/Text
- Equivalent acceptance: Picklist/Text
- Sales Person Name: Text(255)
- Region: Picklist/Text
- Potential: Number / Currency / Text (depends)
- Currency: Picklist (INR/USD/…)
- Confidence: Number (Percent) or Picklist
- Probability: Number (Percent)
- Address: Text Area

> IMPORTANT: API Names should match what you put in `sfdc_mapper.py`, **or** you can change `sfdc_mapper.py` to match your org.
The integration will automatically **ignore fields that do not exist** (it calls `describe` and filters the payload).

---

## 7) Create RFQ Line Item fields (Lead RFQ Line custom object)

Object Manager → Lead RFQ Line → Fields & Relationships → New:
- MPN (Text)
- Target Price (Currency or Text)
- Attachment (Text or Long Text) **(stores filename list)**

For actual file upload, see section 9.

---

## 8) Run

### One-shot poll (cron style)
```powershell
python fetch_rfq_cron.py
```

### Flask API
```powershell
python run.py
```

Then:
- `GET http://127.0.0.1:5000/health`
- `POST http://127.0.0.1:5000/run-once`

---

## 9) Salesforce File Upload (exact REST APIs)

### Create ContentVersion (upload file)
`POST /services/data/vXX.X/sobjects/ContentVersion`

Body (JSON):
- `Title`
- `PathOnClient`
- `VersionData` = base64(file bytes)

Then query ContentDocumentId:
`GET /services/data/vXX.X/query?q=SELECT+ContentDocumentId+FROM+ContentVersion+WHERE+Id='068...'`

Then link it:
`POST /services/data/vXX.X/sobjects/ContentDocumentLink`
Body:
- `ContentDocumentId`
- `LinkedEntityId` (LeadId or LineId)
- `ShareType` ('V')
- `Visibility` ('AllUsers')

The code scaffolding is in: `app/services/sfdc_files.py` and `upload_and_link_files()` inside `sfdc_service.py`.

---

## 10) Where to change mappings

### A) Email parsing patterns
- `app/services/rfq_parser.py` → `_FIELD_PATTERNS`

### B) Database fields
- `app/models.py` (Quote + QuoteItem)
Run `reset_db.py` if you changed models and can drop existing tables.

### C) SFDC field mapping
- `app/services/sfdc_mapper.py` → Lead + Line mapping keys

### D) Lead External ID
- `.env` → `SFDC_LEAD_EXT_ID_FIELD`

---

## Troubleshooting

### Graph: InefficientFilter
We avoid it by filtering only `isRead eq false` in Graph, and doing subject filter in Python.

### Postgres: NUL character error
We deep-clean all strings before insert (see `rfq_saver.py`).

### Salesforce: INVALID_FIELD
The integration calls `describe` and filters payload keys.  
If you still see INVALID_FIELD, the field name is being referenced in upsert URL or in SOQL; check `.env` value for `SFDC_LEAD_EXT_ID_FIELD`.

---
# To get the cert and key : run : openssl req -x509 -sha256 -nodes -days 3650 -newkey rsa:2048 -keyout .\secrets\salesforce_private.key -out .\secrets\salesforce_public.crt -config .\openssl.cnf