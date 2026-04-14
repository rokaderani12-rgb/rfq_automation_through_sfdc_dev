# sfdc_mapper.py 

from __future__ import annotations

from typing import Dict, Any, List, Optional
import json
import time
import os
import re
from datetime import datetime, date, timezone, timedelta


try:
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None

from app.models import Quote
from config import LOG_PATH, INTERNAL_DOMAIN

def _norm_email(e: Any) -> str:
    return (str(e or "").strip().lower())

_ALLOWED_CURRENCY = {"AUD","GBP","CNY","EUR","INR","JPY","KRW","RUB","SGD","TWD","USD","VND"}

def _norm_currency_iso(v: Any) -> Optional[str]:
    if v is None:
        return None
    s = str(v).strip().upper()
    if "/" in s:
        s = s.split("/", 1)[0].strip()
    mapping = {
        "RUPEE": "INR", "RUPEES": "INR", "RS": "INR",
        "DOLLAR": "USD", "DOLLARS": "USD", "US DOLLAR": "USD",
    }
    s = mapping.get(s, s)
    return s if s in _ALLOWED_CURRENCY else None

def _is_internal_email(e: Any) -> bool:
    em = _norm_email(e)
    return bool(em) and ("@" in em) and em.endswith(f"@{INTERNAL_DOMAIN}")

def _is_external_email(e: Any) -> bool:
    em = _norm_email(e)
    return bool(em) and ("@" in em) and (not em.endswith(f"@{INTERNAL_DOMAIN}"))

def _best_lead_email(q: Quote) -> Optional[str]:
    """
    Rule:
      - Prefer external contact_email
      - Else external customer_email
      - Else external email_from
      - Else fallback to internal contact_email
      - Else fallback to internal customer_email
      - Else fallback to internal email_from
      - Else None
    """
    contact = _norm_email(getattr(q, "contact_email", None))
    customer = _norm_email(getattr(q, "customer_email", None))
    email_from = _norm_email(getattr(q, "email_from", None))

    # External-first
    if _is_external_email(contact):
        return contact
    if _is_external_email(customer):
        return customer
    if _is_external_email(email_from):
        return email_from

    # Fallback to internal (if truly no external exists)
    if _is_internal_email(contact):
        return contact
    if _is_internal_email(customer):
        return customer
    if _is_internal_email(email_from):
        return email_from

    return None

# #region agent log
def _log(hypothesis_id: str, location: str, message: str, data: dict = None):
    try:
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(
                json.dumps(
                    {
                        "sessionId": "debug-session",
                        "runId": "run1",
                        "hypothesisId": hypothesis_id,
                        "location": location,
                        "message": message,
                        "data": data or {},
                        "timestamp": int(time.time() * 1000),
                    }
                )
                + "\n"
            )
    except Exception as e:
        import sys
        print(f"LOG WRITE ERROR: {e}", file=sys.stderr)  # fallback — logging infra not yet ready
# #endregion


# =========================
# HELPERS
# =========================
def _strip_html(s: str) -> str:
    s = s or ""
    s = re.sub(r"(?is)<[^>]+>", " ", s)   # remove tags
    s = s.replace("&nbsp;", " ")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _safe_number(v: Any) -> Optional[float]:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)

    s = _strip_html(str(v)).strip()
    if not s:
        return None

    # support 10K / 2.5K / 1M
    m = re.search(r"(?i)([-+]?\d[\d,]*(?:\.\d+)?)(\s*[kKmM])?\b", s)
    if not m:
        return None

    num = m.group(1).replace(",", "")
    suf = (m.group(2) or "").strip().lower()

    try:
        val = float(num)
        if suf == "k":
            val *= 1000
        elif suf == "m":
            val *= 1_000_000
        return val
    except Exception:
        return None


