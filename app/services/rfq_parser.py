# rfq_parser.py
# Adds adjacent-line key/value injection for HTML-table-like replies
# Normalizes SOP Date to MM/DD/YYYY (SFDC-friendly) during project value cleaning

import re
import io
import os
import base64
from typing import Dict, Any, List, Tuple, Optional
from io import StringIO

import logging
import warnings

logger = logging.getLogger(__name__)

try:
    import pandas as pd  # type: ignore
except Exception:
    logger.warning("Optional dependency 'pandas' not found. Some parsing features will be disabled.")
    pd = None  # type: ignore

try:
    from bs4 import BeautifulSoup  # type: ignore
except Exception:
    logger.warning("Optional dependency 'beautifulsoup4' not found. HTML parsing will be limited.")
    BeautifulSoup = None  # type: ignore

try:
    from pypdf import PdfReader  # type: ignore
except Exception:
    logger.warning("Optional dependency 'pypdf' not found. PDF parsing will be limited.")
    PdfReader = None  # type: ignore

try:
    from docx import Document  # type: ignore
except Exception:
    logger.warning("Optional dependency 'python-docx' not found. Word document parsing will be disabled.")
    Document = None  # type: ignore

try:
    from pdfminer.high_level import extract_text_to_fp  # type: ignore
    from pdfminer.layout import LAParams  # type: ignore
    import pdfminer.high_level as _pdfminer_hl  # type: ignore
    _PDFMINER_AVAILABLE = True
except Exception:
    _PDFMINER_AVAILABLE = False


from config import INTERNAL_DOMAIN
FREE_EMAIL_DOMAINS = {
    "gmail.com",
    "outlook.com",
    "hotmail.com",
    "yahoo.com",
    "rediffmail.com",
    "icloud.com",
    "aol.com",
    "proton.me",
    "protonmail.com",
}

# --------------------------
# OCR hook (optional)
# --------------------------
ENABLE_OCR = False  # set True after implementing ocr_image_bytes_to_text()


def ocr_image_bytes_to_text(image_bytes: bytes, filename: str = "") -> str:
    """
    Plug-in OCR hook for PNG/JPG/scanned PDF page images.
    Implement with Azure AI Vision OCR or Tesseract.
    Return extracted text.

    Default: disabled -> returns "".
    """
    return ""


# --------------------------
# Basic helpers
# --------------------------
def _safe_str(s: Any) -> str:
    return (s or "").strip()


def _safe_email(s: Any) -> str:
    return _safe_str(s).lower()


def _is_external(email: str) -> bool:
    email = _safe_email(email)
    if not email or "@" not in email:
        return False
    domain = email.split("@", 1)[1].lower().strip()
    return domain != INTERNAL_DOMAIN

def _is_auto_reply(message: Dict[str, Any]) -> bool:
    """
    Detect auto-reply / OOO / system-generated emails.
    """
    # ---- 1) Header-based detection (most reliable) ----
    headers = message.get("internetMessageHeaders") or []
    for h in headers:
        name = (h.get("name") or "").lower()
        value = (h.get("value") or "").lower()

        if name == "auto-submitted" and "auto" in value:
            return True
        if name in ("x-autoreply", "x-autoresponder", "x-auto-response-suppress"):
            return True
        if name == "precedence" and value in ("bulk", "auto_reply"):
            return True
        if name == "x-ms-exchange-inbox-rules-loop":
            return True

    # ---- 2) Subject-based detection ----
    subject = (message.get("subject") or "").lower()
    auto_subject_keywords = [
        "out of office",
        "automatic reply",
        "auto reply",
        "autoreply",
        "ooo",
        "vacation",
        "away from office",
    ]
    if any(k in subject for k in auto_subject_keywords):
        return True

    # ---- 3) Sender mailbox patterns ----
    frm = (message.get("from") or {}).get("emailAddress") or {}
    email = (frm.get("address") or "").lower()
    if any(email.startswith(p) for p in (
        "noreply@", "no-reply@", "donotreply@", "mailer-daemon@", "postmaster@"
    )):
        return True

    return False

def is_auto_reply(message: Dict[str, Any]) -> bool:
    """
    Public helper (safe import from other modules).
    """
    return _is_auto_reply(message)


def _get_external_sender_name(message: Dict[str, Any], expected_email: str) -> str:
    """
    Return sender display name ONLY if message.from matches expected_email and is external.
    Prevents overwriting customer identity with a different external sender.
    """
    try:
        frm = (message.get("from") or {}).get("emailAddress") or {}
        email = (frm.get("address") or "").lower().strip()
        name = (frm.get("name") or "").strip()

        if email and expected_email and email == expected_email.lower().strip() and _is_external(email):
            return name
    except Exception:
        pass
    return ""


def _first_external_from_list(recip_list: Any) -> str:
    for r in (recip_list or []):
        addr = (((r or {}).get("emailAddress") or {}).get("address") or "").strip()
        if _is_external(addr):
            return _safe_email(addr)
    return ""



