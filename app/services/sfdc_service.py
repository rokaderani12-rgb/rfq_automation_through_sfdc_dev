import time
import json
import requests
import jwt
from typing import Dict, Any, Optional, Set, Iterable, List
from cryptography.hazmat.primitives import serialization
from datetime import datetime, date
import os
from .time_utils import ensure_aware
from config import (
    SFDC_LOGIN_URL,
    SFDC_CLIENT_ID,
    SFDC_USERNAME,
    SFDC_PRIVATE_KEY_PATH,
    SFDC_API_VERSION,
    SFDC_LEAD_EXT_ID_FIELD,
    SFDC_CREATE_LINES,
    SFDC_LINE_OBJECT,
    SFDC_LINE_EXT_ID_FIELD,
    SFDC_LINE_LEAD_LOOKUP_FIELD,
    ENABLE_SFDC_FILES,
    SFDC_LEAD_OBJECT,
    LOG_PATH,
    SFDC_DEFAULT_APPLICATION_ID,
)

from app import db
from app.models import Quote
from app.services.sfdc_mapper import lead_payload_from_quote, line_payloads_from_quote
from app.services.sfdc_files import upload_file_as_contentversion, link_contentdocument

# #region agent log
def _log(hypothesis_id: str, location: str, message: str, data: Dict[str, Any] = None):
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

_token_cache = {"access_token": None, "instance_url": None, "exp": 0}
_describe_cache: Dict[str, Set[str]] = {}

# cache: internal email -> sfdc user id
_owner_cache: Dict[str, Optional[str]] = {}


def _norm_url(u: Optional[str]) -> str:
    return (u or "").strip().rstrip("/")


def _load_private_key() -> Any:
    if not SFDC_PRIVATE_KEY_PATH:
        raise RuntimeError("SFDC_PRIVATE_KEY_PATH not set")
    with open(SFDC_PRIVATE_KEY_PATH, "rb") as f:
        key_data = f.read()
    return serialization.load_pem_private_key(key_data, password=None)


def _sfdc_headers(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def _json_default(o: Any) -> Any:
    if isinstance(o, datetime):
        # attach +05:30 if missing tzinfo, and always output aware ISO format
        dt = ensure_aware(o)
        return dt.isoformat()

    if isinstance(o, date):
        return o.isoformat()

    return str(o)


def get_sfdc_token() -> Dict[str, str]:
    now = int(time.time())
    if _token_cache["access_token"] and (_token_cache["exp"] - 60) > now:
        return {"access_token": _token_cache["access_token"], "instance_url": _token_cache["instance_url"]}

    login_url = _norm_url(SFDC_LOGIN_URL)
    if not (login_url and SFDC_CLIENT_ID and SFDC_USERNAME):
        raise RuntimeError("Missing SFDC_LOGIN_URL / SFDC_CLIENT_ID / SFDC_USERNAME")

    key = _load_private_key()
    payload = {"iss": SFDC_CLIENT_ID, "sub": SFDC_USERNAME, "aud": login_url, "iat": now, "exp": now + 180}
    assertion = jwt.encode(payload, key, algorithm="RS256")

    token_url = f"{login_url}/services/oauth2/token"
    r = requests.post(
        token_url,
        data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion},
        timeout=60,
    )
    if not r.ok:
        # Raise with status only — avoid logging r.text which may contain sensitive token data
        raise RuntimeError(f"SFDC token request failed: HTTP {r.status_code}")

    data = r.json()
    _token_cache["access_token"] = data["access_token"]
    _token_cache["instance_url"] = data["instance_url"]

    try:
        issued_at = int(data.get("issued_at", "0")) // 1000 or now
        _token_cache["exp"] = issued_at + 3600
    except Exception as e:
        import logging
        logging.getLogger(__name__).exception("Failed to parse issued_at")
        _token_cache["exp"] = now + 3600

    return {"access_token": data["access_token"], "instance_url": data["instance_url"]}