# ✅ ONLY CHANGE: drop-in replacement for _safe_date (supports MM/DD/YYYY + auto-detect)
def _safe_date(v: Any) -> Optional[str]:
    if v is None:
        return None

    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()

    s = _strip_html(str(v))
    if not s:
        return None

    if s.strip().upper() in {"YES", "NO", "Y", "N", "NA", "N/A"}:
        return None

    # 1) ISO date YYYY-MM-DD
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            datetime.strptime(s, "%Y-%m-%d")
            return s
    except Exception:
        pass

    # normalize separators
    s2 = re.sub(r"\s+", "", s).replace("-", "/").replace(".", "/")

    # 2) MM/DD/YYYY or DD/MM/YYYY (auto-detect)
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{2,4})", s2)
    if m:
        a = int(m.group(1))
        b = int(m.group(2))
        y = int(m.group(3))
        if y < 100:
            y += 2000

        # If either part > 12, that must be the day
        if a > 12 and 1 <= b <= 12:
            dd, mm = a, b               # DD/MM/YYYY
        elif b > 12 and 1 <= a <= 12:
            mm, dd = a, b               # MM/DD/YYYY
        else:
            # Ambiguous: prefer MM/DD/YYYY because SOP is coming in SFDC format
            mm, dd = a, b

        try:
            return date(y, mm, dd).isoformat()
        except Exception:
            return None

    # 3) MM/YYYY (assume day=01)
    m = re.fullmatch(r"(\d{1,2})/(\d{4})", s2)
    if m:
        mm, yyyy = int(m.group(1)), int(m.group(2))
        if 1 <= mm <= 12 and 1900 <= yyyy <= 2100:
            return date(yyyy, mm, 1).isoformat()

    mon_map = {
        "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
        "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12
    }

    m = re.search(r"(\d{1,2})\s*[-/ ]\s*([A-Za-z]{3,4})\s*[-/ ]\s*(\d{4})", s)
    if m:
        dd, mon, yyyy = int(m.group(1)), m.group(2).lower(), int(m.group(3))
        mm = mon_map.get(mon[:3])
        if mm:
            try:
                return date(yyyy, mm, dd).isoformat()
            except Exception:
                return None

    m = re.search(r"([A-Za-z]{3,4})\s*[-/ ]\s*(\d{4})", s)
    if m:
        mon, yyyy = m.group(1).lower(), int(m.group(2))
        mm = mon_map.get(mon[:3])
        if mm:
            try:
                return date(yyyy, mm, 1).isoformat()
            except Exception:
                return None

    return None


def _dt_to_ist_iso(v: Any) -> Optional[str]:
    """
    Convert datetime/date/string to IST ISO8601 with offset (+05:30).
    Rules:
      - None -> None
      - date -> YYYY-MM-DD (no time)
      - datetime naive -> assume UTC
      - datetime aware -> convert to IST
      - string -> try ISO parse; treat trailing 'Z' as UTC
    """
    if v is None:
        return None

    # date (but not datetime)
    if isinstance(v, date) and not isinstance(v, datetime):
        return v.isoformat()

    dt: Optional[datetime] = None

    if isinstance(v, datetime):
        dt = v
    else:
        s = _strip_html(str(v))
        if not s:
            return None
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s)
        except Exception:
            return None

    # Assume naive datetime is UTC
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)

    # Convert to IST
    if ZoneInfo is not None:
        ist = ZoneInfo("Asia/Kolkata")
        dt_ist = dt.astimezone(ist)
    else:
        ist = timezone(timedelta(hours=5, minutes=30))
        dt_ist = dt.astimezone(ist)

    return dt_ist.isoformat(timespec="seconds")


def _email_local_to_name(email: str) -> str:
    if not email or "@" not in email:
        return ""
    local = email.split("@", 1)[0]
    parts = [p for p in re.split(r"[._\-0-9]+", local) if p]
    return " ".join(p.capitalize() for p in parts)[:80]


def _infer_lead_last_name(q: Quote) -> str:
    """
    Rule:
      - If we have an EXTERNAL lead email:
          Prefer q.contact_name only if q.contact_email is external
          Else derive name from that external email local-part
      - If NO external email exists:
          Fall back to internal q.contact_name, else internal email local-part
    """
    best_email = _best_lead_email(q)

    # Case A: external exists
    if _is_external_email(best_email):
        # Use contact_name only if it belongs to external contact_email
        contact_email = _norm_email(getattr(q, "contact_email", None))

        # Use contact_name ONLY when it matches the chosen lead email
        if _is_external_email(best_email) and contact_email and contact_email == _norm_email(best_email):
            cn = getattr(q, "contact_name", None)
            if cn:
                s = str(cn).strip()
                if s:
                    return s[:80]

        # Else derive from the external email itself
        nm = _email_local_to_name(best_email)
        return (nm or "RFQ")[:80]

    # Case B: no external exists -> internal fallback
    cn = getattr(q, "contact_name", None)
    if cn:
        s = str(cn).strip()
        if s:
            return s[:80]

    if best_email:
        return (_email_local_to_name(best_email) or "RFQ")[:80]

    return "RFQ"