def _extract_emails_from_text(text: str) -> List[str]:
    if not text:
        return []
    return re.findall(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", text, flags=re.IGNORECASE)

def _extract_customer_message_block(full_text: str, customer_email: str) -> str:
    """
    Return the email-chain block that most likely belongs to customer_email.
    We look for the deepest (oldest) chunk containing that email.
    """
    if not full_text:
        return ""
    if not customer_email:
        return full_text

    t = full_text.replace("\r\n", "\n").replace("\r", "\n")
    ce = customer_email.lower().strip()

    # Split at common reply separators
    parts = re.split(
        r"(?im)^\s*(?:-----original message-----|(?=from:\s)|on .+ wrote:)\s*",
        t
    )

    # Find chunks containing customer email; pick deepest chunk (oldest)
    candidates = [p for p in parts if ce in p.lower()]
    if candidates:
        return candidates[-1].strip()

    # fallback: return full body if chunk not found
    return t

def _name_from_quoted_headers(body_text: str, target_email: str) -> str:
    """
    Try to extract display name for a given email from quoted Outlook headers.
    Examples matched:
      From: Girish Chavan <girish.chavan@vishay.com>
      Girish Chavan <girish.chavan@vishay.com>
    """
    if not body_text or not target_email:
        return ""

    t = body_text.replace("\r\n", "\n").replace("\r", "\n")
    email_re = re.escape(target_email.strip().lower())

    # 1) From: Name <email>
    m = re.search(rf"(?im)^\s*from:\s*([^\n<]+?)\s*<\s*{email_re}\s*>", t)
    if m:
        name = (m.group(1) or "").strip()
        if name and "@" not in name:
            return name[:80]

    # 2) Name <email> anywhere
    m = re.search(rf"(?im)\b([A-Za-z][A-Za-z .'-]{{2,80}}?)\s*<\s*{email_re}\s*>", t)
    if m:
        name = (m.group(1) or "").strip()
        if name and "@" not in name:
            return name[:80]

    return ""

def _extract_external_from_pairs(body_text: str) -> List[Tuple[str, str]]:
    """
    Extract (name, email) pairs from quoted Outlook headers:
      From: Name <email>
    Returns only EXTERNAL emails.
    """
    if not body_text:
        return []

    t = body_text.replace("\r\n", "\n").replace("\r", "\n")

    pairs: List[Tuple[str, str]] = []
    for m in re.finditer(
        r"(?im)^\s*from:\s*(.*?)\s*<\s*([A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,})\s*>",
        t,
    ):
        name = (m.group(1) or "").strip()
        email = (m.group(2) or "").strip().lower()
        if email and _is_external(email):
            pairs.append((name[:80], email))
    return pairs

def _items_from_email_body_html_tables(body_html: str, source_file_name: str = "Email Body") -> List[Dict[str, Any]]:
    """
    Extract line items from HTML tables inside the email body using pandas.read_html.
    This preserves columns (MPN/Make/Target/Annual Qty etc.) unlike plain-text flattening.
    """
    if pd is None:
        return []
    if not body_html or "<table" not in body_html.lower():
        return []

    all_dfs = []
    try:
        dfs1 = pd.read_html(StringIO(body_html))
        logger.debug("read_html normal tables: %d", len(dfs1))
        all_dfs.extend(dfs1)
    except Exception as e:
        logger.debug("read_html normal failed: %r", e)

    try:
        dfs2 = pd.read_html(StringIO(body_html), header=None)
        logger.debug("read_html header=None tables: %d", len(dfs2))
        all_dfs.extend(dfs2)
    except Exception as e:
        logger.debug("read_html header=None failed: %r", e)

    logger.debug("total dfs from body_html: %d", len(all_dfs))


    if not all_dfs:
        return []

    items = []
    for df in all_dfs:
        # ✅ IMPORTANT: infer header first (for attachments); for body tables it still works
        df = _infer_header_row(df)

        try:
            cols = [str(c).strip() for c in list(df.columns)]
        except Exception:
            cols = []

        cols_low = [c.lower() for c in cols]

        # ❌ Skip "Project Details" type tables
        if any("project details" in c for c in cols_low) or (
            any("customer name" in c for c in cols_low) and any("project name" in c for c in cols_low)
        ):
            continue

        mapped = [_map_table_header(c) for c in cols]
        mapped_set = set([m for m in mapped if m])

        # ✅ Require RFQ-like shape
        strong = (
            ("mpn" in mapped_set and "qty_required" in mapped_set) or
            ("mpn" in mapped_set and "customer_make" in mapped_set) or
            ("customer_part_number" in mapped_set and "qty_required" in mapped_set)
        )
        if not strong:
            continue

        got = _items_from_dataframe(df, source_file_name=source_file_name)
        if got:
            items.extend(got)

    # ✅ NEW: de-duplicate rows coming from multiple dfs
    deduped: List[Dict[str, Any]] = []
    seen_keys = set()

    for it in items:
        key = (
            it.get("customer_part_number", ""),
            it.get("mpn", ""),
            it.get("customer_description", ""),
            it.get("customer_make", ""),
            it.get("qty_required", ""),
            it.get("target_price", ""),
        )
        if key in seen_keys:
            continue
        seen_keys.add(key)
        deduped.append(it)

    return deduped

def pick_first_external_email(message: Dict[str, Any]) -> str:
    rt = _first_external_from_list(message.get("replyTo"))
    if rt:
        return rt

    # from (Graph sender)
    frm = ""
    try:
        frm = ((message.get("from") or {}).get("emailAddress") or {}).get("address") or ""
    except Exception:
        frm = ""
    frm = _safe_email(frm or message.get("sender_email", ""))

    if _is_external(frm):
        return frm

    body_obj = message.get("body") or {}
    body_html = body_obj.get("content", "") if isinstance(body_obj, dict) else str(body_obj or "")
    body_text = _html_to_text(body_html)

    # ✅ Prefer external identities from quoted "From:" headers in chain
    pairs = _extract_external_from_pairs(body_text)
    if pairs:
        # deepest = oldest in chain = usually real customer
        return pairs[-1][1]

    # fallback: still check preview text if needed (optional)
    body_preview = message.get("body_preview", "") or message.get("bodyPreview", "") or ""
    for e in _extract_emails_from_text(body_preview):
        e = _safe_email(e)
        if _is_external(e):
            return e

    # final fallback
    return frm



def domain_to_company(domain: str) -> str:
    d = (domain or "").lower().strip()
    if not d:
        return "Unknown"
    if d in FREE_EMAIL_DOMAINS:
        return "Individual"
    base = d.split(".")[0]
    base = re.sub(r"[-_]+", " ", base).strip()
    base = " ".join([w.capitalize() for w in base.split() if w])
    return base or "Unknown"


def get_customer_company_from_email_chain(message: Dict[str, Any]) -> Tuple[str, str]:
    customer_email = pick_first_external_email(message)
    if customer_email and "@" in customer_email:
        domain = customer_email.split("@", 1)[1].lower().strip()
        return domain_to_company(domain), customer_email
    return "Unknown", customer_email or ""


def _html_to_text(body: str) -> str:
    if not body:
        return ""
    low = body.lower()
    if all(tag not in low for tag in ("<html", "<body", "<table", "<div", "<p", "<br")):
        return body

    if BeautifulSoup is not None:
        try:
            soup = BeautifulSoup(body, "lxml")  # type: ignore
        except Exception:
            soup = BeautifulSoup(body, "html.parser")  # type: ignore
        txt = soup.get_text("\n", strip=True)
        return re.sub(r"\n{3,}", "\n\n", txt).strip()

    txt = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", body)
    txt = re.sub(r"(?is)<br\s*/?>", "\n", txt)
    txt = re.sub(r"(?is)</p\s*>", "\n", txt)
    txt = re.sub(r"(?is)</tr\s*>", "\n", txt)
    txt = re.sub(r"(?is)</td\s*>", "  ", txt)
    txt = re.sub(r"(?is)<[^>]+>", " ", txt)
    txt = txt.replace("&nbsp;", " ").replace("&amp;", "&")
    txt = re.sub(r"[ \t]{2,}", " ", txt)
    return re.sub(r"\n{3,}", "\n\n", txt).strip()


_SIGNATURE_CUE_RE = re.compile(
    r"(?im)^\s*(thanks\s*&\s*regards|thanks\s*and\s*regards|kind\s*regards|best\s*regards|regards|thanks|warm\s*regards)\s*,?\s*$"
)
_REPLY_CUE_RE = re.compile(
    r"(?im)^\s*(from:\s|sent:\s|to:\s|subject:\s|cc:\s|-----original message-----|__+)\s*"
)


def _strip_signature_and_quoted(text: str) -> str:
    """
    Outlook sometimes puts From:/To:/Subject: at the TOP of the body.
    Fix: only cut if the reply-cue appears AFTER some real user content.
    """
    if not text:
        return ""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")

    cut_idx = None
    for i, line in enumerate(lines):
        if _REPLY_CUE_RE.search(line or ""):
            cut_idx = i
            break

    if cut_idx is not None and cut_idx <= 2:
        cut_idx = None

    sig_idx = None
    for i, line in enumerate(lines):
        if _SIGNATURE_CUE_RE.search(line or ""):
            sig_idx = i
            break

    if cut_idx is not None:
        lines = lines[:cut_idx]
    elif sig_idx is not None:
        lines = lines[:sig_idx]

    out = "\n".join(lines).strip()
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def _email_local_to_name(email: str) -> str:
    if not email or "@" not in email:
        return ""
    local = email.split("@", 1)[0]
    parts = [p for p in re.split(r"[._\-0-9]+", local) if p]
    return " ".join(p.capitalize() for p in parts)[:80]

# --------------------------
# External signature parsing (Name + Mobile) - STRONG VERSION
# --------------------------
_PHONE_ANY_RE = re.compile(r"(?i)(?:\+?\d[\d\s\-\(\)./]{7,}\d)")
_PHONE_LABELED_RE = re.compile(
    r"(?im)\b(mobile|mob|cell|phone|tel|telephone|contact|ph|m)\b"
    r"\s*[:\-]?\s*(\+?\d[\d\s\-\(\)./]{7,}\d)"
)

_SIGNATURE_CUT_RE = re.compile(
    r"(?im)^\s*(thanks|regards|best regards|kind regards|warm regards|thank you)\s*,?\s*$"
)
_SIGNATURE_DELIM_RE = re.compile(r"(?m)^\s*(--|__+|==+)\s*$")
_SENT_FROM_RE = re.compile(r"(?im)^\s*sent\s+from\s+my\s+.+$")

def _clean_phone(raw: str) -> str:
    if not raw:
        return ""
    s = raw.strip()

    # keep only digits and leading +
    plus = "+" if s.lstrip().startswith("+") else ""
    digits = re.sub(r"\D", "", s)

    # basic validation: too short/too long => ignore
    if len(digits) < 10 or len(digits) > 15:
        return ""

    # common cleanup: if it looks like +91xxxxxxxxxx or 91xxxxxxxxxx, keep as +91...
    if len(digits) == 12 and digits.startswith("91"):
        return "+91" + digits[2:]
    if len(digits) == 11 and digits.startswith("0"):
        # 0XXXXXXXXXX -> XXXXXXXXXX
        digits = digits[1:]
        if len(digits) != 10:
            return ""

    return (plus + digits)[:30]

def _extract_signature_block(full_text: str) -> str:
    if not full_text:
        return ""
    t = full_text.replace("\r\n", "\n").replace("\r", "\n")

    # remove quoted thread below
    cut = re.split(r"(?im)\n(?:from:|sent:|to:|subject:|cc:|-----original message-----)", t, maxsplit=1)[0]

    # 1) preferred: last "Regards/Thanks" style sign-off
    hits = list(_SIGNATURE_CUT_RE.finditer(cut))
    if hits:
        start = hits[-1].start()
        return cut[start:].strip()

    # 2) signature delimiter like "--"
    d = list(_SIGNATURE_DELIM_RE.finditer(cut))
    if d:
        start = d[-1].start()
        return cut[start:].strip()

    # 3) "Sent from my iPhone" footer
    sf = list(_SENT_FROM_RE.finditer(cut))
    if sf:
        start = sf[-1].start()
        return cut[start:].strip()

    # 4) fallback: last N lines (helps when people don’t use Regards/Thanks)
    lines = [ln.rstrip() for ln in cut.split("\n") if ln.strip()]
    if not lines:
        return ""
    return "\n".join(lines[-12:]).strip()

def _parse_name_and_mobile_from_signature(sig: str, fallback_email: str) -> Tuple[str, str]:
    name = ""
    phone = ""

    if sig:
        lines = [ln.strip() for ln in sig.split("\n") if ln.strip()]

        # NAME: choose first reasonable "person-like" line
        # skip lines that are clearly not names
        for ln in lines[:6]:
            if "@" in ln:
                continue
            if _PHONE_ANY_RE.search(ln):
                continue
            if re.search(r"(?i)\b(mobile|phone|tel|email|www|gst|fax)\b", ln):
                continue
            # must have letters (avoid pure designations/codes)
            if re.search(r"[A-Za-z]", ln) and len(ln) <= 80:
                name = ln[:80]
                break

        # PHONE: labeled phone first (Mobile:, M:, Phone:)
        m = _PHONE_LABELED_RE.search(sig)
        if m:
            phone = _clean_phone(m.group(2))

        # if still not found, fallback to any phone-like pattern (but cleaned+validated)
        if not phone:
            cand = _PHONE_ANY_RE.findall(sig)
            for c in cand:
                p = _clean_phone(c)
                if p:
                    phone = p
                    break

    if not name:
        name = _email_local_to_name(fallback_email)

    return name, phone


# --------------------------
# Project Details parsing (same as your current)
# --------------------------
_BULLET = r"(?:[-•*>\u2022\u2013\u2014]\s*)?"

_PROJECT_FIELD_PATTERNS = [
    ("customer_name",         rf"(?im)^\s*{_BULLET}customer\s*name\s*[:\-]\s*(.+?)\s*$"),
    ("project_name",          rf"(?im)^\s*{_BULLET}project\s*name\s*[:\-]\s*(.+?)\s*$"),
    ("application",           rf"(?im)^\s*{_BULLET}application\s*[:\-]\s*(.+?)\s*$"),
    ("currency",              rf"(?im)^\s*{_BULLET}currency(\s*iso\s*code)?\s*[:\-]\s*(.+?)\s*$"),
    ("annual_quantity",       rf"(?im)^\s*{_BULLET}(expected\s*)?annual\s*(usage|qty|quantity)\s*(\([^)]*\))?\s*[:\-]\s*(.+?)\s*$"),
    ("sop_date",              rf"(?im)^\s*{_BULLET}sop\s*(\([^)]*\))?\s*[:\-]\s*(.+?)\s*$"),
    ("end_customer_name",     rf"(?im)^\s*{_BULLET}end\s*customer\s*[:\-]\s*(.+?)\s*$"),
    ("equivalent_acceptance", rf"(?im)^\s*{_BULLET}(is\s*)?(alternate|equivalent)\s*(acceptable)?\s*(\([^)]*\))?\s*[:\-]\s*(yes|no|y|n)\s*$"),
    ("stage_of_project",      rf"(?im)^\s*{_BULLET}(rfq\s*)?stage\s*(of\s*project)?\s*(\([^)]*\))?\s*[:\-]\s*(.+?)\s*$"),
    ("segment",               rf"(?im)^\s*{_BULLET}segment\s*(\([^)]*\))?\s*[:\-]\s*(.+?)\s*$"),
]

_PROJECT_INLINE_PATTERNS = [
    ("project_name",          r"(?im)\bproject\s*name\b\s*[:\-]\s*([^\n\r]+)"),
    ("application",           r"(?im)\bapplication\b\s*[:\-]\s*([^\n\r]+)"),
    ("currency",              r"(?im)\bcurrency(\s*iso\s*code)?\b\s*[:\-]\s*([^\n\r]+)"),
    ("annual_quantity",       r"(?im)\b(eau|annual\s*usage|annual\s*qty|annual\s*quantity)\b\s*(\([^)]*\))?\s*[:\-]?\s*([0-9][0-9, .]*\s*[kKmM]?)"),
    ("sop_date",              r"(?im)\bsop\b\s*(\([^)]*\))?\s*[:\-]\s*([^\n\r]+)"),
    ("end_customer_name",     r"(?im)\bend\s*customer\b\s*[:\-]\s*([^\n\r]+)"),
    ("equivalent_acceptance", r"(?im)\b(alternate|equivalent)\s*(acceptable)?\b\s*(\([^)]*\))?\s*[:\-]?\s*(yes|no|y|n)\b"),
    ("stage_of_project",      r"(?im)\b(rfq\s*)?stage\b\s*(\([^)]*\))?\s*[:\-]\s*([^\n\r]+)"),
    ("segment",               r"(?im)\bsegment\b\s*(\([^)]*\))?\s*[:\-]\s*([^\n\r]+)"),
]


def _is_blank(v: Any) -> bool:
    s = str(v or "").strip().lower()
    return s in ("", "nan", "none", "null", "n/a", "na", "-", "—", "–")


# ✅ NEW: SOP date normalization to MM/DD/YYYY (SFDC-friendly)
def _normalize_sop_date_to_mmddyyyy(raw: str) -> str:
    """
    Normalize SOP Date into MM/DD/YYYY string.
    Accepts:
      - MM/DD/YYYY
      - DD/MM/YYYY (common in India)
      - MM/YYYY  (assumes day=01)
      - MM-YYYY or MM.YYYY
    Notes:
      - If ambiguous (both <= 12), prefer MM/DD/YYYY (as requested).
    """
    s = (raw or "").strip()
    if not s:
        return ""

    s = re.sub(r"\s+", "", s)
    s = s.replace("-", "/").replace(".", "/")

    # MM/YYYY (no day)
    m = re.fullmatch(r"(\d{1,2})/(\d{4})", s)
    if m:
        mm = int(m.group(1))
        yyyy = int(m.group(2))
        if 1 <= mm <= 12:
            return f"{mm:02d}/01/{yyyy:04d}"
        return ""

    # DD/MM/YYYY or MM/DD/YYYY
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{2,4})", s)
    if not m:
        return ""

    a = int(m.group(1))
    b = int(m.group(2))
    y = int(m.group(3))
    if y < 100:
        y += 2000

    # If either part > 12, that must be the day
    if a > 12 and 1 <= b <= 12:
        dd, mm = a, b
    elif b > 12 and 1 <= a <= 12:
        mm, dd = a, b
    else:
        # Ambiguous (both <= 12) → prefer MM/DD/YYYY
        mm, dd = a, b

    if not (1 <= mm <= 12 and 1 <= dd <= 31):
        return ""

    return f"{mm:02d}/{dd:02d}/{y:04d}"

