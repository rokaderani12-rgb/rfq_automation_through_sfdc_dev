# projects_details.py
# Reply stays on SAME email chain (createReply)
# DO NOT change subject (we do NOT patch subject)
# Generated reply appears ABOVE the ORIGINAL quoted email (keeps original chain format)
# If some fields received, it replies with ONLY remaining missing fields + shows received fields
# Adds in-body “message name/title”: Action Required: Remaining Project Details Needed
# Dedupe guard via Categories (RFQ_PD_NOTIFIED) on original message + draft
# Optional conversation-level dedupe (if you pass conversation_id in email_data)
# If missing fields exist, scan the SAME conversation thread via Graph (conversationId)
# and merge already-provided project details from earlier replies, then re-check missing.
# robust HTML-table parsing to reliably fetch Annual Usage (EAU) and other fields
# from Outlook table replies (instead of relying only on flattened text).

import os
import re
import requests
from typing import Dict, Any, List, Tuple, Optional

GRAPH_API_URL = "https://graph.microsoft.com/v1.0"

REQUIRED_FIELDS = [
    "customer_name",
    "project_name",
    "application",
    "currency",   
    "annual_quantity",        # EAU
    "sop_date",               # SOP
    "end_customer_name",      # End Customer
    "equivalent_acceptance",  # Alternate acceptable
    "stage_of_project",       # RFQ Stage
    "segment",                # Segment
]

DEDUPE_CATEGORY = "RFQ_PD_NOTIFIED"


def _headers(token: str):
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

def _expand_km_to_number(s: str) -> str:
    """
    '10K' -> '10000', '2.5K' -> '2500', '1M' -> '1000000'
    Returns original string if it doesn't match.
    """
    s = (s or "").strip()
    m = re.search(r"(?i)^\s*([-+]?\d[\d,]*(?:\.\d+)?)\s*([kKmM])\s*$", s)
    if not m:
        return s
    num = float(m.group(1).replace(",", ""))
    mult = 1000 if m.group(2).lower() == "k" else 1_000_000
    val = num * mult
    return str(int(val)) if val.is_integer() else str(val)

_ALLOWED_CURRENCY = {"AUD","GBP","CNY","EUR","INR","JPY","KRW","RUB","SGD","TWD","USD","VND"}

def _normalize_currency(v: str) -> str:
    s = (v or "").strip().upper()
    # allow some common user inputs
    mapping = {
        "RUPEE": "INR", "RUPEES": "INR", "RS": "INR",
        "DOLLAR": "USD", "DOLLARS": "USD", "US DOLLAR": "USD",
    }
    s = mapping.get(s, s)
    # ✅ NEW: handle "INR / USD"
    if "/" in s:
        s = s.split("/", 1)[0].strip()

    return s if s in _ALLOWED_CURRENCY else ""


def _mbx_prefix() -> str:
    rfq_mbx = (os.getenv("RFQ_MAILBOX", "") or "").strip()
    if not rfq_mbx:
        raise ValueError("RFQ_MAILBOX env var not set")
    return f"/users/{rfq_mbx}"


def _is_blank(v: Any) -> bool:
    s = str(v or "").strip().lower()
    return s in ("", "nan", "none", "null", "-", "—", "–")


def missing_required_fields(quote: Dict[str, Any]) -> List[str]:
    return [k for k in REQUIRED_FIELDS if _is_blank(quote.get(k))]


def present_required_fields(quote: Dict[str, Any]) -> List[str]:
    return [k for k in REQUIRED_FIELDS if not _is_blank(quote.get(k))]


def _label_map() -> Dict[str, str]:
    return {
        "customer_name": "Customer Name",
        "project_name": "Project Name",
        "application": "Application",
        "annual_quantity": "Expected annual Usage (EAU)",
        "sop_date": "SOP (MM/YYYY)",
        "end_customer_name": "End Customer",
        "equivalent_acceptance": "Is alternate acceptable (YES/NO)",
        "stage_of_project": "RFQ Stage (Proto / Bidding / Buying)",
        "segment": "Segment (Auto / Industrial / Consumer / etc.)",
        "currency": "Currency (INR /USD / EUR / etc.)",
    }


def _escape_html(s: str) -> str:
    s = s or ""
    return (
        s.replace("&", "&amp;")
         .replace("<", "&lt;")
         .replace(">", "&gt;")
         .replace('"', "&quot;")
         .replace("'", "&#39;")
    )