def _company_value(q: Quote) -> str:
    best_email = _best_lead_email(q)

    val = getattr(q, "contact_company", None)
    if val:
        s = str(val).strip()
        if s and "@" not in s:
            return s[:255]

    val = getattr(q, "customer_name", None) or getattr(q, "client_name", None) or getattr(q, "end_customer_name", None)
    if val:
        s = str(val).strip()
        if s and "@" not in s:
            return s[:255]

    # derive from email domain
    if best_email and "@" in best_email:
        domain = best_email.split("@", 1)[1].lower().strip()
        if domain and domain != INTERNAL_DOMAIN:
            base = domain.split(".")[0]
            base = re.sub(r"[-_]+", " ", base).strip()
            base = " ".join(w.capitalize() for w in base.split() if w)
            return (base or "Unknown")[:255]

    # internal fallback
    return "Millenniumsemi"


def _lead_email_value(q: Quote) -> Optional[str]:
    return _best_lead_email(q)


def _lead_phone_value(q: Quote) -> Optional[str]:
    p = getattr(q, "contact_mobile", None)
    p = str(p).strip() if p is not None else ""
    return p or None


def _best_source_filename(it: Any) -> Optional[str]:
    """
    LINES: Source File Name requirement.
    - Prefer it.source_file_name if your model ever adds it
    - Else use it.attachment_names (already present) as Source File Name
    """
    v = getattr(it, "source_file_name", None)
    if v is not None:
        s = str(v).strip()
        if s:
            return s
    v2 = getattr(it, "attachment_names", None)
    if v2 is not None:
        s2 = str(v2).strip()
        if s2:
            return s2
    return None
def _dt_to_sfdc_utc_z(v: Any) -> Optional[str]:
    """
    Salesforce DateTime should be sent in UTC in ISO8601 with Z.
    - None -> None
    - datetime naive -> assume UTC
    - datetime aware -> convert to UTC
    - string -> parse ISO, treat trailing Z as UTC
    """
    if v is None:
        return None

    dt: Optional[datetime] = None

    if isinstance(v, datetime):
        dt = v
    else:
        s = _strip_html(str(v))
        if not s:
            return None
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s)
        except Exception:
            return None

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)

    dt_utc = dt.astimezone(timezone.utc)
    return dt_utc.strftime("%Y-%m-%dT%H:%M:%S.000Z")



# =========================
# NAMESPACE HANDLING
# =========================
_DEFAULT_NS = ""

def _detect_namespace_from_quote(q: Quote) -> str:
    ns = getattr(q, "sfdc_namespace", None)
    if isinstance(ns, str) and ns.strip():
        ns = ns.strip()
        if not ns.endswith("__"):
            ns = ns + "__"
        return ns
    return _DEFAULT_NS


def _f(ns: str, api_name_no_ns: str) -> str:
    ns = ns or ""
    return f"{ns}{api_name_no_ns}"


# =========================
# PAYLOAD PRUNING (QPS FIX)
# =========================
def _prune_payload(payload: Dict[str, Any], keep_null_fields: Optional[set] = None) -> Dict[str, Any]:
    keep_null_fields = keep_null_fields or set()
    out: Dict[str, Any] = {}
    for k, v in (payload or {}).items():
        if v in ("", [], {}):
            continue
        if v is None and k not in keep_null_fields:
            continue
        out[k] = v
    return out


# =========================
# STATUS MAPPING
# =========================
def _lead_status_from_quote(q: Quote) -> str:
    """
    Map your DB quote.status -> Salesforce Lead Status.
    Adjust strings here to match your SFDC picklist values EXACTLY.
    """
    st = (getattr(q, "status", None) or "").strip().lower()
    if "project details pending" in st:
        return "Project Details Pending"
    return "Open - Not Contacted"


