# rfq_saver.py 
from typing import Dict, List, Any
from datetime import datetime
from zoneinfo import ZoneInfo
import re
import hashlib
import json

from app import db
from app.models import Quote, QuoteItem
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

def to_ist(dt):
    """Convert an aware datetime to IST. Returns None if dt is falsy."""
    if not dt:
        return None
    return dt.astimezone(IST)


_CTRL_EXCEPT = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F]")  # keep \t \n \r

# Only these fields may be overwritten when new valid values arrive
PROJECT_OVERWRITE_FIELDS = {
    "customer_name",
    "client_name",
    "project_name",
    "application",
    "currency",  
    "annual_quantity",
    "sop_date",
    "end_customer_name",
    "equivalent_acceptance",
    "stage_of_project",
    "segment",
}

# ✅ NEW: Line-item noise filters (same intent as parser changes)
_DATE_LIKE_RE = re.compile(r"(?i)^\s*(\d{1,2}[/-]\d{4}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4})\s*$")
_PHONE_LIKE_RE = re.compile(r"(?i)\b(phone|mobile|tel)\b\s*[:\-]?\s*(?:\+?\d[\d\s\-\(\)]{8,}\d)")
_EMAIL_IN_TEXT_RE = re.compile(r"(?i)[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}")

# ✅ IST zone (used for DB + RFQ ID date)
IST = ZoneInfo("Asia/Kolkata")

INTERNAL_DOMAIN = "millenniumsemi.com"
def _is_internal_email(email: str) -> bool:
    e = (email or "").strip().lower()
    return bool(e) and e.endswith(f"@{INTERNAL_DOMAIN}")

def _is_external_email(email: str) -> bool:
    e = (email or "").strip().lower()
    return bool(e) and ("@" in e) and (not e.endswith(f"@{INTERNAL_DOMAIN}"))

def clean_text(v):
    if v is None:
        return None
    if isinstance(v, str):
        v = v.replace("\x00", "")
        v = _CTRL_EXCEPT.sub("", v)
        return v.strip()
    return v