def _missing_table_html(missing: List[str]) -> str:
    lm = _label_map()
    rows = []
    for m in missing:
        rows.append(
            f"""
            <tr>
              <td style="padding:10px 12px;border:1px solid #e5e7eb;background:#ffffff;">
                {_escape_html(lm.get(m, m))}
              </td>
              <td style="padding:10px 12px;border:1px solid #e5e7eb;background:#ffffff;color:#6b7280;">
                —
              </td>
            </tr>
            """
        )
    return f"""
      <table role="presentation" cellpadding="0" cellspacing="0" width="100%"
             style="border-collapse:collapse;font-size:13.5px;">
        <thead>
          <tr>
            <th align="left" style="padding:10px 12px;border:1px solid #e5e7eb;background:#f3f4f6;font-weight:600;">
              Field
            </th>
            <th align="left" style="padding:10px 12px;border:1px solid #e5e7eb;background:#f3f4f6;font-weight:600;">
              Value required
            </th>
          </tr>
        </thead>
        <tbody>
          {''.join(rows)}
        </tbody>
      </table>
    """


def _received_table_html(quote: Dict[str, Any]) -> str:
    lm = _label_map()
    present = present_required_fields(quote)
    if not present:
        return ""

    rows = []
    for k in present:
        val = str(quote.get(k) or "").strip()
        rows.append(
            f"""
            <tr>
              <td style="padding:10px 12px;border:1px solid #e5e7eb;background:#ffffff;">
                {_escape_html(lm.get(k, k))}
              </td>
              <td style="padding:10px 12px;border:1px solid #e5e7eb;background:#ffffff;color:#111827;">
                {_escape_html(val) if val else "—"}
              </td>
            </tr>
            """
        )

    return f"""
      <div style="font-weight:600;margin:0 0 8px 0;">Project details received (so far)</div>
      <table role="presentation" cellpadding="0" cellspacing="0" width="100%"
             style="border-collapse:collapse;font-size:13.5px;margin-bottom:14px;">
        <thead>
          <tr>
            <th align="left" style="padding:10px 12px;border:1px solid #e5e7eb;background:#f3f4f6;font-weight:600;">
              Field
            </th>
            <th align="left" style="padding:10px 12px;border:1px solid #e5e7eb;background:#f3f4f6;font-weight:600;">
              Value received
            </th>
          </tr>
        </thead>
        <tbody>
          {''.join(rows)}
        </tbody>
      </table>
    """


def _safe_get(url: str, token: str, params: Dict[str, Any] = None, timeout: int = 60) -> requests.Response:
    return requests.get(url, headers=_headers(token), params=params or {}, timeout=timeout)


def _safe_post(url: str, token: str, payload: Dict[str, Any], timeout: int = 60) -> requests.Response:
    return requests.post(url, headers=_headers(token), json=payload, timeout=timeout)


def _safe_patch(url: str, token: str, payload: Dict[str, Any], timeout: int = 60) -> requests.Response:
    return requests.patch(url, headers=_headers(token), json=payload, timeout=timeout)


def _create_reply_draft(base: str, message_id: str, access_token: str) -> str:
    url = f"{GRAPH_API_URL}{base}/messages/{message_id}/createReply"
    r = _safe_post(url, access_token, payload={}, timeout=60)
    if not r.ok:
        raise RuntimeError(f"createReply failed {r.status_code}: {r.text[:400]}")
    draft_id = (r.json() or {}).get("id")
    if not draft_id:
        raise RuntimeError("createReply did not return draft id")
    return draft_id


def _send_draft(base: str, draft_id: str, access_token: str) -> None:
    url = f"{GRAPH_API_URL}{base}/messages/{draft_id}/send"
    r = _safe_post(url, access_token, payload={}, timeout=60)
    if not r.ok:
        raise RuntimeError(f"send draft failed {r.status_code}: {r.text[:400]}")


def _get_message_categories(base: str, message_id: str, access_token: str) -> List[str]:
    url = f"{GRAPH_API_URL}{base}/messages/{message_id}"
    r = _safe_get(url, access_token, params={"$select": "categories"}, timeout=60)
    if not r.ok:
        return []
    return (r.json() or {}).get("categories") or []


def _has_dedupe_marker(base: str, message_id: str, access_token: str) -> bool:
    try:
        cats = _get_message_categories(base, message_id, access_token)
        return DEDUPE_CATEGORY in cats
    except Exception:
        return False