def _escape_soql_literal(v: str) -> str:
    """
    Escape single quotes and backslashes in SOQL literals.
    Note: Salesforce REST API query parameter 'q' requires careful escaping.
    """
    if v is None:
        return ""
    # Single quotes must be escaped by a backslash in SOQL literals.
    # Backslashes themselves must also be escaped.
    return str(v).replace("\\", "\\\\").replace("'", "\\'")

def _query_one_field(object_api: str, field_api: str, where_soql: str, base: str, token: str) -> Optional[Any]:
    soql = f"SELECT {field_api} FROM {object_api} WHERE {where_soql} LIMIT 1"
    # nosec B608: inputs are escaped via _escape_soql_literal where applicable. 
    # SOQL queries via REST API are string-based.
    r = requests.get(f"{base}/query", headers=_sfdc_headers(token), params={"q": soql}, timeout=60)
    if not r.ok:
        _log("G", "sfdc_service.py:soql", "SOQL query_one_field failed",
             {"object": object_api, "field": field_api, "soql": soql, "status": r.status_code, "text": r.text[:500]})
        return None
    recs = (r.json() or {}).get("records", []) or []
    return recs[0].get(field_api) if recs else None


def _pick_currency_field(allowed_fields: Set[str]) -> Optional[str]:
    """
    Prefer CurrencyIsoCode if present (standard multi-currency field).
    Else fallback to any custom field ending with Currency__c (namespaced ok).
    """
    if "CurrencyIsoCode" in allowed_fields:
        return "CurrencyIsoCode"

    # fallback: look for something like Currency__c or xxx__Currency__c
    candidates = sorted([f for f in allowed_fields if f.endswith("Currency__c")])
    return candidates[0] if candidates else None


def _query_one_id(object_api: str, where_soql: str, base: str, token: str) -> Optional[str]:
    soql = f"SELECT Id FROM {object_api} WHERE {where_soql} LIMIT 1"
    # nosec B608: manual SOQL construction with escaping
    r = requests.get(f"{base}/query", headers=_sfdc_headers(token), params={"q": soql}, timeout=60)
    if not r.ok:
        _log("G", "sfdc_service.py:lookup", "SOQL lookup failed", {"object": object_api, "soql": soql, "status": r.status_code, "text": r.text[:500]})
        return None
    recs = (r.json() or {}).get("records", []) or []
    return recs[0].get("Id") if recs else None


def _create_sobject(object_api: str, body: Dict[str, Any], base: str, token: str) -> Optional[str]:
    url = f"{base}/sobjects/{object_api}"
    r = requests.post(url, headers=_sfdc_headers(token), data=json.dumps(body, default=_json_default), timeout=60)
    if not r.ok:
        _log("G", "sfdc_service.py:lookup", "Create sObject failed", {"object": object_api, "status": r.status_code, "text": r.text[:800], "body": body})
        return None
    return (r.json() or {}).get("id")


def resolve_or_create_application_id(application_name: Optional[str], base: str, token: str) -> Optional[str]:
    """
    Takes application text like '4 Wheeler'
    Returns Salesforce Id of Application__c record.
    If not found, creates it.
    """
    name = (application_name or "").strip()
    if not name:
        return None

    # 1) Find existing by Name (most common)
    safe = _escape_soql_literal(name)
    existing_id = _query_one_id("Application__c", f"Name = '{safe}'", base, token)
    if existing_id:
        _log("G", "sfdc_service.py:application", "Application found", {"name": name, "id": existing_id})
        return existing_id

    # 2) Create new
    new_id = _create_sobject("Application__c", {"Name": name}, base, token)
    _log("G", "sfdc_service.py:application", "Application created", {"name": name, "id": new_id})
    return new_id