def _rfq_status_text(q: Quote) -> str:
    """
    Map internal quote.status to allowed Salesforce RFQ_Status__c picklist values.
    Salesforce allowed values:
      - Pending
      - Needs Review
      - Invalid
      - Project details Pending
    """
    st = (getattr(q, "status", None) or "").strip().lower()

    if st in ("", "new", "open", "created"):
        return "Pending"

    if st in ("pending",):
        return "Pending"

    if st in ("needs review", "need review", "review"):
        return "Needs Review"

    if st in ("invalid", "reject", "rejected"):
        return "Invalid"

    if "project details" in st:
        return "Project details Pending"

    # ✅ absolute safety fallback
    return "Pending"

def _sanitize_stage(v: Any) -> Optional[str]:
    if v is None:
        return None
    s = str(v).strip()
    if not s:
        return None
    mapping = {
        "bid": "Bidding",
        "buy": "Buying",
    }
    return mapping.get(s.lower(), s)


def _sanitize_segment(v: Any) -> Optional[str]:
    if v is None:
        return None
    s = str(v).strip()
    if not s:
        return None

    low = s.lower()

    # Map common short forms to your SFDC values (edit these to match your org picklist)
    mapping = {
        "auto": "Automotive",
        "automotive": "Automotive",
        "industrial": "Industrial",
        "consumer": "Consumer",
    }
    out = mapping.get(low, s)

    # If still risky, drop it instead of failing the entire upsert
    # (Best: replace this allowlist with your real SFDC picklist values)
    allowed = {
    "Trader","Lighting","Defence","Industrial","Automotive","EMS","Others","IoT",
    "Mobile","Telecom","Consumer","Power","Medical","Solar","Design House","OEM","Metering"}
    return out if out in allowed else None


# =========================
# MAPPERS
# =========================
def lead_payload_from_quote(q: Quote) -> Dict[str, Any]:
    _log("SFDC", "sfdc_mapper.py", "lead_payload_from_quote entry", {"quote_id": getattr(q, "id", None)})

    ns = _detect_namespace_from_quote(q)

    company = _company_value(q)
    last_name = _infer_lead_last_name(q)
    status = _lead_status_from_quote(q)

    # ✅ Stable external id
    ext_val = getattr(q, "custom_rfq_id", None)

    # ✅ Urgency from email flag (stored on Quote)
    urgency_flag = getattr(q, "is_urgent", None)

    # ✅ Contact fields
    lead_email = _lead_email_value(q)
    lead_phone = _lead_phone_value(q)

    # ✅ Internal owner name field
    internal_owner_name = getattr(q, "rfq_internal_owner_name", None)

    payload: Dict[str, Any] = {
        # Standard Lead fields
        _f(ns, "Customer_Name__c"): company,
        _f(ns, "Last_Name__c"): last_name,
        #"Status__c": status,
        _f(ns, "LeadSource__c"): "Email",
        _f(ns, "Email__c"): lead_email,
        _f(ns, "Mobile__c"): lead_phone,

        "CurrencyIsoCode": _norm_currency_iso(getattr(q, "currency", None)) or "INR",

        # External id custom field on Lead (namespaced)
        _f(ns, "RFQ_External_Id__c"): ext_val,

        # Urgency checkbox (email flag)
        _f(ns, "Urgency__c"): urgency_flag,

        # RFQ metadata
        _f(ns, "RFQ_Received_DateTime__c"): _dt_to_sfdc_utc_z(getattr(q, "rfq_received_at", None)),
        #_f(ns, "Email__c"): lead_email,  # keep your custom email field too
        _f(ns, "RFQ_Subject__c"): getattr(q, "email_subject", None),
        _f(ns, "RFQ_Email_Link__c"): getattr(q, "email_link", None),

        # Project details
        _f(ns, "Project_Name__c"): getattr(q, "project_name", None),
        _f(ns, "End_Customer_Name__c"): getattr(q, "end_customer_name", None),
        _f(ns, "Annual_Quantity__c"): _safe_number(getattr(q, "annual_quantity", None)),
        _f(ns, "Stage__c"): _sanitize_stage(getattr(q, "stage_of_project", None)),
        #_f(ns, "Application__c"): getattr(q, "application", None),
        _f(ns, "SOP_Date__c"): _safe_date(getattr(q, "sop_date", None)),
        _f(ns, "Segment__c"): _sanitize_segment(getattr(q, "segment", None)),
        _f(ns, "Equivalent_Acceptance__c"): getattr(q, "equivalent_acceptance", None),

        # Internal/assignment fields
        _f(ns, "RFQ_Internal_Owner__c"): internal_owner_name,

        # Keep pipeline status in custom field
        _f(ns, "RFQ_Status__c"): _rfq_status_text(q),

        # Optional numeric fields if you use them
        _f(ns, "Potential__c"): _safe_number(getattr(q, "potential", None)),
        _f(ns, "Confidence__c"): _safe_number(getattr(q, "confidence", None)),
        _f(ns, "Probability__c"): _safe_number(getattr(q, "probability", None)),
        _f(ns, "Parse_Confidence__c"): _safe_number(getattr(q, "parse_confidence", None)),
        _f(ns, "RFQ_Qualified__c"): getattr(q, "rfq_qualified", None),
        #_f(ns, "Currency__c"): getattr(q, "currency", None),

        # Pass internal email along (used by sfdc_service to resolve OwnerId)
        #_f(ns, "Lead_Owner_Email__c"): getattr(q, "lead_owner_email", None),
    }

    payload = _prune_payload(payload)
    _log("SFDC", "sfdc_mapper.py", "lead_payload_from_quote exit", {"payload_keys": list(payload.keys()), "ns": ns})
    return payload