def _set_dedupe_marker(base: str, message_id: str, access_token: str) -> None:
    url = f"{GRAPH_API_URL}{base}/messages/{message_id}"
    try:
        cats = _get_message_categories(base, message_id, access_token)
        if DEDUPE_CATEGORY not in cats:
            cats = list(cats) + [DEDUPE_CATEGORY]
        _safe_patch(url, access_token, {"categories": cats}, timeout=60)
    except Exception:
        pass


def _has_conversation_dedupe(base: str, conversation_id: str, access_token: str) -> bool:
    """
    Optional: prevents spamming on each message in same thread.
    Only used if you pass conversation_id in email_data.
    """
    if not conversation_id:
        return False
    url = f"{GRAPH_API_URL}{base}/messages"
    params = {
        "$top": 25,
        "$select": "id,categories,conversationId",
        "$filter": f"conversationId eq '{conversation_id}'",
    }
    r = _safe_get(url, access_token, params=params, timeout=60)
    if not r.ok:
        return False
    for m in (r.json() or {}).get("value") or []:
        cats = (m or {}).get("categories") or []
        if DEDUPE_CATEGORY in cats:
            return True
    return False


def _get_draft_body_html(base: str, draft_id: str, access_token: str) -> str:
    """
    ✅ createReply draft already contains quoted original email.
    We fetch draft body and PREPEND our generated HTML above it.
    """
    url = f"{GRAPH_API_URL}{base}/messages/{draft_id}"
    r = _safe_get(url, access_token, params={"$select": "body"}, timeout=60)
    if not r.ok:
        return ""
    body = (r.json() or {}).get("body") or {}
    if isinstance(body, dict):
        return body.get("content") or ""
    return ""


def _patch_draft_html(base: str, draft_id: str, access_token: str, to_email: str, html_top: str) -> None:
    """
    ✅ IMPORTANT:
    - Do NOT set subject (keeps subject/thread)
    - Prepend our message above quoted original
    """
    existing_html = _get_draft_body_html(base, draft_id, access_token)

    combined = f"""
    <div>{html_top}</div>
    <div style="margin-top:12px;border-top:1px solid #e5e7eb;padding-top:12px;"></div>
    {existing_html}
    """

    url = f"{GRAPH_API_URL}{base}/messages/{draft_id}"
    payload = {
        "toRecipients": [{"emailAddress": {"address": to_email}}],
        "body": {"contentType": "HTML", "content": combined},
        "categories": [DEDUPE_CATEGORY],
    }
    r = _safe_patch(url, access_token, payload=payload, timeout=60)
    if r.status_code not in (200, 204):
        raise RuntimeError(f"patch draft failed {r.status_code}: {r.text[:400]}")


# =========================
# ✅ NEW: conversation-thread enrichment (ONLY added logic)
# =========================
def _strip_html_to_text(s: str) -> str:
    s = s or ""
    s = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", s)
    s = re.sub(r"(?is)<br\s*/?>", "\n", s)
    s = re.sub(r"(?is)</p\s*>", "\n", s)
    s = re.sub(r"(?is)</tr\s*>", "\n", s)
    s = re.sub(r"(?is)</td\s*>", "  ", s)
    s = re.sub(r"(?is)<[^>]+>", " ", s)
    s = s.replace("&nbsp;", " ").replace("&amp;", "&")
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


