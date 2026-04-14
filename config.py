import os
import warnings
from dotenv import load_dotenv

load_dotenv(override=True)

# Core
FLASK_ENV = os.getenv("FLASK_ENV", "development")
_raw_secret = os.getenv("SECRET_KEY", "").strip()
if not _raw_secret:
    if FLASK_ENV == "production":
        raise RuntimeError("SECRET_KEY must be set in production. Add it to your .env file.")
    warnings.warn(
        "SECRET_KEY is not set — using an insecure fallback. Set SECRET_KEY in .env before deploying.",
        stacklevel=2,
    )
    _raw_secret = "rfq-dev-INSECURE-DO-NOT-USE-IN-PROD"
SECRET_KEY = _raw_secret

# API authentication key for /run-once and other protected endpoints
API_KEY = os.getenv("API_KEY", "").strip()
if not API_KEY and FLASK_ENV == "production":
    raise RuntimeError("API_KEY must be set in production. Add it to your .env file.")

BASE_URL = os.getenv("BASE_URL", "http://localhost:5000")

# DB
DATABASE_URL = os.getenv("DATABASE_URL")

# Graph
RFQ_MAILBOX = os.getenv("RFQ_MAILBOX", "rfq@millenniumsemi.com")
TENANT_ID = os.getenv("TENANT_ID")
CLIENT_ID = os.getenv("CLIENT_ID")
CLIENT_SECRET = os.getenv("CLIENT_SECRET")
AUTHORITY = os.getenv("AUTHORITY") or (f"https://login.microsoftonline.com/{TENANT_ID}" if TENANT_ID else None)
GRAPH_SCOPE = os.getenv("GRAPH_SCOPE", "https://graph.microsoft.com/.default")
MAIL_FOLDER = os.getenv("MAIL_FOLDER", "Inbox")
MAIL_FETCH_TOP = int(os.getenv("MAIL_FETCH_TOP", "100"))
MAIL_SUBJECT_FILTER = os.getenv("MAIL_SUBJECT_FILTER", "")

# -------------------------
# SFDC namespace helper
# -------------------------
def _norm_ns(ns: str) -> str:
    ns = (ns or "").strip()
    if not ns:
        return ""
    # allow values like "msipl" or "msipl__"
    if ns.endswith("__"):
        return ns
    return ns + "__"

def _ns_prefix(ns: str, api_name: str) -> str:
    """
    Prefix object/field API name with namespace if:
      - namespace is set
      - api_name is not already namespaced
      - api_name is not a standard object/field (we won't try to detect that here)
    """
    ns = _norm_ns(ns)
    api_name = (api_name or "").strip()
    if not ns or not api_name:
        return api_name
    if api_name.startswith(ns):
        return api_name
    return ns + api_name

SFDC_NAMESPACE = _norm_ns(os.getenv("SFDC_NAMESPACE", ""))  # optional; e.g. msipl__


# SFDC
ENABLE_SFDC = os.getenv("ENABLE_SFDC", "false").lower() in ("1", "true", "yes", "y")
SFDC_LOGIN_URL = os.getenv("SFDC_LOGIN_URL", "https://login.salesforce.com").rstrip("/")
SFDC_CLIENT_ID = os.getenv("SFDC_CLIENT_ID")
SFDC_USERNAME = os.getenv("SFDC_USERNAME")
SFDC_PRIVATE_KEY_PATH = os.getenv("SFDC_PRIVATE_KEY_PATH")
SFDC_API_VERSION = os.getenv("SFDC_API_VERSION", "60.0")
SFDC_LEAD_OBJECT = os.getenv("SFDC_LEAD_OBJECT", "Lead").strip()



# Lead external id field
# If your org uses namespace, set SFDC_LEAD_EXT_ID_FIELD="msipl__RFQ_ID__c" OR set SFDC_NAMESPACE="msipl__"
SFDC_LEAD_EXT_ID_FIELD = os.getenv("SFDC_LEAD_EXT_ID_FIELD", "RFQ_External_Id__c").strip()
SFDC_LEAD_EXT_ID_FIELD = _ns_prefix(SFDC_NAMESPACE, SFDC_LEAD_EXT_ID_FIELD) if SFDC_NAMESPACE else SFDC_LEAD_EXT_ID_FIELD

# RFQ Lines
SFDC_CREATE_LINES = os.getenv("SFDC_CREATE_LINES", "false").lower() in ("1", "true", "yes", "y")

SFDC_LINE_OBJECT = os.getenv("SFDC_LINE_OBJECT", "Lead_RFQ_Line__c").strip()
SFDC_LINE_OBJECT = _ns_prefix(SFDC_NAMESPACE, SFDC_LINE_OBJECT) if SFDC_NAMESPACE else SFDC_LINE_OBJECT

SFDC_LINE_EXT_ID_FIELD = os.getenv("SFDC_LINE_EXT_ID_FIELD", "RFQ_Line_Key__c").strip()
SFDC_LINE_EXT_ID_FIELD = _ns_prefix(SFDC_NAMESPACE, SFDC_LINE_EXT_ID_FIELD) if SFDC_NAMESPACE else SFDC_LINE_EXT_ID_FIELD

SFDC_LINE_LEAD_LOOKUP_FIELD = os.getenv("SFDC_LINE_LEAD_LOOKUP_FIELD", "Lead__c").strip()
SFDC_LINE_LEAD_LOOKUP_FIELD = _ns_prefix(SFDC_NAMESPACE, SFDC_LINE_LEAD_LOOKUP_FIELD) if SFDC_NAMESPACE else SFDC_LINE_LEAD_LOOKUP_FIELD

ENABLE_SFDC_FILES = os.getenv("ENABLE_SFDC_FILES", "false").lower() in ("1", "true", "yes", "y")

# Shared constants (single source of truth — do NOT hard-code these in individual modules)
INTERNAL_DOMAIN = os.getenv("INTERNAL_DOMAIN", "millenniumsemi.com").strip().lower()
LOG_PATH = os.getenv("LOG_PATH", os.path.join("logs", "debug.log"))
SFDC_DEFAULT_APPLICATION_ID = os.getenv("SFDC_DEFAULT_APPLICATION_ID", "").strip()
