# lead_lines_gate.py
from typing import Dict, Any, List, Tuple
import os
from app import db
from app.models import Quote

from app.services.graph_client import graph_get, graph_post, graph_patch
from config import RFQ_MAILBOX

GRAPH_ROOT = "https://graph.microsoft.com/v1.0"
DEDUPE_CATEGORY = "RFQ_LINES_NOTIFIED"

def _is_blank(v: Any) -> bool:
    s = str(v or "").strip().lower()
    return s in ("", "nan", "none", "null", "-", "—", "–")

def _missing_fields_for_line(line) -> List[str]:
    """
    Valid cases:
      Case 1: MPN + Make + Qty all present
      Case 2: Description + Qty present
    """
    mpn  = getattr(line, "mpn", None)
    make = getattr(line, "customer_make", None)
    desc = getattr(line, "customer_description", None)
    qty  = getattr(line, "qty_required", None)

    has_mpn  = not _is_blank(mpn)
    has_make = not _is_blank(make)
    has_desc = not _is_blank(desc)
    has_qty  = not _is_blank(qty)

    # Case 1: MPN + Make + Qty
    if has_mpn and has_make and has_qty:
        return []

    # Case 2: Description + Qty
    if has_desc and has_qty:
        return []

    # Neither case satisfied — report what is missing
    missing = []
    if not has_qty:
        missing.append("Qty Required")
    if not has_mpn and not has_make and not has_desc:
        missing.append("MPN + Make (or Description)")
    elif not has_desc and not (has_mpn and has_make):
        if not has_mpn:
            missing.append("MPN")
        if not has_make:
            missing.append("Make")
    return missing

def _collect_missing_lines(q: Quote) -> List[Tuple[int, List[str], str]]:
    """
    Returns list of (line_no, missing_fields, customer_part_number)
    """
    out = []
    for it in (q.items or []):
        miss = _missing_fields_for_line(it)
        if miss:
            out.append((getattr(it, "line_no", 0) or 0, miss, getattr(it, "customer_part_number", "") or ""))
    return out

def _get_categories(token: str, message_id: str) -> List[str]:
    url = f"{GRAPH_ROOT}/users/{RFQ_MAILBOX}/messages/{message_id}"
    data = graph_get(url, token, params={"$select": "categories"})
    return (data or {}).get("categories") or []

def _set_category(token: str, message_id: str, category: str) -> None:
    url = f"{GRAPH_ROOT}/users/{RFQ_MAILBOX}/messages/{message_id}"
    cats = _get_categories(token, message_id)
    if category not in cats:
        cats = list(cats) + [category]
        graph_patch(url, token, {"categories": cats})

def _create_reply_draft(token: str, message_id: str) -> str:
    url = f"{GRAPH_ROOT}/users/{RFQ_MAILBOX}/messages/{message_id}/createReply"
    data = graph_post(url, token, {})
    draft_id = (data or {}).get("id")
    if not draft_id:
        raise RuntimeError("createReply did not return draft id")
    return draft_id

def _update_draft_body(token: str, draft_id: str, html: str) -> None:
    url = f"{GRAPH_ROOT}/users/{RFQ_MAILBOX}/messages/{draft_id}"
    graph_patch(url, token, {"body": {"contentType": "HTML", "content": html}})

def _send_draft(token: str, draft_id: str) -> None:
    url = f"{GRAPH_ROOT}/users/{RFQ_MAILBOX}/messages/{draft_id}/send"
    graph_post(url, token, {})

def _missing_lines_html(missing_lines: List[Tuple[int, List[str], str]]) -> str:
    rows = []
    for line_no, miss, cpn in missing_lines:
        rows.append(
            f"""
            <tr>
              <td style="padding:8px 10px;border:1px solid #e5e7eb;">{line_no}</td>
              <td style="padding:8px 10px;border:1px solid #e5e7eb;">{cpn}</td>
              <td style="padding:8px 10px;border:1px solid #e5e7eb;color:#b91c1c;font-weight:600;">
                {", ".join(miss)}
              </td>
            </tr>
            """
        )

    return f"""
    <div style="font-weight:700;margin:0 0 10px 0;">Action Required: Missing Line Item Details</div>
    <p>We could not create the Salesforce Lead because some RFQ line items are missing mandatory fields.</p>

    <table role="presentation" cellpadding="0" cellspacing="0" width="100%"
           style="border-collapse:collapse;font-size:13.5px;">
      <thead>
        <tr>
          <th align="left" style="padding:8px 10px;border:1px solid #e5e7eb;background:#f3f4f6;">Line No</th>
          <th align="left" style="padding:8px 10px;border:1px solid #e5e7eb;background:#f3f4f6;">Customer Part</th>
          <th align="left" style="padding:8px 10px;border:1px solid #e5e7eb;background:#f3f4f6;">Missing</th>
        </tr>
      </thead>
      <tbody>
        {''.join(rows)}
      </tbody>
    </table>

    <p style="margin-top:12px;">
      Please reply on the same email thread with the missing details. A valid line requires either (MPN + Make + Qty) or (Description + Qty).
      and we will automatically create the Lead once complete.
    </p>

    <p>Regards,<br/>RFQ Automation Bot</p>
    """

def gate_on_mandatory_line_fields(
    *,
    quote: Quote,
    email_data: Dict[str, Any],
    access_token: str,
) -> bool:
    """
    Returns:
      True  -> OK to create SFDC Lead
      False -> Block SFDC Lead creation, notify via reply-on-thread, set status
    """
    missing_lines = _collect_missing_lines(quote)
    if not missing_lines:
        return True

    # Mark status in DB
    quote.status = "Line Details Pending"
    db.session.add(quote)
    db.session.commit()

    message_id = (email_data.get("message_id") or "").strip()
    if not message_id:
        return False

    # Dedupe: do not spam same message repeatedly
    try:
        cats = _get_categories(access_token, message_id)
        if DEDUPE_CATEGORY in cats:
            return False
    except Exception:
        pass

    # Reply in same thread
    html = _missing_lines_html(missing_lines)
    try:
        draft_id = _create_reply_draft(access_token, message_id)
        _update_draft_body(access_token, draft_id, html)
        _send_draft(access_token, draft_id)
    finally:
        # Set dedupe marker on original message (best effort)
        try:
            _set_category(access_token, message_id, DEDUPE_CATEGORY)
        except Exception:
            pass

    return False