def _sanitize_stage_of_project(v: str) -> str:
    s = (v or "").strip()
    if not s:
        return ""

    low = s.lower()

    # guard against label bleed
    bad_tokens = [
        "segment",
        "application",
        "currency",
        "sop",
        "end customer",
        "project name",
        "customer name",
    ]
    if any(tok in low for tok in bad_tokens):
        return ""

    if "proto" in low:
        return "Proto"
    if "bidding" in low:
        return "Bidding"
    if "buying" in low:
        return "Buying"

    return ""

# ✅ Segment picklist allowed values (must match SFDC exactly)
_SEGMENT_ALLOWED = {
    "Trader": "Trader",
    "Lighting": "Lighting",
    "Defence": "Defence",
    "Industrial": "Industrial",
    "Automotive": "Automotive",
    "EMS": "EMS",
    "Others": "Others",
    "IoT": "IoT",
    "Mobile": "Mobile",
    "Telecom": "Telecom",
    "Consumer": "Consumer",
    "Power": "Power",
    "Medical": "Medical",
    "Solar": "Solar",
    "Design House": "Design House",
    "OEM": "OEM",
    "Metering": "Metering",
}

def _sanitize_segment(v: str) -> str:
    """
    Salesforce restricted picklist safety for Segment.
    Returns exact picklist value or "".
    """
    s = (v or "").strip()
    if not s:
        return ""

    # normalize spacing
    s2 = re.sub(r"\s+", " ", s).strip().lower()

    # direct match against allowed values (case-insensitive)
    for k, canon in _SEGMENT_ALLOWED.items():
        if s2 == k.lower():
            return canon

    # small alias support (optional, helps real emails)
    alias = {
        "iot": "IoT",
        "designhouse": "Design House",
        "design house": "Design House",
    }
    if s2 in alias:
        return alias[s2]

    return ""

def _clean_project_value(key: str, val: str) -> str:
    v = (val or "").strip()
    if not v:
        return ""
    
    # ✅ NEW: remove garbage prefixes like ": Industrial" / "- Proto" etc.
    v = re.sub(r"^[\s:\-–—]+", "", v).strip()
    v = re.sub(r"\s{2,}", " ", v).strip()

    if not v:
        return ""
    
    if key == "stage_of_project":
        return _sanitize_stage_of_project(v)
    
    if key == "segment":
        return _sanitize_segment(v)
    
    if key == "currency":
        return v

    if key == "equivalent_acceptance":
        return "YES" if v.lower() in ("yes", "y", "true", "1") else "NO"

    if key == "annual_quantity":
        return _clean_qty(v)

    if key == "sop_date":
        return _normalize_sop_date_to_mmddyyyy(v)

    return v

# ✅ NEW: Adjacent-line label/value injector for HTML-table-like replies
def _inject_kv_from_adjacent_lines(text: str) -> str:
    lines = [ln.rstrip() for ln in (text or "").splitlines()]
    out = []
    i = 0

    label_re = re.compile(
        r"^(Customer Name|End Customer|Project Name|Project|Customer Part Number|Customer Part Description|Customer Make|Stage of Project|Segment|Application|SOP|Currency|Quote Type|Order Type)\s*$",
        re.I,
    )
    ignore_re = re.compile(r"^(please select|select|choose)\b", re.I)

    def _is_option_hint(s: str) -> bool:
        low = (s or "").strip().lower()
        return low in {
            "proto",
            "bidding",
            "buying",
            "inr",
            "usd",
            "eur",
        }

    while i < len(lines):
        cur = (lines[i] or "").strip()

        if not cur:
            out.append(lines[i])
            i += 1
            continue

        if label_re.match(cur) and ":" not in cur:
            j = i + 1
            while j < len(lines) and not (lines[j] or "").strip():
                j += 1

            if j < len(lines):
                nxt = (lines[j] or "").strip()
                if (
                    nxt
                    and not ignore_re.match(nxt)
                    and not _is_option_hint(nxt)
                    and not label_re.match(nxt)
                ):
                    out.append(f"{cur}: {nxt}")
                    i = j + 1
                    continue

        out.append(lines[i])
        i += 1

    return "\n".join(out)