# ✅ NEW: Robust HTML table extraction (no external libs)
def _extract_from_html_table(blob: str) -> Dict[str, str]:
    """
    Extract label/value from Outlook HTML tables reliably.
    Works even when text flattening fails (common for EAU/Annual Usage).
    """
    if not blob:
        return {}

    low = blob.lower()
    if "<table" not in low or "<tr" not in low or "<td" not in low:
        return {}

    def _html_unescape(x: str) -> str:
        x = x or ""
        x = x.replace("&nbsp;", " ")
        x = x.replace("&amp;", "&")
        x = x.replace("&lt;", "<").replace("&gt;", ">")
        x = x.replace("&quot;", '"').replace("&#39;", "'")
        x = re.sub(r"\s+", " ", x).strip()
        return x

    def _td_text(td_html: str) -> str:
        # remove nested tags, keep text
        x = re.sub(r"(?is)<br\s*/?>", " ", td_html)
        x = re.sub(r"(?is)</p\s*>", " ", x)
        x = re.sub(r"(?is)<[^>]+>", " ", x)
        return _html_unescape(x)

    def _norm(x: str) -> str:
        return re.sub(r"\s+", " ", (x or "").strip().lower())

    out: Dict[str, str] = {}

    # iterate rows
    for tr in re.findall(r"(?is)<tr\b[^>]*>(.*?)</tr>", blob):
        tds = re.findall(r"(?is)<td\b[^>]*>(.*?)</td>", tr)
        if len(tds) < 2:
            continue

        label = _td_text(tds[0])
        value = _td_text(tds[1])

        if not label or not value:
            continue
        if value.strip() in ("—", "-", "–"):
            continue

        lab = _norm(label)
        val = value.strip()

        # map label variants -> your quote keys
        if "customer name" in lab:
            out["customer_name"] = val
        elif "project name" in lab:
            out["project_name"] = val
        elif "application" in lab:
            out["application"] = val
        elif "currency" in lab or "currency iso" in lab:
            out["currency"] = _normalize_currency(val)
        elif "expected annual usage" in lab or "annual usage" in lab or lab == "eau" or " (eau" in lab:
            # keep digits only (EAU often numeric)
            out["annual_quantity"] = _expand_km_to_number(val)
        elif lab.startswith("sop"):
            out["sop_date"] = val
        elif "end customer" in lab:
            out["end_customer_name"] = val
        elif "alternate acceptable" in lab or "equivalent acceptable" in lab or "is alternate acceptable" in lab:
            out["equivalent_acceptance"] = val
        elif "rfq stage" in lab or "stage of project" in lab:
            out["stage_of_project"] = val
        elif "segment" in lab:
            out["segment"] = val

    return out