def deep_clean(obj):
    if isinstance(obj, dict):
        return {k: deep_clean(clean_text(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [deep_clean(x) for x in obj]
    return clean_text(obj)


def _parse_graph_received_datetime(dt_str: str):
    """
    Graph receivedDateTime is ISO with timezone, often ending with Z.
    Convert and store as IST timezone-aware datetime.
    """
    if not dt_str:
        return None
    try:
        d = datetime.fromisoformat(str(dt_str).replace("Z", "+00:00"))
        def _parse_graph_received_datetime(dt_str: str):
            if not dt_str:
                return None
            try:
                # Graph gives UTC already
                d_utc = datetime.fromisoformat(dt_str.replace("Z", "+00:00"))
                return d_utc  # ✅ STORE UTC ONLY
            except Exception:
                return None

    except Exception:
        return None


def _gen_custom_rfq_id(seed: str) -> str:
    # ✅ Use IST date for RFQ-YYYYMMDD, but keep the hash seed logic intact
    now_ist = datetime.now(tz=IST)
    h = hashlib.sha1((seed or str(datetime.utcnow().timestamp())).encode("utf-8")).hexdigest()[:10].upper()
    return f"RFQ-{now_ist.strftime('%Y%m%d')}-{h}"


def _norm_str(v: Any) -> str:
    return (v or "").strip() if isinstance(v, str) else (str(v).strip() if v is not None else "")


def _norm_qty(v: Any) -> str:
    s = _norm_str(v)
    if not s:
        return ""
    s = s.replace(",", " ")
    m = re.search(r"(\d+)", s)
    return m.group(1) if m else ""


def _item_is_meaningful(it: Dict[str, Any]) -> bool:
    pn = _norm_str(it.get("customer_part_number"))
    mpn = _norm_str(it.get("mpn"))
    desc = _norm_str(it.get("customer_description"))
    make = _norm_str(it.get("customer_make"))
    qty = _norm_qty(it.get("qty_required")) or _norm_qty(it.get("qps"))

    # ✅ NEW: align with parser hard-rule (avoid junk items like "Phone: ...", "04/2028")
    if desc and (_PHONE_LIKE_RE.search(desc) or _EMAIL_IN_TEXT_RE.search(desc) or _DATE_LIKE_RE.match(desc)):
        if not pn and not mpn:
            return False

    # ✅ NEW: prefer requiring a part identifier when possible
    if not pn and not mpn:
        # allow only if it looks like a real line with make+qty AND description not noisy
        if not (make and qty):
            return False

    return bool(pn or mpn or desc or (make and qty))


def _stable_line_hash(quote_seed: str, it: Dict[str, Any]) -> str:
    """
    Why Line Hash is useful:
    - SFDC upsert external id for line records (stable per "same line" content)
    - De-dupe when same file is processed again
    - Lets you update the exact same line later even if order changes
    """
    s = "|".join(
        [
            _norm_str(quote_seed).lower(),
            _norm_str(it.get("customer_part_number")).lower(),
            _norm_str(it.get("mpn")).lower(),
            _norm_str(it.get("customer_make")).lower(),
            _norm_str(it.get("customer_description")).lower(),
            _norm_qty(it.get("qty_required")),
            _norm_qty(it.get("qps")),
            _norm_str(it.get("target_price")).lower(),
            _norm_str(it.get("attachment_names")).lower(),
            _norm_str(it.get("source_file_name")).lower(),
        ]
    )
    return hashlib.sha1(s.encode("utf-8")).hexdigest()


def _is_blank(v: Any) -> bool:
    s = _norm_str(v).lower()
    return s in ("", "nan", "none", "null", "n/a", "na", "-", "—", "–")


def _safe_json_list(v: Any) -> str:
    """
    Store list-like header fields (cc_emails) safely even if Quote column is Text.
    If your DB column is JSON/JSONB, it will still accept json string in most setups.
    """
    if v is None:
        return ""
    if isinstance(v, list):
        try:
            return json.dumps(v, ensure_ascii=False)
        except Exception:
            return json.dumps([str(x) for x in v], ensure_ascii=False)
    return _norm_str(v)


def _best_source_file_name(it: Dict[str, Any]) -> str:
    """
    Prefer explicit source_file_name (if parser sets it),
    otherwise fallback to attachment_names.
    """
    s = _norm_str(it.get("source_file_name"))
    if s:
        return s
    s2 = _norm_str(it.get("attachment_names"))
    return s2


def save_rfq_to_db(message_meta: Dict[str, Any], header: Dict[str, Any], items: List[Dict[str, Any]]) -> Quote:
    """
    Drop-in replacement.
    - ✅ Conversation-aware upsert (same email chain updates the same Quote)
    - ✅ Safe header merge (fills blanks only; doesn't overwrite with None/empty)
    - ✅ Preserves existing QuoteItems if reply email has no items
    - ✅ Keeps status decided by Fields Logic gate
    - ✅ Sets RFQ Received DateTime from Graph receivedDateTime (first-time only)
    - ✅ Persists new fields needed for Salesforce mapping
    - ✅ NEW: Project-detail overwrite allowed for specific fields to support "PD Pending" -> "Pending"
    - ✅ NEW: IST timezone-aware saving for rfq_received_at
    """
    message_meta = deep_clean(message_meta or {})
    header = deep_clean(header or {})
    items = deep_clean(items or [])

    original_message_id = message_meta.get("id")
    internet_message_id = message_meta.get("internetMessageId")
    conversation_id = message_meta.get("conversationId")

    quote = None

    # ✅ Best matching order for "same chain":
    # 1) conversation_id (thread)
    # 2) internet_message_id
    # 3) original_message_id (Graph id)
    if conversation_id:
        quote = Quote.query.filter_by(conversation_id=conversation_id).first()
    if not quote and internet_message_id:
        quote = Quote.query.filter_by(internet_message_id=internet_message_id).first()
    if not quote and original_message_id:
        quote = Quote.query.filter_by(original_message_id=original_message_id).first()

    received_dt = _parse_graph_received_datetime(message_meta.get("receivedDateTime"))

    # Create if not found
    if not quote:
        custom_id = _gen_custom_rfq_id(original_message_id or internet_message_id or conversation_id or "")
        quote = Quote(
            original_message_id=original_message_id,
            internet_message_id=internet_message_id,
            conversation_id=conversation_id,
            custom_rfq_id=custom_id,
            # ✅ store IST-aware datetime (fallback to IST "now")
            rfq_received_at=received_dt or datetime.now(tz=IST),
        )
        db.session.add(quote)
    else:
        # keep ids populated for traceability
        if conversation_id and not getattr(quote, "conversation_id", None):
            quote.conversation_id = conversation_id
        if original_message_id and not getattr(quote, "original_message_id", None):
            quote.original_message_id = original_message_id
        if internet_message_id and not getattr(quote, "internet_message_id", None):
            quote.internet_message_id = internet_message_id

        # only set rfq_received_at if blank (do not shift original RFQ received time)
        if getattr(quote, "rfq_received_at", None) in (None, "") and received_dt:
            quote.rfq_received_at = received_dt

    # Update quote email metadata (always latest)
    quote.email_subject = message_meta.get("subject")
    quote.email_from = (message_meta.get("from") or {}).get("emailAddress", {}).get("address")
    quote.email_link = message_meta.get("webLink")

    # ✅ Keep status set by gate if provided
    incoming_status = (header or {}).get("status")
    if incoming_status and not _is_blank(incoming_status):
        quote.status = incoming_status
    else:
        quote.status = quote.status or "Pending"
    # ------------------------------------------------------------
    # ✅ NEW: Promote identity from internal -> external when available
    # Rule:
    #   - If DB has internal contact_email
    #   - AND this email parsing gives an external contact_email
    #   => overwrite contact_email + (optionally) name + company
    # ------------------------------------------------------------
    existing_ce = (getattr(quote, "contact_email", None) or "").strip().lower()

    incoming_ce = (header.get("contact_email") or header.get("customer_email") or "").strip().lower()
    incoming_cn = (header.get("contact_name") or "").strip()
    incoming_cc = (header.get("contact_company") or "").strip()

    # ✅ Promote if blank OR internal -> external
    if (not existing_ce or _is_internal_email(existing_ce)) and _is_external_email(incoming_ce):
        quote.contact_email = incoming_ce
        if incoming_cn:
            quote.contact_name = incoming_cn
        if incoming_cc and "@" not in incoming_cc:
            quote.contact_company = incoming_cc

    # ✅ Persist new “meta” fields (if your Quote model has these columns)
    # Safe merge semantics: fill only if blank (except booleans set only if None)
    special_fields = {
        "lead_owner_email": header.get("lead_owner_email"),
        "rfq_internal_owner_email": header.get("rfq_internal_owner_email"),
        "rfq_internal_owner_name": header.get("rfq_internal_owner_name"),
        "contact_name": header.get("contact_name"),
        "contact_mobile": header.get("contact_mobile"),
        "contact_company": header.get("contact_company"),
        "contact_email": header.get("contact_email") or header.get("customer_email"),
        "is_urgent": header.get("is_urgent"),
        "cc_emails": _safe_json_list(header.get("cc_emails")),
    }

    for k, v in special_fields.items():
        if not hasattr(quote, k):
            continue
        if v is None:
            continue
        current = getattr(quote, k, None)
                
        # ✅ If contact_email already locked to an external email, never change identity fields
        if k in ("contact_email", "contact_name", "contact_company"):
            existing = (getattr(quote, "contact_email", None) or "").strip().lower()
            if _is_external_email(existing):
                continue

        if isinstance(v, bool):
            if current is None:
                setattr(quote, k, v)
            continue

        if _is_blank(v):
            continue
        if _is_blank(current):
            setattr(quote, k, v)

    # ✅ Apply header fields:
    # - NEW: overwrite allowed for PROJECT_OVERWRITE_FIELDS
    # - else: fill blanks only (original behavior)
    for k, v in (header or {}).items():
        if not hasattr(quote, k):
            continue
        if k == "status":
            continue
        if k in special_fields:
            continue
        if _is_blank(v):
            continue

        if k in PROJECT_OVERWRITE_FIELDS:
            setattr(quote, k, v)  # ✅ overwrite only these fields
            continue

        current = getattr(quote, k, None)
        if _is_blank(current):
            setattr(quote, k, v)

    # Ensure quote.id exists
    db.session.flush()

    # Filter + normalize items
    cleaned_items: List[Dict[str, Any]] = []
    for it in (items or []):
        if not isinstance(it, dict):
            continue

        # ✅ NEW: drop junk lines early (align with parser fixes)
        desc = _norm_str(it.get("customer_description"))
        if desc and (_PHONE_LIKE_RE.search(desc) or _EMAIL_IN_TEXT_RE.search(desc) or _DATE_LIKE_RE.match(desc)):
            if _is_blank(it.get("customer_part_number")) and _is_blank(it.get("mpn")):
                continue

        if not _item_is_meaningful(it):
            continue

        it = dict(it)
        it["qty_required"] = _norm_qty(it.get("qty_required"))
        it["qps"] = _norm_qty(it.get("qps"))

        # If Customer Part not available, fallback to MPN
        if not _norm_str(it.get("customer_part_number")) and _norm_str(it.get("mpn")):
            it["customer_part_number"] = _norm_str(it.get("mpn"))

        # Ensure source filename is stored consistently
        it["source_file_name"] = _best_source_file_name(it)
        if it.get("source_file_name") and not it.get("attachment_names"):
            it["attachment_names"] = it.get("source_file_name")

        cleaned_items.append(it)

    # ✅ IMPORTANT: replace items only if parsed items exist in THIS email.
    if cleaned_items:
        QuoteItem.query.filter_by(quote_id=quote.id).delete(synchronize_session=False)
        db.session.flush()

        quote_seed = (
            quote.custom_rfq_id
            or quote.conversation_id
            or quote.original_message_id
            or quote.internet_message_id
            or str(quote.id)
        )

        for i, it in enumerate(cleaned_items, start=1):
            qi = QuoteItem(
                quote=quote,
                line_no=i,
                customer_part_number=_norm_str(it.get("customer_part_number")) or None,
                customer_description=_norm_str(it.get("customer_description")) or None,
                customer_make=_norm_str(it.get("customer_make")) or None,

                ms_suggested_part=_norm_str(it.get("ms_suggested_part")) or None,
                ms_suggested_make=_norm_str(it.get("ms_suggested_make")) or None,

                qty_required=_norm_str(it.get("qty_required")) or None,
                qps=_norm_str(it.get("qps")) or None,
                urgency=_norm_str(it.get("urgency")) or None,
                comments=_norm_str(it.get("comments")) or None,
                mpn=_norm_str(it.get("mpn")) or None,
                target_price=_norm_str(it.get("target_price")) or None,
                attachment_names=_norm_str(it.get("attachment_names")) or None,
            )

            # Optional: store explicit source_file_name if your QuoteItem model has it
            if hasattr(qi, "source_file_name"):
                try:
                    setattr(qi, "source_file_name", _norm_str(it.get("source_file_name")) or None)
                except Exception:
                    pass

            if hasattr(qi, "line_hash"):
                try:
                    setattr(qi, "line_hash", _stable_line_hash(quote_seed, it))
                except Exception:
                    pass

            db.session.add(qi)

    db.session.commit()
    return quote