def describe_fields(object_api: str, base: str, token: str) -> Set[str]:
    key = object_api.lower()
    if key in _describe_cache:
        return _describe_cache[key]
    url = f"{base}/sobjects/{object_api}/describe"
    r = requests.get(url, headers=_sfdc_headers(token), timeout=60)
    if not r.ok:
        raise RuntimeError(f"Describe failed for {object_api}: {r.status_code} {r.text}")
    fields = set(f["name"] for f in r.json().get("fields", []))
    _describe_cache[key] = fields
    return fields


def _resolve_field_name(configured: str, allowed: Set[str], label: str, object_api: str) -> str:
    configured = (configured or "").strip()
    if not configured:
        raise RuntimeError(f"Missing {label}")

    if configured in allowed:
        return configured

    suffix = configured.split("__", 1)[1] if "__" in configured else configured
    candidates = sorted([f for f in allowed if f.endswith(suffix)])

    if len(candidates) == 1:
        resolved = candidates[0]
        _log(
            "G",
            "sfdc_service.py:resolve",
            "Resolved field name by suffix match",
            {"object": object_api, "label": label, "configured": configured, "resolved": resolved},
        )
        return resolved

    _log(
        "G",
        "sfdc_service.py:resolve",
        "Failed to resolve field name",
        {"object": object_api, "label": label, "configured": configured, "candidates": candidates[:20]},
    )

    raise RuntimeError(
        f"{label} '{configured}' not found or not accessible on {object_api}. "
        f"Check API name / namespace / FLS. Candidates (suffix match): {candidates[:10]}"
    )