def line_payloads_from_quote(q: Quote, lead_id: str, lead_lookup_field_api: str) -> List[Dict[str, Any]]:
    ns = _detect_namespace_from_quote(q)
    payloads: List[Dict[str, Any]] = []

    def _num_or_none(v: Any) -> Any:
        n = _safe_number(v)
        return n if n is not None else None

    qps_field = _f(ns, "QPS__c")
    qty_field = _f(ns, "Qty_Required__c")

    source_file_field = _f(ns, "Source_File_Name__c")  # optional field in SFDC (if exists)
    attachment_field = _f(ns, "Attachment__c")          # existing field you already used

    annual_qty = _safe_number(getattr(q, "annual_quantity", None))

    sorted_items = sorted(q.items or [], key=lambda it: getattr(it, "line_no", 0) or 0)

    for it in sorted_items:
        line_no = getattr(it, "line_no", None)

        source_file_name = _best_source_filename(it)

        raw_qps = _num_or_none(getattr(it, "qps", None))
        bom_qty = _num_or_none(getattr(it, "qty_required", None))

        if raw_qps:
            # QPS present: Qty_Required = QPS * Annual Qty
            effective_qps = raw_qps
            computed_qty = (effective_qps * annual_qty) if annual_qty is not None else None
        else:
            # QPS absent: use Qty from BOM line directly (no multiplication)
            effective_qps = 1.0
            computed_qty = bom_qty if bom_qty is not None else annual_qty

        row = {
            lead_lookup_field_api: lead_id,
            _f(ns, "Line_No__c"): line_no,

            _f(ns, "Customer_Part_Number__c"): getattr(it, "customer_part_number", None),
            _f(ns, "MPN__c"): getattr(it, "mpn", None),
            _f(ns, "Customer_Part_Description__c"): getattr(it, "customer_description", None),
            _f(ns, "Make__c"): getattr(it, "customer_make", None),
            _f(ns, "Customer_Make__c"): getattr(it, "customer_make", None),

            _f(ns, "MS_Suggested_Part__c"): getattr(it, "ms_suggested_part", None),
            _f(ns, "MS_Suggested_Make__c"): getattr(it, "ms_suggested_make", None),

            qty_field: computed_qty,
            qps_field: effective_qps,

            _f(ns, "Target_Price__c"): _num_or_none(getattr(it, "target_price", None)),

            attachment_field: source_file_name,
            source_file_field: source_file_name,

            _f(ns, "Line_Remarks__c"): getattr(it, "comments", None),
        }

        row = _prune_payload(row, keep_null_fields={qps_field, qty_field})

        _log(
            "SFDC",
            "sfdc_mapper.py",
            "line row built",
            {
                "line_no": line_no,
                "source_file_name": source_file_name,
                "has_qps_key": qps_field in row,
                "qps_value": row.get(qps_field, "__MISSING__"),
                "has_qty_key": qty_field in row,
                "qty_value": row.get(qty_field, "__MISSING__"),
                "ns": ns,
            },
        )

        payloads.append(row)

    _log("SFDC", "sfdc_mapper.py", "line_payloads_from_quote exit", {"count": len(payloads), "ns": ns})
    return payloads