def _inject_kv_from_adjacent_lines(text: str) -> str:
    """
    Handles HTML-table-like replies, including:
      SOP (MM/YYYY)
      03/2028
    and flattened lines:
      SOP (MM/YYYY) 03/2028
    into:
      SOP (MM/YYYY): 03/2028
    """
    if not text:
        return text

    lines = [ln.strip() for ln in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    out: List[str] = []
    i = 0

    label_re = re.compile(
        r"(?i)^(customer\s*name\b|project\s*name\b|application\b|currency\b|expected\s*annual\s*usage\b|annual\s*usage\b|eau\b|"
        r"sop\b|sop\s*\(|end\s*customer\b|is\s*alternate\s*acceptable\b|alternate\s*acceptable\b|"
        r"rfq\s*stage\b|stage\s*of\s*project\b|segment\b)"
    )
    ignore_re = re.compile(r"(?i)^(field|value\s*required)$")

    while i < len(lines):
        cur = (lines[i] or "").strip()
        if not cur:
            i += 1
            continue

        # flattened same-line "label value"
        if label_re.search(cur) and ":" not in cur:
            m_same = re.match(
                r"(?i)^("
                r"customer\s*name|project\s*name|application|currency|expected\s*annual\s*usage(?:\s*\([^)]*\))?|annual\s*usage(?:\s*\([^)]*\))?|eau"
                r"|sop(?:\s*\([^)]*\))?|end\s*customer|is\s*alternate\s*acceptable(?:\s*\([^)]*\))?|alternate\s*acceptable(?:\s*\([^)]*\))?"
                r"|rfq\s*stage(?:\s*\([^)]*\))?|stage\s*of\s*project(?:\s*\([^)]*\))?|segment(?:\s*\([^)]*\))?"
                r")\s+(.+?)\s*$",
                cur,
            )
            if m_same:
                lab = (m_same.group(1) or "").strip()
                val = (m_same.group(2) or "").strip()
                if lab and val and not ignore_re.match(val):
                    out.append(f"{lab}: {val}")
                    i += 1
                    continue

        # adjacent next-line value
        if label_re.search(cur) and not ignore_re.match(cur):
            j = i + 1
            while j < len(lines) and not (lines[j] or "").strip():
                j += 1
            if j < len(lines):
                nxt = (lines[j] or "").strip()
                if nxt and not ignore_re.match(nxt):
                    out.append(f"{cur}: {nxt}")
                    i = j + 1
                    continue

        out.append(cur)
        i += 1

    return "\n".join(out)


def _extract_project_fields_from_text(text: str) -> Dict[str, str]:
    """
    Extract required fields from a text block (best-effort).
    Does NOT change your rfq_parser; only helps gate logic avoid re-notifying.
    """
    if not text:
        return {}

    # ✅ FIRST: try robust HTML-table extraction (fixes EAU/Annual Usage reliably)
    table_found = _extract_from_html_table(text)
    if table_found:
        return table_found

    t = _inject_kv_from_adjacent_lines(_strip_html_to_text(text))
    out: Dict[str, str] = {}

    def grab(pat: str) -> str:
        m = re.search(pat, t)
        return (m.group(1) or "").strip() if m else ""

    # Customer Name
    v = grab(r"(?im)^\s*(?:customer\s*name)\s*:\s*(.+?)\s*$")
    if v:
        out["customer_name"] = v

    # Project Name
    v = grab(r"(?im)^\s*(?:project\s*name)\s*:\s*(.+?)\s*$")
    if v:
        out["project_name"] = v

    # Application
    v = grab(r"(?im)^\s*(?:application)\s*:\s*(.+?)\s*$")
    if v:
        out["application"] = v

    # Currency
    v = grab(r"(?im)^\s*(?:currency|currency\s*iso\s*code|currencyiso)\s*:\s*(.+?)\s*$")
    if v:
        out["currency"] = _normalize_currency(v)

    # Annual Quantity (EAU)
    v = grab(r"(?im)^\s*(?:expected\s*annual\s*usage|annual\s*usage|eau)\s*(?:\([^)]*\))?\s*:\s*(.+?)\s*$")
    if v:
        out["annual_quantity"] = _expand_km_to_number(v)

    # SOP Date
    v = grab(r"(?im)^\s*(?:sop)\s*(?:\([^)]*\))?\s*:\s*(.+?)\s*$")
    if v:
        out["sop_date"] = v

    # End Customer
    v = grab(r"(?im)^\s*(?:end\s*customer)\s*:\s*(.+?)\s*$")
    if v:
        out["end_customer_name"] = v

    # Equivalent Acceptance
    v = grab(r"(?im)^\s*(?:is\s*)?(?:alternate|equivalent)\s*(?:acceptable)?\s*(?:\([^)]*\))?\s*:\s*(yes|no|y|n)\s*$")
    if v:
        out["equivalent_acceptance"] = v

    # Stage of Project
    v = grab(r"(?im)^\s*(?:rfq\s*stage|stage\s*of\s*project)\s*(?:\([^)]*\))?\s*:\s*(.+?)\s*$")
    if v:
        out["stage_of_project"] = v

    # Segment
    v = grab(r"(?im)^\s*(?:segment)\s*(?:\([^)]*\))?\s*:\s*(.+?)\s*$")
    if v:
        out["segment"] = v

    return out


def _merge_if_blank(dst: Dict[str, Any], src: Dict[str, Any]) -> Dict[str, Any]:
    merged = dict(dst or {})
    for k, v in (src or {}).items():
        if _is_blank(merged.get(k)) and not _is_blank(v):
            merged[k] = v
    return merged


def _enrich_quote_from_conversation(
    base: str,
    conversation_id: str,
    access_token: str,
    quote: Dict[str, Any],
    scan_top: int = 25,
) -> Dict[str, Any]:
    if not conversation_id:
        return quote

    url = f"{GRAPH_API_URL}{base}/messages"
    params = {
        "$top": scan_top,
        "$select": "body,bodyPreview,receivedDateTime,conversationId",
        # ✅ REMOVED: "$orderby": "receivedDateTime desc",  (causes InefficientFilter in many tenants)
        "$filter": f"conversationId eq '{conversation_id}'",
    }

    r = _safe_get(url, access_token, params=params, timeout=60)
    if not r.ok:
        return quote

    # ✅ NEW: sort locally (newest-first), preserves your original intent
    msgs = (r.json() or {}).get("value") or []
    msgs.sort(key=lambda x: (x.get("receivedDateTime") or ""), reverse=True)

    merged = dict(quote or {})
    for m in msgs:
        body = ((m or {}).get("body") or {}).get("content") or ""
        preview = (m or {}).get("bodyPreview") or ""
        blob = f"{body}\n{preview}".strip()
        found = _extract_project_fields_from_text(blob)
        if found:
            merged = _merge_if_blank(merged, found)

        if not missing_required_fields(merged):
            break

    return merged


def _notify_internal_missing_project_details(
    email_data: Dict[str, Any],
    quote: Dict[str, Any],
    missing: List[str],
    access_token: str
) -> None:
    base = _mbx_prefix()

    message_id = (email_data.get("message_id") or "").strip()
    to_email = (email_data.get("sender_email") or "").strip()
    orig_subject = (email_data.get("subject") or "RFQ")[:200]
    conversation_id = (email_data.get("conversation_id") or "").strip()
    # ✅ DEBUG LOGS (TEMP)
    print("PD_NOTIFY: message_id =", message_id)
    print("PD_NOTIFY: to_email    =", to_email)
    print("PD_NOTIFY: conv_id     =", conversation_id)
    print("PD_NOTIFY: missing     =", missing)

    cust_email = (email_data.get("customer_email") or "").strip()
    cust_name = (email_data.get("customer_name") or "").strip()

    if not message_id or not to_email:
        return

    # ✅ dedupe: conversation-level (if provided) else message-level
    #if conversation_id and _has_conversation_dedupe(base, conversation_id, access_token):
        #return
    #if _has_dedupe_marker(base, message_id, access_token):
        #return
        # ✅ dedupe: conversation-level (if provided) else message-level
    conv_dedupe = _has_conversation_dedupe(base, conversation_id, access_token) if conversation_id else False
    msg_dedupe = _has_dedupe_marker(base, message_id, access_token)
    print("PD_NOTIFY: conv_dedupe =", conv_dedupe, "msg_dedupe =", msg_dedupe)

    # ✅ TEMP: disable conversation dedupe (most common reason email doesn't go)
    # if conversation_id and conv_dedupe:
    #     print("PD_NOTIFY: SKIP because conversation dedupe is True")
    #     return

    if msg_dedupe:
        print("PD_NOTIFY: SKIP because message dedupe is True")
        return

    received_tbl = _received_table_html(quote)
    missing_tbl = _missing_table_html(missing)

    # ✅ In-body “message name/title” + only remaining fields
    html_top = f"""
    <div style="font-family:Segoe UI, Arial, sans-serif;font-size:13.5px;color:#111827;line-height:1.45;">

      <div style="font-size:15px;font-weight:700;margin:0 0 10px 0;">
        Action Required: Remaining Project Details Needed
      </div>

      <p style="margin:0 0 12px 0;">Hi,</p>

      <p style="margin:0 0 12px 0;">
        An RFQ was received on <b>rfq@millenniumsemi.com</b>. Some project details are still missing.
        Please reply on the same thread with the <b>remaining</b> fields below.
      </p>

      <div style="border:1px solid #e5e7eb;border-radius:10px;padding:12px 14px;background:#fafafa;margin:0 0 14px 0;">
        <div style="font-weight:600;margin:0 0 6px 0;">RFQ Context</div>
        <div>Customer: <b>{_escape_html(cust_name or "Unknown")}</b></div>
        <div>Customer Email: <b>{_escape_html(cust_email or "Unknown")}</b></div>
        <div>Subject: <b>{_escape_html(orig_subject)}</b></div>
      </div>

      {received_tbl}

      <div style="font-weight:600;margin:0 0 8px 0;">Remaining missing project details</div>
      {missing_tbl}

      <p style="margin:14px 0 0 0;">
        Status set to: <b>Project Details Pending</b>
      </p>

      <p style="margin:16px 0 0 0;">
        Regards,<br/>
        <b>Millennium Semi RFQ Automation</b>
      </p>
    </div>
    """

    # create reply draft, patch, send (✅ no subject change)
    print("PD_NOTIFY: creating reply draft...")
    draft_id = _create_reply_draft(base, message_id, access_token)
    print("PD_NOTIFY: patching draft html...")
    _patch_draft_html(base, draft_id, access_token, to_email=to_email, html_top=html_top)
    print("PD_NOTIFY: sending draft...")
    _send_draft(base, draft_id, access_token)
    print("PD_NOTIFY: sent successfully. marking dedupe category...")

    # mark original with category (dedupe)
    _set_dedupe_marker(base, message_id, access_token)


def gate_on_project_details(
    email_data: Dict[str, Any],
    quote: Dict[str, Any],
    items: List[Dict[str, Any]],
    access_token: str,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:

    cust_email = (email_data.get("customer_email") or "").strip()
    if cust_email:
        quote["customer_email"] = cust_email

    # ✅ NEW: If missing, enrich from conversation thread (if conversation_id provided)
    conversation_id = (email_data.get("conversation_id") or "").strip()
    if conversation_id:
        base = _mbx_prefix()
        quote = _enrich_quote_from_conversation(base, conversation_id, access_token, quote)

    missing = missing_required_fields(quote)

    if missing:
        quote["status"] = "Project Details Pending"
        _notify_internal_missing_project_details(email_data, quote, missing, access_token)
    else:
        # ✅ when all required fields are present, status moves forward
        quote["status"] = "Pending"  # quote["status"] = quote.get("status") or "Pending"

    return quote, items