def _extract_project_details_from_text_block(t: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {}

    # ✅ NEW: make table-like replies compatible with existing regex (no other logic changed)
    t = _inject_kv_from_adjacent_lines(t)

    for key, pat in _PROJECT_FIELD_PATTERNS:
        m = re.search(pat, t)
        if not m:
            continue
        raw = (m.group(m.lastindex) or "").strip() if m.lastindex else ""
        cleaned = _clean_project_value(key, raw)
        if cleaned:
            out[key] = cleaned

    for key, pat in _PROJECT_INLINE_PATTERNS:
        if key in out:
            continue
        m = re.search(pat, t)
        if not m:
            continue
        raw = (m.group(m.lastindex) or "").strip() if m.lastindex else ""
        cleaned = _clean_project_value(key, raw)
        if cleaned:
            out[key] = cleaned
    return out


def parse_project_details_from_text(text: str) -> Dict[str, Any]:
    t_full = (text or "").strip()
    if not t_full:
        return {}
    t_new = _strip_signature_and_quoted(t_full)

    a = _extract_project_details_from_text_block(t_new)
    if len(a.keys()) < 3:
        b = _extract_project_details_from_text_block(t_full)
        for k, v in b.items():
            if _is_blank(a.get(k)) and not _is_blank(v):
                a[k] = v
    return a


def _merge_header(base: Dict[str, Any], incoming: Dict[str, Any]) -> Dict[str, Any]:
    merged = dict(base or {})
    for k, v in (incoming or {}).items():
        if _is_blank(v):
            continue
        if _is_blank(merged.get(k)):
            merged[k] = v
    return merged


# --------------------------
# LINE ITEM NORMALIZATION
# --------------------------
def _clean_qty(v: Any) -> str:
    """
    Robust qty normalizer for RFQ parsing.

    Handles:
      - 1000, 1,000, 1 000, 5,00,000
      - 1000pcs, 1000 pcs, 1000 nos, 1000 units
      - 1K, 10K, 2.5K
      - 1M, 0.75M, 2.5M
      - ranges: 1k-2k, 1000 to 2000, 1000~2000  -> uses MAX
      - approx / inequality: >1000, >=1k, ~500, approx 2k

    Returns digits-only string, or "" if cannot confidently parse.
    """
    s = _safe_str(v)
    if not s:
        return ""

    raw = s.strip().lower()

    # quick reject: avoid picking up units that are clearly not qty
    # (this reduces false positives in description lines)
    if re.search(r"(?i)\b(v|volt|ohm|uf|nf|pf|mhz|ghz|mm|cm|in|inch|kg|g|mg)\b", raw):
        # still allow if explicit pcs/units present (then it's likely qty)
        if not re.search(r"(?i)\b(pcs|pieces|units|nos|qty|quantity)\b", raw):
            return ""

    # normalize common noise words
    raw = re.sub(r"(?i)\b(approx|approximately|about|around|nearly|est\.?|estimate)\b", "", raw)
    raw = raw.replace("≥", ">=").replace("≤", "<=").replace("–", "-").replace("—", "-")

    # remove explicit unit words (keep k/m suffix)
    raw = re.sub(r"(?i)\b(pcs|pc|pieces|units|nos\.?|no\.?)\b", "", raw)

    # collapse spaces
    raw = re.sub(r"\s+", " ", raw).strip()

    # If it's a range, pick MAX (safer for supply planning)
    # examples: 1k-2k, 1000 to 2000, 1000~2000
    m_range = re.search(r"(?i)(.+?)\s*(?:-|~|to)\s*(.+)", raw)
    if m_range:
        left = m_range.group(1).strip()
        right = m_range.group(2).strip()
        a = _clean_qty(left)
        b = _clean_qty(right)
        if a.isdigit() and b.isdigit():
            return str(max(int(a), int(b)))
        # if one side parses, use that
        if b.isdigit():
            return b
        if a.isdigit():
            return a
        return ""

    # remove inequality symbols (">= 1k" -> "1k")
    raw = re.sub(r"^[<>=\s]+", "", raw).strip()

    # normalize "million/thousand" words into suffix only if clearly used as qty
    # (optional but safe enough after removing units)
    raw = re.sub(r"(?i)\bthousand(s)?\b", "k", raw)
    raw = re.sub(r"(?i)\bmillion(s)?\b", "m", raw)

    # pattern: number + suffix (k/m)
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([kmb])", raw)
    if m:
        num = float(m.group(1))
        suf = m.group(2)
        mult = 1000 if suf == "k" else 1000000 if suf == "m" else 1000000000
        val_int = int(round(num * mult))
        return str(val_int)

    # pattern: plain number with commas/spaces inside
    # Keep only digits
    digits = re.sub(r"[^\d]", "", raw)
    if digits:
        # avoid super short noisy values like "1" that came from "c1k" etc.
        return digits.strip()

    return ""


def _clean_pn(v: Any) -> str:
    s = _safe_str(v)
    if not s:
        return ""
    s = s.strip(" \t\r\n\"'[](){}")
    s = re.sub(r"\s+", "", s)
    s = re.sub(r"[^A-Za-z0-9._+\-\/#]", "", s)
    return s


def _clean_mpn(v: Any) -> str:
    s = _safe_str(v)
    if not s:
        return ""
    s = s.strip(" \t\r\n\"'[](){}")
    s = re.sub(r"\s+", "", s)
    s = re.sub(r"[^A-Za-z0-9._+\-\/#]", "", s)
    return s


def _clean_make(v: Any) -> str:
    return _safe_str(v)


def _clean_price(v: Any) -> str:
    s = _safe_str(v)
    if not s:
        return ""
    # keep digits + dot only (store as string; SFDC mapper converts)
    m = re.search(r"[-+]?\d[\d,]*(?:\.\d+)?", s)
    return (m.group(0).replace(",", "") if m else "").strip()


def _normalize_item(it: Dict[str, Any], source_file_name: str = "") -> Dict[str, Any]:
    """
    Ensures keys exist and values are cleaned.
    Adds per-line source_file_name / attachment_names.
    """
    out = {
        "customer_part_number": _clean_pn(it.get("customer_part_number")),
        "mpn": _clean_mpn(it.get("mpn")),
        "customer_description": _safe_str(it.get("customer_description")),
        "customer_make": _clean_make(it.get("customer_make")),

        "ms_suggested_part": _clean_mpn(it.get("ms_suggested_part")),
        "ms_suggested_make": _clean_make(it.get("ms_suggested_make")),

        "qty_required": _clean_qty(it.get("qty_required")),
        "qps": _clean_qty(it.get("qps")),
        "target_price": _clean_price(it.get("target_price")),
        # store file name for this line
        "source_file_name": _safe_str(source_file_name),
        # keep backward compatibility with your QuoteItem field
        "attachment_names": _safe_str(source_file_name),
    }

    # ✅ If Customer Part missing -> use MPN
    if not out["customer_part_number"] and out["mpn"]:
        out["customer_part_number"] = out["mpn"]

    return out


def _item_has_any_value(it: Dict[str, Any]) -> bool:
    return any(
        _safe_str(it.get(k))
        for k in (
            "customer_part_number",
            "mpn",
            "customer_description",
            "customer_make",
            "ms_suggested_part",
            "ms_suggested_make",
            "qty_required",
            "qps",
            "target_price",
        )
    )


def _looks_like_address_blob(text: str) -> bool:
    t = (text or "").lower()
    if not t:
        return False
    bad = [
        "address", "road", "street", "tower", "floor", "industrial area",
        "district", "state", "pin", "pincode", "zipcode", "zip", "near",
        "landmark", "building", "plot", "phase", "sector", "post office", "p.o",
    ]
    return any(w in t for w in bad)


def _looks_like_make_token(s: str) -> bool:
    s = (s or "").strip()
    if not s or len(s) > 40:
        return False
    if _looks_like_address_blob(s):
        return False

    # ✅ Reject common MPN-ish patterns (digits+dots+dashes etc.)
    # Examples: P2.2KGTR-ND, AD8628ARTZ-REEL7, CAY16-000J4LF
    if re.search(r"\d", s):
        # too many digits usually means part number, not manufacturer name
        if sum(ch.isdigit() for ch in s) >= 3:
            return False
        # digits combined with '-' or '.' strongly suggests MPN
        if "-" in s or "." in s:
            return False

    # ✅ Make names are typically words (letters, spaces, &, .)
    return bool(re.fullmatch(r"[A-Za-z][A-Za-z .&]{1,39}", s))

# --------------------------
# HEADER MATCHING (EXPANDED)
# --------------------------
_TABLE_HEADER_MAP = {
    # Customer Part Number
    "customer part number": "customer_part_number",
    "customer part": "customer_part_number",
    "customer pn": "customer_part_number",
    "cust part": "customer_part_number",
    "cpn": "customer_part_number",
    "item": "customer_part_number",
    "item no": "customer_part_number",
    "item code": "customer_part_number",
    "Material number": "customer_part_number",
    "part no": "customer_part_number",
    "p/n": "customer_part_number",
    "pn": "customer_part_number",
    "customer p/n": "customer_part_number",
    "cust p/n": "customer_part_number",
    "Part No": "customer_part_number",

    # MPN
    "mpn": "mpn",
    "mfr pn": "mpn",
    "manufacturer pn": "mpn",
    "manufacturer part number": "mpn",
    "manufacturer part no": "mpn",
    "mfr part no": "mpn",
    "mfg part number": "mpn",
    "mfg part no": "mpn",
    "mfg pn": "mpn",
    "mfr part": "mpn",
    "manufacturer part": "mpn",
    "mfg part": "mpn",
    "mfr part number": "mpn",
    "mfr part no": "mpn",
    "mfg part number": "mpn",
    "mfg part no": "mpn",
    "mfr pn": "mpn",
    "mfg pn": "mpn",
    "mfr part": "mpn",
    "mfg part": "mpn",
    "part number ": "mpn",
    "Mfr": "mpn",


    # Description
    "description": "customer_description",
    "desc": "customer_description",
    "item description": "customer_description",
    "item_desc": "customer_description",
    "part description": "customer_description",
    "part desc": "customer_description",
    "product description": "customer_description",
    "product desc": "customer_description",
    "child desc": "customer_description",

    # Make
    "make": "customer_make",
    "mfr": "customer_make",
    "manufacturer": "customer_make",
    "brand": "customer_make",
    "mfg": "customer_make",
    "mfr name": "customer_make",
    "manufacturer name": "customer_make",
    "brand name": "customer_make",
    "mfg name": "customer_make",
    "customer make": "customer_make",
    "mfr name": "customer_make",
    "mfg name": "customer_make",
    "manufacturer": "customer_make",
    "mfr": "customer_make",
    "mfg": "customer_make",


    # Qty Required
    "qty": "qty_required",
    "quantity": "qty_required",
    "qty required": "qty_required",
    "required qty": "qty_required",
    "annual qty": "qty_required",
    "annual quantity": "qty_required",
    "annual usage": "qty_required",
    "expected annual usage": "qty_required",
    "eau": "qty_required",
    "demand qty": "qty_required",
    "demand quantity": "qty_required",
    "required quantity": "qty_required",
    "order quantity": "qty_required",
    "order qty": "qty_required",
    "quantity required": "qty_required",
    "required qty": "qty_required",
    "needed qty": "qty_required",
    "needed quantity": "qty_required",
    "grand total": "qty_required",
    #"total": "qty_required",
    "total qty": "qty_required",
    "annual volume": "qty_required",
    "total quantity": "qty_required",
    "order qty": "qty_required",
    "order quantity": "qty_required",
    "quantity required": "qty_required",
    "pieces": "qty_required",
    "pcs": "qty_required",
    "units": "qty_required",
    "unit": "qty_required",
    "no. of pcs": "qty_required",
    "no of pcs": "qty_required",
    "no. of units": "qty_required",
    "no of units": "qty_required",
    "number of pcs": "qty_required",
    "number of units": "qty_required",
    "total pieces": "qty_required",
    "total units": "qty_required",
    "annual demand": "qty_required",
    "annual quantity": "qty_required",
    "annual qty": "qty_required",
    "annual usage": "qty_required",
    "eau": "qty_required",
    "expected annual usage": "qty_required",
    "annual qty": "qty_required",
    "annual quantity": "qty_required",
    "prd qty": "qty_required",
    "prd qty 100k": "qty_required",
    "prod qty": "qty_required",
    "prod qty 100k": "qty_required",
    "production qty": "qty_required",
    "demand": "qty_required",
    "demand qty": "qty_required",
    "req qty": "qty_required",
    "required quantity": "qty_required",
    "qty (pcs)": "qty_required",
    "qty pcs": "qty_required",
    "total requirement": "qty_required",

    # QPS
    "qps": "qps",
    "pcs/month": "qps",
    "monthly": "qps",
    "monthly usage": "qps",
    "qty per set": "qps",
    "quantity per set": "qps",
    "per set": "qps",
    "per month": "qps",
    "per set qty": "qps",
    "per set quantity": "qps",
    "per unit": "qps",
    "total qps": "qps",
    "qps total": "qps",

        # MS Suggested Part
    "ms suggested part": "ms_suggested_part",
    "ms suggested pn": "ms_suggested_part",
    "ms suggested mpn": "ms_suggested_part",
    "suggested part": "ms_suggested_part",
    "suggested pn": "ms_suggested_part",
    "suggested mpn": "ms_suggested_part",
    "ms mpn":"ms_suggested_part",

    # MS Suggested Make
    "ms suggested make": "ms_suggested_make",
    "suggested make": "ms_suggested_make",
    "ms make": "ms_suggested_make",

    # Target Price
    "target price": "target_price",
    "target cost": "target_price",
    "target rate": "target_price",
    "tp": "target_price",
    "unit price": "target_price",
    "price": "target_price",
    "target": "target_price",
    "cost": "target_price",
    "tp in inr": "target_price",
    "unit price": "target_price",
    "price/pc": "target_price",
    "unit cost": "target_price",
    "target price (usd)": "target_price",
    "tp (usd)": "target_price",
    "unit rate": "target_price",
    "TP $": "target_price",

}

_IGNORE_HEADERS = {
    "sr", "sr.", "sno", "s.no", "sl", "sl.", "sl no", "sl. no", "serial", "serial no",
    "#", "no", "index"
}


def _norm_header(s: str) -> str:
    s = (s or "").strip().lower()
    s = s.replace(":", "").replace("#", "")
    s = re.sub(r"\s+", " ", s)
    return s

from difflib import SequenceMatcher

def _fuzzy_best_match(hh: str) -> str:
    """
    Returns canonical key from _TABLE_HEADER_MAP using fuzzy similarity.
    Only returns if confidence is high enough to avoid wrong mapping.
    """
    best_key = ""
    best_score = 0.0

    for k in _TABLE_HEADER_MAP.keys():
        # quick token overlap boost (helps a lot for headers)
        hh_tokens = set(hh.split())
        k_tokens = set(k.split())
        overlap = len(hh_tokens & k_tokens)

        score = SequenceMatcher(None, hh, k).ratio() + (0.05 * overlap)
        if score > best_score:
            best_score = score
            best_key = k

    # threshold: avoid “hallucinated” mapping
    if best_score >= 0.78:
        return _TABLE_HEADER_MAP.get(best_key, "")
    return ""


def _map_table_header(h: str) -> str:
    hh = _norm_header(h)
    if hh in _IGNORE_HEADERS:
        return ""

    # exact match first
    if hh in _TABLE_HEADER_MAP:
        return _TABLE_HEADER_MAP[hh]

    # ✅ hard-guard: headers containing all three should always be MPN
    if ("mfr" in hh or "mfg" in hh or "manufacturer" in hh) and ("part" in hh) and ("number" in hh or "no" in hh):
        return "mpn"

    # ✅ substring match: LONGEST KEY WINS (prevents "part number" stealing "mfr part number")
    for k in sorted(_TABLE_HEADER_MAP.keys(), key=len, reverse=True):
        if k in hh:
            return _TABLE_HEADER_MAP[k]

    return _fuzzy_best_match(hh)


def _stringify(v: Any) -> str:
    if v is None:
        return ""
    s = str(v).strip()
    return "" if s.lower() in {"nan", "none", "null"} else s


def _infer_header_row(df_raw: Any) -> Any:
    if pd is None:
        return df_raw
    try:
        if df_raw is None or df_raw.empty:
            return df_raw
    except Exception:
        return df_raw

    # if columns already meaningful
    try:
        cols = [str(c) for c in list(df_raw.columns)]
        mapped = sum(1 for c in cols if _map_table_header(c))
        if mapped >= 2:
            return df_raw
    except Exception:
        pass

    # search for header row inside first 15 rows
    best_score = -10**9
    best_df = df_raw
    max_rows = min(15, len(df_raw.index))
    for r in range(max_rows):
        try:
            header = [str(x).strip() for x in df_raw.iloc[r].tolist()]
        except Exception:
            continue
        mapped = sum(1 for x in header if _map_table_header(x))
        texty = sum(1 for x in header if re.search(r"[A-Za-z]", str(x)))
        blanks = sum(
            1 for x in header
            if not str(x).strip() or str(x).strip().lower() in {"nan", "none", "null"}
        )
        score = mapped * 10 + texty * 2 - blanks * 2
        if score > best_score:
            best_score = score
            try:
                df2 = df_raw.iloc[r + 1 :].copy()
                df2.columns = header
                best_df = df2
            except Exception:
                best_df = df_raw
    return best_df


def _infer_make_from_row_unmapped(row_vals: List[str], already_used: set) -> str:
    for v in row_vals:
        vv = (v or "").strip()
        if not vv or vv in already_used:
            continue
        if _looks_like_make_token(vv):
            return vv
    return ""


def _items_from_dataframe(df: Any, source_file_name: str = "") -> List[Dict[str, Any]]:
    if pd is None:
        return []
    try:
        if df is None or df.empty:
            return []
    except Exception:
        return []

    df = _infer_header_row(df)

    cols_raw = list(df.columns)

    def _col_to_str(c: Any) -> str:
        # flatten MultiIndex tuples like ('Target', 'Price')
        if isinstance(c, tuple):
            c = " ".join([str(x) for x in c if x is not None])
        return str(c).strip()

    cols = [_col_to_str(c) for c in cols_raw]
    keys = [_map_table_header(c) for c in cols]

    keys = [_map_table_header(c) for c in cols]
    #print("DEBUG_COL_MAP:", list(zip(cols, keys)))

    if not any(
        k in {
            "customer_part_number",
            "mpn",
            "customer_description",
            "qty_required",
            "customer_make",
            "ms_suggested_part",
            "ms_suggested_make",
            "qps",
            "target_price",
        }
        for k in keys
    ):
        return []

    items: List[Dict[str, Any]] = []
    for _, row in df.iterrows():
        raw_vals = [_stringify(x) for x in row.tolist()]
        it: Dict[str, Any] = {}

        for idx, key in enumerate(keys):
            if not key:
                continue
            it[key] = _stringify(row.iloc[idx])

        norm = _normalize_item(it, source_file_name=source_file_name)
        if not _item_has_any_value(norm):
            continue

        # infer make if missing
        if not norm.get("customer_make"):
            used = set(
                x for x in [
                    norm.get("customer_part_number", ""),
                    norm.get("mpn", ""),
                    norm.get("customer_description", ""),
                    norm.get("qty_required", ""),
                    norm.get("qps", ""),
                    norm.get("target_price", ""),
                ] if x
            )
            inferred = _infer_make_from_row_unmapped(raw_vals, used)
            if inferred:
                norm["customer_make"] = inferred

        blob = " ".join([norm.get("customer_part_number",""), norm.get("customer_description",""), norm.get("customer_make","")]).strip()
        if _looks_like_address_blob(blob) and not norm.get("mpn") and not norm.get("customer_part_number"):
            continue

        items.append(norm)

    return items


# --------------------------
# Attachment decode + parsing
# --------------------------
def _decode_attachment_bytes(att: Dict[str, Any]) -> bytes:
    b = att.get("content_bytes")
    if isinstance(b, (bytes, bytearray)):
        return bytes(b)
    b2 = att.get("bytes")
    if isinstance(b2, (bytes, bytearray)):
        return bytes(b2)
    b64 = att.get("contentBytes")
    if isinstance(b64, str) and b64.strip():
        try:
            return base64.b64decode(b64)
        except Exception:
            return b""
    return b""


def _att_name(att: Dict[str, Any]) -> str:
    return (att.get("name") or "").strip()


def _att_ext(att: Dict[str, Any]) -> str:
    # prefer attachment_handler.py file_ext, else derive from name
    ext = (att.get("file_ext") or "").strip().lower()
    if ext:
        return ext
    name = _att_name(att).lower()
    _, e = os.path.splitext(name)
    return e.lower()


# --------------------------
# Deduplication
# --------------------------
def _deduplicate_items(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Remove exact-duplicate line items using a tuple key."""
    seen: set = set()
    out: List[Dict[str, Any]] = []
    for it in items:
        key = (
            (it.get("mpn") or "").upper(),
            (it.get("customer_part_number") or "").upper(),
            (it.get("qty_required") or ""),
            (it.get("target_price") or ""),
            (it.get("customer_make") or "").upper(),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    return out


# --------------------------
# PDF parsing (bulletproof)
# --------------------------
def _extract_pdf_text_pypdf(raw: bytes) -> str:
    """Text extraction via pypdf."""
    if PdfReader is None:
        return ""
    try:
        reader = PdfReader(io.BytesIO(raw))
        return "\n".join([(p.extract_text() or "") for p in reader.pages])
    except Exception as e:
        logger.warning("[PDF] pypdf extraction failed: %s", e)
        return ""


def _extract_pdf_text_pdfminer(raw: bytes) -> str:
    """Text extraction via pdfminer.six (better for columnar PDFs)."""
    if not _PDFMINER_AVAILABLE:
        return ""
    try:
        out_buf = io.StringIO()
        laparams = LAParams(line_margin=0.5, word_margin=0.1, char_margin=2.0)
        _pdfminer_hl.extract_text_to_fp(
            io.BytesIO(raw), out_buf, laparams=laparams, output_type="text", codec="utf-8"
        )
        return out_buf.getvalue()
    except Exception as e:
        logger.warning("[PDF] pdfminer extraction failed: %s", e)
        return ""


def _reconstruct_columnar_pdf_text(text: str) -> str:
    """
    Try to reconstruct tab-separated rows from space-aligned PDF text.
    Many columnar PDFs are extracted as: 'ABC123   AVX   1000   0.12'
    This function detects consistent multi-space gaps and converts them
    to tab separators so csv/table parsing works better.
    """
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return text

    # Find most common gap widths across lines that look like data rows
    # (only lines with 3+ large-gap segments are candidates)
    tab_lines = []
    for ln in lines:
        # Replace runs of 3+ spaces with tab (but not leading whitespace)
        stripped = ln.rstrip()
        rebuilt = re.sub(r"(\S)\s{3,}(\S)", r"\1\t\2", stripped)
        tab_lines.append(rebuilt)

    return "\n".join(tab_lines)


def _parse_pdf_as_table_from_text(text: str, fname: str) -> List[Dict[str, Any]]:
    """Given PDF text, try multiple parsing strategies."""
    items: List[Dict[str, Any]] = []
    if not text or not text.strip():
        return items

    # Strategy 1: Try to read as tab-separated using pandas
    if pd is not None:
        try:
            rebuilt = _reconstruct_columnar_pdf_text(text)
            df = pd.read_csv(io.StringIO(rebuilt), sep="\t", dtype=str, on_bad_lines="skip")  # type: ignore
            got = _items_from_dataframe(df, source_file_name=fname)
            if got:
                items.extend(got)
        except Exception:
            pass

    # Strategy 2: HTML tables might exist in PDF text (rare but pdfminer can produce them)
    if not items and BeautifulSoup is not None and "<table" in text.lower():
        try:
            table_items = _parse_html_tables(text)
            if table_items:
                items.extend(table_items)
        except Exception:
            pass

    # Strategy 3: line-by-line heuristic fallback (existing logic)
    if not items:
        got = _parse_text_as_table_like(text, source_file_name=fname)
        items.extend(got)

    return items


def _parse_pdf_attachment(raw: bytes, fname: str) -> List[Dict[str, Any]]:
    """Bulletproof PDF parser: pypdf first, pdfminer fallback, then table reconstruction."""
    if not raw:
        return []

    # Step 1: try pypdf
    text = _extract_pdf_text_pypdf(raw)

    # Step 2: fallback to pdfminer if pypdf gave too little
    if len((text or "").strip()) < 100 and _PDFMINER_AVAILABLE:
        pdfminer_text = _extract_pdf_text_pdfminer(raw)
        if len((pdfminer_text or "").strip()) > len((text or "").strip()):
            text = pdfminer_text
            logger.info("[PDF] using pdfminer for %s (pypdf gave < 100 chars)", fname)

    text = (text or "").strip()

    if len(text) < 40:
        logger.warning("[PDF] Very little text extracted from %s — likely scanned. OCR not enabled.", fname)
        return []

    return _parse_pdf_as_table_from_text(text, fname)


# --------------------------
# Word / DOCX parsing (bulletproof)
# --------------------------
def _word_table_to_df(table: Any, fname: str) -> List[Dict[str, Any]]:
    """
    Convert a python-docx Table object to line items.
    Handles: merged cells (dedup adjacent identical cells in a row),
              header-less tables, and all-blank rows.
    """
    if pd is None:
        return []
    try:
        rows_raw = []
        for row in table.rows:
            # Merged cells repeat the same cell.text — deduplicate by tracking unique cell ids
            seen_ids = set()
            cells_text = []
            for cell in row.cells:
                cid = id(cell._tc)  # underlying XML element id is unique per cell, shared for merges
                if cid in seen_ids:
                    continue
                seen_ids.add(cid)
                cells_text.append(cell.text.strip())
            rows_raw.append(cells_text)

        if len(rows_raw) < 2:
            return []

        # Normalize row widths
        max_cols = max(len(r) for r in rows_raw)
        rows_norm = [r + [""] * (max_cols - len(r)) for r in rows_raw]

        df = pd.DataFrame(rows_norm[1:], columns=rows_norm[0])  # type: ignore
        return _items_from_dataframe(df, source_file_name=fname)

    except Exception as e:
        logger.warning("[DOCX] table parse error in %s: %s", fname, e)
        return []


def _visit_word_tables(doc: Any, fname: str) -> List[Dict[str, Any]]:
    """Recursively visit all Word tables including nested ones."""
    items: List[Dict[str, Any]] = []

    def _recurse_table(table: Any) -> None:
        got = _word_table_to_df(table, fname)
        if got:
            items.extend(got)
        # nested tables: each cell may have its own tables
        try:
            for row in table.rows:
                for cell in row.cells:
                    for nested_tbl in cell.tables:
                        _recurse_table(nested_tbl)
        except Exception:
            pass

    try:
        for tbl in doc.tables:
            _recurse_table(tbl)
    except Exception as e:
        logger.warning("[DOCX] table iteration error in %s: %s", fname, e)

    return items


def _word_paragraph_kv_items(doc: Any, fname: str) -> List[Dict[str, Any]]:
    """
    Extract from paragraphs that contain key: value style data.
    Also handles the case where paragraphs form a readable text block
    that _parse_text_as_table_like can interpret.
    """
    text = "\n".join([p.text for p in doc.paragraphs if p.text and p.text.strip()])
    if not text.strip():
        return []
    return _parse_text_as_table_like(text, source_file_name=fname)


def _parse_word_attachment(raw: bytes, fname: str) -> List[Dict[str, Any]]:
    """Bulletproof Word parser: tables (with merged cells + nested), then paragraph fallback."""
    if not raw:
        return []
    if Document is None:
        logger.warning("[DOCX] python-docx not available, skipping %s", fname)
        return []

    try:
        doc = Document(io.BytesIO(raw))
    except Exception as e:
        logger.warning("[DOCX] Cannot open %s: %s", fname, e)
        # Try decoding as plain text (crude fallback for .doc disguised as .docx)
        try:
            text = raw.decode("utf-8", errors="ignore")
            return _parse_text_as_table_like(text, source_file_name=fname)
        except Exception:
            return []

    items: List[Dict[str, Any]] = []

    # Primary: all tables (including nested)
    table_items = _visit_word_tables(doc, fname)
    items.extend(table_items)

    # Fallback: paragraph-based extraction if no table items found
    if not items:
        para_items = _word_paragraph_kv_items(doc, fname)
        items.extend(para_items)

    logger.info("[DOCX] %s -> %d items extracted", fname, len(items))
    return items


# --------------------------
# Excel parsing (bulletproof)
# --------------------------
_PREFERRED_SHEET_KEYWORDS = {"rfq", "bom", "quote", "part", "item", "enquiry", "request", "requirement", "list"}


def _score_sheet_name(name: str) -> int:
    """Return a priority score for a sheet name. Higher = process first."""
    low = (name or "").lower().strip()
    if any(kw in low for kw in _PREFERRED_SHEET_KEYWORDS):
        return 10
    if low in ("sheet1", "sheet 1", "rfq", "bom"):
        return 8
    return 0


def _df_drop_empty_cols(df: Any) -> Any:
    """Drop columns where all values are empty/nan."""
    if pd is None or df is None:
        return df
    try:
        return df.dropna(axis=1, how="all").loc[:, ~(df == "").all()]
    except Exception:
        return df


def _try_read_excel_multirow_header(xl: Any, sheet_name: str, fname: str) -> List[Dict[str, Any]]:
    """
    Try reading with a 2-row merged header (header=[0,1]).
    Flattens MultiIndex columns into a single label.
    """
    if pd is None:
        return []
    try:
        df_mh = pd.read_excel(xl, sheet_name=sheet_name, header=[0, 1], dtype=str)  # type: ignore
        # Flatten MultiIndex columns
        flat_cols = []
        for col in df_mh.columns:
            if isinstance(col, tuple):
                parts = [str(c).strip() for c in col if str(c).strip() and str(c).strip().lower() not in {"nan", "unnamed"}]
                flat_cols.append(" ".join(parts))
            else:
                flat_cols.append(str(col).strip())
        df_mh.columns = flat_cols  # type: ignore
        df_mh = _df_drop_empty_cols(df_mh)
        got = _items_from_dataframe(df_mh, source_file_name=fname)
        return got
    except Exception:
        return []


def _parse_excel_sheet(xl: Any, sheet_name: str, fname: str) -> List[Dict[str, Any]]:
    """Parse a single Excel sheet with full bulletproofing."""
    if pd is None:
        return []

    items: List[Dict[str, Any]] = []

    # Strategy 1: normal single-row header (dtype=str)
    try:
        df = pd.read_excel(xl, sheet_name=sheet_name, dtype=str, header=0)  # type: ignore
        df = _df_drop_empty_cols(df)
        got = _items_from_dataframe(df, source_file_name=fname)
        if got:
            items.extend(got)
    except Exception as e:
        logger.warning("[XLSX] sheet '%s' normal read failed in %s: %s", sheet_name, fname, e)

    # Strategy 2: no header (let _infer_header_row find it) if strategy 1 gave nothing
    if not items:
        try:
            df_nh = pd.read_excel(xl, sheet_name=sheet_name, dtype=str, header=None)  # type: ignore
            df_nh = _df_drop_empty_cols(df_nh)
            got = _items_from_dataframe(df_nh, source_file_name=fname)
            if got:
                items.extend(got)
        except Exception as e:
            logger.warning("[XLSX] sheet '%s' no-header read failed in %s: %s", sheet_name, fname, e)

    # Strategy 3: multi-row merged header
    if not items:
        got = _try_read_excel_multirow_header(xl, sheet_name, fname)
        if got:
            items.extend(got)

    return items


def _parse_excel_attachment(raw: bytes, fname: str, ext: str) -> List[Dict[str, Any]]:
    """Bulletproof Excel parser: sheet scoring, multiple strategies, .xls engine fallback."""
    if pd is None or not raw:
        return []

    items: List[Dict[str, Any]] = []

    # ---- XLSX / XLS: use ExcelFile ----
    if ext in (".xlsx", ".xls"):
        xl = None
 
        # Try openpyxl first (works for .xlsx)
        if xl is None and ext == ".xlsx":
            try:
                xl = pd.ExcelFile(io.BytesIO(raw), engine="openpyxl")  # type: ignore
            except Exception as e:
                logger.warning("[XLSX] openpyxl failed for %s: %s", fname, e)

        # Try xlrd (works for legacy .xls)
        if xl is None:
            try:
                xl = pd.ExcelFile(io.BytesIO(raw), engine="xlrd")  # type: ignore
            except Exception as e:
                logger.warning("[XLS] xlrd failed for %s: %s", fname, e)

        # Last resort: let pandas choose engine
        if xl is None:
            try:
                xl = pd.ExcelFile(io.BytesIO(raw))  # type: ignore
            except Exception as e:
                logger.warning("[XLSX] all engines failed for %s: %s", fname, e)
                return []

        # Sort sheets: preferred keywords first
        try:
            sheet_names = sorted(xl.sheet_names, key=_score_sheet_name, reverse=True)
        except Exception:
            sheet_names = xl.sheet_names

        for sh in sheet_names:
            try:
                sh_items = _parse_excel_sheet(xl, sh, fname)
                items.extend(sh_items)
                logger.info("[XLSX] sheet '%s' in %s -> %d items", sh, fname, len(sh_items))
            except Exception as e:
                logger.warning("[XLSX] sheet '%s' failed in %s: %s", sh, fname, e)

    # ---- CSV ----
    elif ext == ".csv":
        # Try multiple encodings and separators
        for enc in ("utf-8", "utf-8-sig", "latin-1", "cp1252"):
            for sep in (",", ";", "\t", "|"):
                try:
                    df = pd.read_csv(io.BytesIO(raw), dtype=str, sep=sep, encoding=enc)  # type: ignore
                    df = _df_drop_empty_cols(df)
                    # Ensure it actually parsed columns (unless it's truly a 1-col file, but RFQs need more)
                    if len(df.columns) < 2:
                        continue
                    got = _items_from_dataframe(df, source_file_name=fname)
                    if got:
                        items.extend(got)
                        break
                except Exception:
                    continue
            if items:
                break

    logger.info("[EXCEL] %s -> %d total items extracted", fname, len(items))
    return items


def _parse_text_as_table_like(text: str, source_file_name: str = "") -> List[Dict[str, Any]]:
    """
    Fallback parser for plain-text RFQ lines.
    Handles:
      - "ABC123 AVX 1000 0.12"
      - labeled forms: "qty: 1000", "target price: 0.12"
    """
    text = _strip_signature_and_quoted(text or "")
    items: List[Dict[str, Any]] = []
    lines = [l.strip() for l in text.splitlines() if l.strip()]

    for l in lines:
        if _looks_like_address_blob(l):
            continue

        # ✅ Skip header lines like: "MPN  Make  Qty  Target"
        low = l.lower()
        if ("mpn" in low or "part" in low) and ("qty" in low or "quantity" in low) and ("make" in low or "mfr" in low):
            continue

        # Tokenize once
        tokens = [t for t in re.split(r"\s+|,|\t|\|", l) if t]

        # ---- Pick best MPN token ----
        mpn = ""
        for t in tokens:
            tt = _clean_mpn(t)
            if len(tt) >= 6 and re.search(r"[A-Za-z]", tt) and re.search(r"\d", tt) and "@" not in tt:
                if len(tt) > len(mpn):
                    mpn = tt

        # ---- Make guess (before positional block uses it) ----
        make = ""
        for t in tokens:
            if _looks_like_make_token(t):
                make = t
                break

        # ---- Labeled qty ----
        qty = ""
        mqty = re.search(
            r"(?i)\b(qty|quantity|annual\s*qty|annual\s*usage|eau)\b\s*[:\-]?\s*([0-9][0-9,.\s]*\s*[kKmM]?)",
            l,
        )
        if mqty:
            qty = mqty.group(2)

        # ---- Labeled qps ----
        qps = ""
        mqps = re.search(
            r"(?i)\b(qps|qty\s*per\s*set|quantity\s*per\s*set|per\s*set)\b\s*[:\-]?\s*([0-9][0-9,.\s]*\s*[kKmM]?)",
            l,
        )
        if mqps:
            qps = mqps.group(2)

        # ---- Labeled target price ----
        tp = ""
        mtp = re.search(
            r"(?i)\b(target\s*price|target\s*cost|tp|unit\s*price|price)\b\s*[:\-]?\s*([-+]?\d[\d,]*(?:\.\d+)?)",
            l,
        )
        if mtp:
            tp = mtp.group(2)

        # ✅ Positional fallback for: "ABC123 AVX 1000 0.12"
        if (not qty or not tp) and len(tokens) >= 3:
            num_tokens = []
            for t in tokens:
                tt = (t or "").strip().replace(",", "")
                if re.fullmatch(r"(?i)\d+(\.\d+)?\s*[kKmM]?", tt):
                    num_tokens.append(tt)

            # qty: prefer integer-like or K/M token
            if not qty:
                for nt in num_tokens:
                    nt2 = nt.strip()
                    if re.search(r"(?i)[kKmM]$", nt2) or re.fullmatch(r"\d+", nt2):
                        qty = nt2
                        break

            # target: prefer decimal token
            if not tp:
                for nt in num_tokens:
                    nt2 = nt.strip()
                    if "." in nt2:
                        tp = re.sub(r"(?i)[kKmM]$", "", nt2)
                        break

            # ✅ Guard: don't treat package sizes like 0402/0603/0805/1206/1812 as Qty
            if qty and re.fullmatch(r"(0402|0603|0805|1206|1210|1812|2010|2512)", qty.strip()):
                qty = ""

        it = _normalize_item(
            {
                "customer_part_number": "",
                "mpn": mpn,
                "customer_description": l,   # keep raw line as description
                "customer_make": make,
                "qty_required": qty,
                "qps": qps,
                "target_price": tp,
            },
            source_file_name=source_file_name,
        )

        if _item_has_any_value(it):
            items.append(it)

    return items

def _parse_attachments_from_message(message: Dict[str, Any]) -> List[Dict[str, Any]]:
    atts = message.get("attachments")
    if not isinstance(atts, list) or not atts:
        return []

    items: List[Dict[str, Any]] = []

    for att in atts:
        if not isinstance(att, dict):
            continue

        fname = _att_name(att)
        ctype = (att.get("contentType") or "").lower().strip()
        raw = _decode_attachment_bytes(att)
        if not raw:
            logger.warning("[ATTACH] No bytes for attachment: %s", fname)
            continue

        ext = _att_ext(att)

        try:
            # ------------- Excel / CSV -------------
            if (
                ext in (".xlsx", ".xls", ".csv")
                or "excel" in ctype
                or "spreadsheet" in ctype
                or "csv" in ctype
                or "openxmlformats" in ctype
            ):
                eff_ext = ext if ext in (".xlsx", ".xls", ".csv") else (".xlsx" if "excel" in ctype or "spreadsheet" in ctype or "openxmlformats" in ctype else ".csv")
                got = _parse_excel_attachment(raw, fname, eff_ext)
                items.extend(got)
                continue

            # ------------- Word / DOCX / DOC -------------
            if (
                ext in (".docx", ".doc")
                or "word" in ctype
                or "msword" in ctype
                or "officedocument.wordprocessingml" in ctype
            ):
                got = _parse_word_attachment(raw, fname)
                items.extend(got)
                continue

            # ------------- PDF -------------
            if ext == ".pdf" or "pdf" in ctype:
                got = _parse_pdf_attachment(raw, fname)
                # OCR fallback if needed
                if not got and len((raw or b"")) > 0 and ENABLE_OCR:
                    ocr_text = ocr_image_bytes_to_text(raw, filename=fname)
                    if ocr_text:
                        got = _parse_text_as_table_like(ocr_text, source_file_name=fname)
                items.extend(got)
                continue

            # ------------- Image (PNG/JPG/JPEG) -------------
            if ext in (".png", ".jpg", ".jpeg") or ctype.startswith("image/"):
                if ENABLE_OCR:
                    txt = ocr_image_bytes_to_text(raw, filename=fname)
                    if txt:
                        items.extend(_parse_text_as_table_like(txt, source_file_name=fname))
                continue

            # ------------- TXT / plain text -------------
            if ext == ".txt" or ctype.startswith("text/"):
                for enc in ("utf-8", "utf-8-sig", "latin-1"):
                    try:
                        text = raw.decode(enc, errors="strict")
                        items.extend(_parse_text_as_table_like(text, source_file_name=fname))
                        break
                    except UnicodeDecodeError:
                        continue
                continue

        except Exception as e:
            logger.warning("[ATTACH] Unhandled error parsing %s (%s): %s", fname, ext, e)
            continue

    return _deduplicate_items(items)


def _parse_html_tables(body_html: str) -> List[Dict[str, Any]]:
    if not body_html or BeautifulSoup is None or pd is None:
        return []

    try:
        soup = BeautifulSoup(body_html, "lxml")
    except Exception:
        soup = BeautifulSoup(body_html, "html.parser")

    tables = soup.find_all("table")
    all_items: List[Dict[str, Any]] = []

    for tbl in tables:
        rows = tbl.find_all("tr")
        if not rows or len(rows) < 2:
            continue

        # headers
        header_cells = rows[0].find_all(["th", "td"])
        headers = [c.get_text(" ", strip=True) for c in header_cells]
        if not headers:
            continue

        data = []
        for r in rows[1:]:
            cells = r.find_all(["td", "th"])
            vals = [c.get_text(" ", strip=True) for c in cells]
            if not any(vals):
                continue
            # pad/truncate
            if len(vals) < len(headers):
                vals += [""] * (len(headers) - len(vals))
            vals = vals[:len(headers)]
            data.append(vals)

        if not data:
            continue

        df = pd.DataFrame(data, columns=headers)
        items = _items_from_dataframe(df, source_file_name="email_body_table")
        if items:
            all_items.extend(items)

    return all_items

def _try_rebuild_table_from_cell_lines(body_text: str, source_file_name: str = "") -> List[Dict[str, Any]]:
    """
    Reconstruct tables when HTML was flattened into one-cell-per-line text.
    Detects header blocks like:
      SL No / ITEM CODE / DESCRIPTION / Grand Total / MAKE / MPN
    then chunks subsequent lines into fixed-width rows.
    """
    if pd is None:
        return []

    text = _strip_signature_and_quoted(body_text or "")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) < 12:
        return []

    # Normalize for matching
    norm = [re.sub(r"\s+", " ", ln).strip() for ln in lines]
    norm_low = [ln.lower() for ln in norm]

    # Candidate header sets (you can add more patterns later)
    header_patterns = [
        ["sl no", "item code", "description", "grand total", "make", "mpn"],
        ["sr no", "item code", "description", "qty", "make", "mpn"],
    ]

    def find_header_start() -> int:
        for i in range(0, len(norm_low) - 6):
            window = norm_low[i:i+6]
            for hp in header_patterns:
                if all(hp[j] in window[j] for j in range(6)):
                    return i
        return -1

    hs = find_header_start()
    if hs == -1:
        return []

    headers = norm[hs:hs+6]
    data_start = hs + 6

    # Stop when project details begin (prevents mixing second table)
    stop_markers = ("project details", "customer name", "application", "expected annual usage", "sop")
    rows = []
    i = data_start
    while i + 5 < len(norm):
        # stop if next cell starts project section
        if norm_low[i] in stop_markers or any(m in norm_low[i] for m in stop_markers):
            break

        row = norm[i:i+6]
        # Basic sanity: first col should be a serial number
        if not re.fullmatch(r"\d+", row[0]):
            i += 1
            continue

        rows.append(row)
        i += 6

    if not rows:
        return []

    df = pd.DataFrame(rows, columns=headers)
    return _items_from_dataframe(df, source_file_name=source_file_name)


def parse_line_items_from_body(body_text: str, source_file_name: str = "") -> List[Dict[str, Any]]:
    body_text = _strip_signature_and_quoted(body_text or "")
    if not body_text.strip():
        return []

    # ✅ NEW: try to rebuild table from flattened cell lines first
    rebuilt = _try_rebuild_table_from_cell_lines(body_text, source_file_name=source_file_name)
    if rebuilt:
        return rebuilt

    # fallback: heuristic line-by-line
    return _parse_text_as_table_like(body_text, source_file_name=source_file_name)


# --------------------------
# Main
# --------------------------
def parse_rfq(message: Dict[str, Any], attachments: Any = None) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    # 🚫 Auto-replies should not create leads
    if _is_auto_reply(message):
        return {}, []
    
    body_html = (message.get("body") or {}).get("content", "") or ""
    body_text_full = _html_to_text(body_html)

    pairs_in_chain = _extract_external_from_pairs(body_text_full)
    external_from_chain = pairs_in_chain[-1][1] if pairs_in_chain else ""

    # External enquiry email (Lead Email + Contact fields)

    # 1) strongest: deepest "From:" in chain (already computed above)
    customer_email = external_from_chain or pick_first_external_email(message)
    external_found = bool(customer_email and _is_external(customer_email))

    # 2) if still not external, try any external email present in body (not only From: headers)
    if not external_found:
        for e in reversed(_extract_emails_from_text(body_text_full)):
            e = _safe_email(e)
            if _is_external(e):
                customer_email = e
                external_found = True
                break

    # 3) final fallback to internal sender
    if not external_found:
        frm = ((message.get("from") or {}).get("emailAddress") or {}).get("address") or ""
        customer_email = _safe_email(frm)


    # Work on the SAME email block where we got customer_email from
    customer_block = _extract_customer_message_block(body_text_full, customer_email) if external_found else body_text_full


    # ✅ Bind name to the SAME email using quoted From: headers (use customer_block)
    pairs = _extract_external_from_pairs(customer_block)
    paired_name = ""
    for nm, em in reversed(pairs):
        if em == customer_email:
            paired_name = nm
            break

    # Parse signature (Name + Mobile) ONLY from the same customer block
    sig = _extract_signature_block(customer_block)

    contact_name, contact_mobile = _parse_name_and_mobile_from_signature(sig, customer_email)

    # 🔥 NEW: If mobile not found in signature, check whole customer block (label-first only)
    if not contact_mobile:
        m = _PHONE_LABELED_RE.search(customer_block)
        if m:
            contact_mobile = _clean_phone(m.group(2))

    # 1) If Graph "from" is external (rare for forward), prefer it
    sender_name = _get_external_sender_name(message, customer_email)
    if sender_name:
        contact_name = sender_name
    elif paired_name:
        contact_name = paired_name
    else:
        quoted_name = _name_from_quoted_headers(customer_block, customer_email)
        if quoted_name:
            contact_name = quoted_name
        elif customer_email:
            contact_name = _email_local_to_name(customer_email)


    # Project details
    proj = parse_project_details_from_text(body_text_full)

    # Company name logic:
    # A) Prefer Customer Name from project details
    # B) Else domain-derived company from SAME email used for contact
    company_name = (proj.get("customer_name") or "").strip()

    if not company_name and customer_email and "@" in customer_email:
        domain = customer_email.split("@", 1)[1].lower().strip()
        company_name = domain_to_company(domain)

    base_header = {
        "customer_name": company_name,
        "client_name": company_name,

        "customer_email": customer_email,
        "contact_email": customer_email,
        "contact_name": contact_name,
        "contact_mobile": contact_mobile,
        "contact_company": company_name,
    }

    incoming_header = {
        "customer_name": proj.get("customer_name"),
        "client_name": proj.get("customer_name"),
        "project_name": proj.get("project_name"),
        "application": proj.get("application"),
        "annual_quantity": proj.get("annual_quantity"),
        "sop_date": proj.get("sop_date"),
        "end_customer_name": proj.get("end_customer_name"),
        "equivalent_acceptance": proj.get("equivalent_acceptance"),
        "stage_of_project": proj.get("stage_of_project"),
        "segment": proj.get("segment"),
        "currency": proj.get("currency"), 
    }

    header = _merge_header(base_header, incoming_header)

    # ensure contact_company follows final merged customer_name
    if not _is_blank(header.get("customer_name")):
        header["contact_company"] = header.get("customer_name")

    if attachments is not None:
        message = dict(message)
        message["attachments"] = attachments

    # Attachments first (best structured signal)
    items_from_html = _items_from_email_body_html_tables(
        body_html,
        source_file_name="Email Body"
    )

    items_from_attachments = _parse_attachments_from_message(message)

    all_items = []
    all_items.extend(items_from_html or [])
    all_items.extend(items_from_attachments or [])

    if all_items:
        return header, all_items

    # ✅ If a table exists in body but we couldn't parse it, DO NOT guess.
    # This prevents wrong Make/Qty from package sizes like 1206/1812.
    if body_html and "<table" in body_html.lower():
        return header, []
    
    logger.debug("items_from_html=%d items_from_attachments=%d",
                 len(items_from_html or []), len(items_from_attachments or []))
    if items_from_html:
        logger.debug("HTML first row: %s", items_from_html[0])

    # fallback only when there is no table at all
    return header, parse_line_items_from_body(body_text_full, source_file_name="")