def filter_payload(payload: Dict[str, Any], allowed: Set[str], keep_null_fields: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    keep = set(keep_null_fields or [])
    out: Dict[str, Any] = {}
    for k, v in (payload or {}).items():
        if k not in allowed:
            continue

        if v is None:
            if k in keep:
                out[k] = None
            continue

        if v == "":
            continue

        out[k] = v
    return out


# -------------------------
# NEW: OwnerId lookup by internal email
# -------------------------
def _resolve_owner_id_by_email(owner_email: Optional[str], base: str, token: str) -> Optional[str]:
    """
    Returns Salesforce User.Id for a given internal email.
    Uses a simple SOQL query on User.Email.
    Caches results.
    """
    email = (owner_email or "").strip().lower()
    if not email or "@" not in email:
        return None

    if email in _owner_cache:
        return _owner_cache[email]

    soql_email = _escape_soql_literal(email)
    soql = f"SELECT Id, Email, IsActive FROM User WHERE Email = '{soql_email}' LIMIT 1"
    # nosec B608: soql_email is escaped
    r = requests.get(f"{base}/query", headers=_sfdc_headers(token), params={"q": soql}, timeout=60)
    if not r.ok:
        _log("G", "sfdc_service.py:owner", "Owner lookup failed", {"email": email, "status": r.status_code, "text": r.text[:500]})
        _owner_cache[email] = None
        return None

    recs = r.json().get("records", []) or []
    owner_id = recs[0].get("Id") if recs else None
    _owner_cache[email] = owner_id

    _log("G", "sfdc_service.py:owner", "Owner lookup result", {"email": email, "owner_id": owner_id})
    return owner_id


def upsert_lead_for_quote_id(quote_id: int) -> Optional[str]:
    q = Quote.query.get(quote_id)
    if not q:
        return None
    return upsert_lead_for_quote(q)


def _pick_lead_external_value(q: Quote) -> str:
    v = (getattr(q, "custom_rfq_id", None) or "").strip()
    if v:
        return v
    v2 = (getattr(q, "conversation_id", None) or "").strip()
    if v2:
        return v2
    raise RuntimeError("Missing quote.custom_rfq_id and quote.conversation_id")


def upsert_lead_for_quote(q: Quote) -> str:
    # ✅ HARD GATE: Do NOT create / upsert Lead if Project Details are pending
    if (q.status or "").strip().lower() == "project details pending":
        _log(
            "G",
            "sfdc_service.py:lead",
            "Skipped Lead upsert because Project Details are pending",
            {"quote_id": getattr(q, "id", None), "status": q.status},
        )
        return ""

    tok = get_sfdc_token()
    token, instance = tok["access_token"], tok["instance_url"]
    base = f"{_norm_url(instance)}/services/data/v{SFDC_API_VERSION}"

    lead_obj = (SFDC_LEAD_OBJECT or "Lead").strip()
    lead_fields = describe_fields(lead_obj, base, token)

    ext_cfg = (SFDC_LEAD_EXT_ID_FIELD or "").strip()
    ext_field = _resolve_field_name(ext_cfg, lead_fields, "SFDC_LEAD_EXT_ID_FIELD", lead_obj)
    ext_value = _pick_lead_external_value(q)

    _log(
        "G",
        "sfdc_service.py:lead",
        "Lead upsert init",
        {
            "quote_id": getattr(q, "id", None),
            "ext_configured": ext_cfg,
            "ext_resolved": ext_field,
            "ext_value_preview": ext_value[:80],
        },
    )

    payload = lead_payload_from_quote(q)
    _log("G", "sfdc_service.py:lead", "after lead_payload_from_quote", {"payload_keys": list(payload.keys())})

    # Do NOT send external-id field in body for upsert.
    payload.pop(ext_field, None)
    payload.pop(ext_cfg, None)

    payload_before = dict(payload)
    payload = filter_payload(payload, lead_fields)
    # -------------------------
    # Resolve Application__c lookup (Lead__c -> Application__c)
    # -------------------------
    if "Application__c" in lead_fields:
        app_text = getattr(q, "application", None)  # this is your parsed value like '4 Wheeler'
        app_id = resolve_or_create_application_id(app_text, base, token)

        if app_id:
            payload["Application__c"] = app_id
            _log("G", "sfdc_service.py:lead", "Application__c set via lookup", {"app_text": app_text, "app_id": app_id})
        else:
            # If Application__c is REQUIRED and we couldn't resolve it, fail early with clean message
            _log("G", "sfdc_service.py:lead", "Application__c missing/unresolved", {"app_text": app_text})

    removed_fields = [k for k in payload_before.keys() if k not in payload]
    _log("G", "sfdc_service.py:lead", "after filter_payload", {"kept": list(payload.keys()), "removed": removed_fields})

    # -------------------------
    # REQUIRED FIELD FIX: Application__c (lookup) must be set on Lead__c
    # Uses SFDC_DEFAULT_APPLICATION_ID from .env as fallback
    # -------------------------
    default_app_id = SFDC_DEFAULT_APPLICATION_ID

    # Only apply if field exists on this object and payload doesn't already have it
    if "Application__c" in lead_fields and not payload.get("Application__c"):
        if default_app_id:
            payload["Application__c"] = default_app_id
            _log("G", "sfdc_service.py:lead", "Applied default Application__c", {"Application__c": default_app_id})
        else:
            _log("G", "sfdc_service.py:lead", "Missing SFDC_DEFAULT_APPLICATION_ID in env", {})

    # ✅ NEW: Set Lead Owner based on internal sender email
    owner_email = getattr(q, "lead_owner_email", None) or getattr(q, "rfq_internal_owner_email", None)
    owner_id = _resolve_owner_id_by_email(owner_email, base, token)

    # Only set OwnerId if the field is accessible and we actually found the user
    if owner_id and "OwnerId" in lead_fields:
        payload["OwnerId"] = owner_id
        _log("G", "sfdc_service.py:lead", "OwnerId applied", {"owner_email": owner_email, "owner_id": owner_id})
    else:
        _log("G", "sfdc_service.py:lead", "OwnerId not applied", {"owner_email": owner_email, "owner_id": owner_id})

    # Upsert Lead by external id
    url = f"{base}/sobjects/{lead_obj}/{ext_field}/{_escape_soql_literal(ext_value)}"

    lead_headers = _sfdc_headers(token)
    lead_headers["Sforce-Duplicate-Rule-Header"] = "allowSave=true"
    r = requests.patch(url, headers=lead_headers, data=json.dumps(payload, default=_json_default), timeout=60)
    if r.status_code not in (200, 201, 204):
        raise RuntimeError(f"Lead upsert failed: {r.status_code} {r.text}")

    # Query lead id (using resolved ext_field)
    soql_value = _escape_soql_literal(ext_value)
    soql = f"SELECT Id FROM {lead_obj} WHERE {ext_field} = '{soql_value}' LIMIT 1"
    # nosec B608: soql_value is escaped
    qr = requests.get(f"{base}/query", headers=_sfdc_headers(token), params={"q": soql}, timeout=60)
    if not qr.ok:
        raise RuntimeError(f"Lead query failed: {qr.status_code} {qr.text}")
    recs = qr.json().get("records", [])
    lead_id = recs[0]["Id"] if recs else None

    q.sfdc_lead_id = lead_id
    q.sfdc_lead_url = f"{_norm_url(instance)}/{lead_id}" if lead_id else None
    db.session.commit()

    if SFDC_CREATE_LINES and lead_id:
        upsert_lines_for_quote(q, lead_id, base, token, instance)

    return lead_id or ""


def upsert_lines_for_quote(q: Quote, lead_id: str, base: str, token: str, instance: str) -> None:
    obj = (SFDC_LINE_OBJECT or "").strip()
    ext_cfg = (SFDC_LINE_EXT_ID_FIELD or "").strip()
    lead_lookup = (SFDC_LINE_LEAD_LOOKUP_FIELD or "").strip()

    if not obj or not ext_cfg or not lead_lookup:
        raise RuntimeError("Missing SFDC_LINE_OBJECT / SFDC_LINE_EXT_ID_FIELD / SFDC_LINE_LEAD_LOOKUP_FIELD")

    allowed = describe_fields(obj, base, token)
    ext = _resolve_field_name(ext_cfg, allowed, "SFDC_LINE_EXT_ID_FIELD", obj)

    # -------- NEW: fetch currency from Lead and propagate to all line records --------
    lead_allowed = describe_fields(SFDC_LEAD_OBJECT, base, token)
    lead_currency_field = _pick_currency_field(lead_allowed)

    lead_currency_value = None
    if lead_currency_field:
        lead_currency_value = _query_one_field(
            SFDC_LEAD_OBJECT,
            lead_currency_field,
            f"Id = '{_escape_soql_literal(lead_id)}'",
            base,
            token,
        )

    line_currency_field = _pick_currency_field(allowed)

    _log(
        "G",
        "sfdc_service.py:currency",
        "Currency propagation resolved",
        {
            "lead_currency_field": lead_currency_field,
            "lead_currency_value": lead_currency_value,
            "line_currency_field": line_currency_field,
        },
    )
    # -------------------------------------------------------------------------------

    payloads = line_payloads_from_quote(q, lead_id, lead_lookup)


    _log(
        "G",
        "sfdc_service.py:lines",
        "FAST line_payloads_from_quote built",
        {"count": len(payloads), "obj": obj, "ext_configured": ext_cfg, "ext_resolved": ext, "lead_lookup": lead_lookup},
    )

    def _chunk(lst: List[Any], size: int) -> List[List[Any]]:
        return [lst[i : i + size] for i in range(0, len(lst), size)]

    def _find_key_ending(payload: Dict[str, Any], suffix: str) -> Optional[str]:
        for k in payload.keys():
            if k.endswith(suffix):
                return k
        return None

    records: List[Dict[str, Any]] = []
    for idx, payload in enumerate(payloads, start=1):
        payload_before = dict(payload)

        # NEW: enforce same currency as Lead on every line
        if lead_currency_value and line_currency_field and line_currency_field in allowed:
            payload_before[line_currency_field] = lead_currency_value

        line_no_key = _find_key_ending(payload_before, "Line_No__c")
        line_no = payload_before.get(line_no_key) if line_no_key else None
        if line_no in (None, ""):
            line_no = idx
        key = f"{q.custom_rfq_id}-{line_no}"

        qps_key = _find_key_ending(payload_before, "QPS__c")
        keep_null = [qps_key] if (qps_key and qps_key in allowed) else []

        filtered = filter_payload(payload_before, allowed, keep_null_fields=keep_null)

        if lead_lookup not in filtered:
            filtered[lead_lookup] = lead_id

        filtered[ext] = key
        filtered["attributes"] = {"type": obj, "referenceId": f"line{idx}"}

        meaningful_keys = [k for k in filtered.keys() if k not in ("attributes",)]
        if len(meaningful_keys) <= 2 and ext in filtered and lead_lookup in filtered:
            _log(
                "G",
                "sfdc_service.py:lines",
                "Skipping nearly-empty line payload",
                {"idx": idx, "before_keys": list(payload_before.keys()), "after_keys": meaningful_keys},
            )
            continue

        records.append(filtered)

    if not records:
        _log("G", "sfdc_service.py:lines", "No line records to upsert after filtering", {"quote_id": q.id})
        return

    composite_url = f"{base}/composite/sobjects/{obj}/{ext}"
    batches = _chunk(records, 200)

    for batch_no, batch in enumerate(batches, start=1):
        body = {"allOrNone": False, "records": batch}

        _log(
            "G",
            "sfdc_service.py:lines",
            "Composite batch upsert start",
            {"batch_no": batch_no, "batch_size": len(batch), "ext_resolved": ext},
        )

        r = requests.patch(
            composite_url,
            headers=_sfdc_headers(token),
            data=json.dumps(body, default=_json_default),
            timeout=120,
        )

        if r.status_code == 405:
            raise RuntimeError(f"Composite upsert is PATCH-only. 405: {r.text}")

        if r.status_code == 404:
            _log(
                "G",
                "sfdc_service.py:lines",
                "Composite endpoint 404; falling back to single PATCH upserts",
                {"batch_no": batch_no, "url": composite_url, "response": r.text[:800]},
            )

            for rec in batch:
                ext_val = rec.get(ext)
                if not ext_val:
                    continue

                body1 = dict(rec)
                body1.pop("attributes", None)

                single_url = f"{base}/sobjects/{obj}/{ext}/{_escape_soql_literal(str(ext_val))}"
                rr = requests.patch(
                    single_url,
                    headers=_sfdc_headers(token),
                    data=json.dumps(body1, default=_json_default),
                    timeout=60,
                )
                if rr.status_code not in (200, 201, 204):
                    raise RuntimeError(
                        f"Single line upsert failed (fallback) batch={batch_no} ext={ext_val}: {rr.status_code} {rr.text}"
                    )
            continue

        if not r.ok:
            raise RuntimeError(f"Composite line upsert failed (batch {batch_no}): {r.status_code} {r.text}")

        resp = r.json()

        if isinstance(resp, dict) and "results" in resp:
            results_list = resp.get("results") or []
        elif isinstance(resp, list):
            results_list = resp
        else:
            results_list = []

        errors_found: List[Dict[str, Any]] = []
        for i, res in enumerate(results_list):
            success = bool((res or {}).get("success"))
            errs = (res or {}).get("errors") or []
            if not success and errs:
                ext_val = None
                try:
                    ext_val = batch[i].get(ext)
                except Exception:
                    ext_val = None
                errors_found.append({"index_in_batch": i + 1, "external_id": ext_val, "errors": errs})

        if errors_found:
            _log(
                "G",
                "sfdc_service.py:lines",
                "Composite batch had errors",
                {"batch_no": batch_no, "errors_count": len(errors_found), "errors": errors_found[:10]},
            )
            raise RuntimeError(f"Composite line upsert had errors (batch {batch_no}). Examples: {errors_found[:2]}")

        _log(
            "G",
            "sfdc_service.py:lines",
            "Composite batch upsert success",
            {"batch_no": batch_no, "batch_size": len(batch)},
        )

    _log("G", "sfdc_service.py:lines", "FAST line upsert completed", {"quote_id": q.id, "lead_id": lead_id})

def get_lead_display_info(lead_id: str) -> Dict[str, str]:
    """
    Returns a user-friendly reference for the Lead to show in emails:
      - display_ref (prefer Name; fallback to external id; else raw id)
      - customer/company (if field exists)
      - lightning_url (clickable)
    """
    if not lead_id:
        return {"display_ref": "", "company": "", "url": ""}

    tok = get_sfdc_token()
    token, instance = tok["access_token"], tok["instance_url"]
    base = f"{_norm_url(instance)}/services/data/v{SFDC_API_VERSION}"

    lead_obj = (SFDC_LEAD_OBJECT or "Lead").strip()
    lead_fields = describe_fields(lead_obj, base, token)

    # Resolve external id field (same logic as upsert)
    ext_cfg = (SFDC_LEAD_EXT_ID_FIELD or "").strip()
    ext_field = _resolve_field_name(ext_cfg, lead_fields, "SFDC_LEAD_EXT_ID_FIELD", lead_obj)

    # Choose best company field (standard or custom)
    company_field = None
    if "Customer" in lead_fields:
        company_field = "Customer"
    else:
        # fallback: pick first field ending with Company__c if present
        company_candidates = sorted([f for f in lead_fields if f.endswith("Customer_Name__c")])
        company_field = company_candidates[0] if company_candidates else None

    # Build SOQL dynamically based on available fields
    select_fields = ["Id"]
    if "Name" in lead_fields:
        select_fields.append("Name")
    if ext_field and ext_field in lead_fields and ext_field not in select_fields:
        select_fields.append(ext_field)
    if company_field and company_field in lead_fields and company_field not in select_fields:
        select_fields.append(company_field)

    soql = f"SELECT {', '.join(select_fields)} FROM {lead_obj} WHERE Id = '{_escape_soql_literal(lead_id)}' LIMIT 1"
    # nosec B608
    r = requests.get(f"{base}/query", headers=_sfdc_headers(token), params={"q": soql}, timeout=60)

    display_ref = lead_id
    company = ""

    if r.ok:
        recs = (r.json() or {}).get("records", []) or []
        if recs:
            rec = recs[0]
            # Prefer Name, else external id, else raw id
            if rec.get("Name"):
                display_ref = rec.get("Name")
            elif ext_field and rec.get(ext_field):
                display_ref = rec.get(ext_field)
            company = rec.get(company_field) if company_field else ""

    # Lightning link (works for standard and custom objects)
    url = f"{_norm_url(instance)}/lightning/r/{lead_obj}/{lead_id}/view"

    return {"display_ref": display_ref or lead_id, "company": company or "", "url": url}

def upload_and_link_files(lead_id: str, attachments: Dict[str, bytes], base: str, token: str, instance: str) -> None:
    if not ENABLE_SFDC_FILES or not lead_id:
        return
    for fname, data_bytes in attachments.items():
        cv = upload_file_as_contentversion(_norm_url(instance), token, fname, data_bytes, SFDC_API_VERSION)
        cv_id = cv.get("id")
        if not cv_id:
            continue

        q = f"SELECT ContentDocumentId FROM ContentVersion WHERE Id='{cv_id}'"
        # nosec B608: cv_id is from trusted SFDC response
        r = requests.get(f"{base}/query", headers=_sfdc_headers(token), params={"q": q}, timeout=60)
        r.raise_for_status()
        recs = r.json().get("records", [])
        if not recs:
            continue
        cdoc = recs[0]["ContentDocumentId"]
        link_contentdocument(_norm_url(instance), token, cdoc, lead_id, SFDC_API_VERSION)
