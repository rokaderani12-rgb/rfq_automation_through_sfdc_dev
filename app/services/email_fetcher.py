# email_fetcher.py
from typing import Dict, Any, List, Optional
import re
from app.models import Quote
import logging
import time
import traceback
from app.services.graph_client import get_graph_token, graph_get, graph_patch, graph_post


from config import (
    RFQ_MAILBOX,
    MAIL_FOLDER,
    MAIL_FETCH_TOP,
    MAIL_SUBJECT_FILTER,
    ENABLE_SFDC,
    INTERNAL_DOMAIN,
)

from app.services.rfq_parser import parse_rfq, is_auto_reply
from app.services.projects_details import gate_on_project_details
from app.services.lead_lines_gate import gate_on_mandatory_line_fields
from app.services.rfq_saver import save_rfq_to_db
from app.services.sfdc_service import upsert_lead_for_quote, get_lead_display_info
from app.services.attachment_handler import fetch_attachments
logger = logging.getLogger(__name__)

GRAPH_ROOT = "https://graph.microsoft.com/v1.0"

def _is_external_email(email: str) -> bool:
    e = (email or "").strip().lower()
    return bool(e) and ("@" in e) and (not e.endswith(f"@{INTERNAL_DOMAIN}"))

def _safe_str(v: Any) -> str:
    return "" if v is None else str(v)


def _email_local_to_name(email: str) -> str:
    """
    Fallback name from email local-part.
    ex: rani.rokade@millenniumsemi.com -> "Rani Rokade"
    """
    if not email or "@" not in email:
        return ""
    local = email.split("@", 1)[0]
    parts = [p for p in re.split(r"[._\-0-9]+", local) if p]
    return " ".join(p.capitalize() for p in parts)[:80]


def _extract_cc_emails(m: Dict[str, Any]) -> List[str]:
    cc = m.get("ccRecipients") or []
    cc_emails: List[str] = []
    if isinstance(cc, list):
        for r in cc:
            addr = (((r or {}).get("emailAddress") or {}).get("address") or "").strip().lower()
            if addr:
                cc_emails.append(addr)
    # de-dupe, keep order
    seen = set()
    out: List[str] = []
    for e in cc_emails:
        if e not in seen:
            seen.add(e)
            out.append(e)
    return out


def _is_flagged(m: Dict[str, Any]) -> bool:
    """
    Urgency checkbox mapping:
    Graph message.flag.flagStatus = "flagged" means user flagged the message.
    """
    flag_status = ((m.get("flag") or {}).get("flagStatus") or "").strip().lower()
    return flag_status == "flagged"


def _email_debug_meta(m: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": m.get("id"),
        "subject": m.get("subject"),
        "receivedDateTime": m.get("receivedDateTime"),
        "webLink": m.get("webLink"),
        "internetMessageId": m.get("internetMessageId"),
        "conversationId": m.get("conversationId"),
        "from": _safe_str((m.get("from") or {}).get("emailAddress", {}).get("address")),
        "hasAttachments": bool(m.get("hasAttachments")),
        "flagStatus": _safe_str((m.get("flag") or {}).get("flagStatus")),
        "ccCount": len(m.get("ccRecipients") or []),
    }


def _resolve_folder_id(token: str) -> str:
    """
    MAIL_FOLDER in config may be:
      - a folder id
      - a well-known folder name like 'Inbox'
      - a displayName like 'RFQ' or 'AI Drafts'

    We try the direct path first. If it fails, we list folders and match by displayName.
    """
    # Try direct first (folder id or well-known folder)
    test_url = f"{GRAPH_ROOT}/users/{RFQ_MAILBOX}/mailFolders/{MAIL_FOLDER}"
    try:
        data = graph_get(test_url, token, params={"$select": "id,displayName"})
        fid = data.get("id")
        if fid:
            return fid
    except Exception:
        pass

    # Fallback: search top-level folders by displayName
    list_url = f"{GRAPH_ROOT}/users/{RFQ_MAILBOX}/mailFolders"
    data = graph_get(list_url, token, params={"$top": 200, "$select": "id,displayName"})
    target = (MAIL_FOLDER or "").strip().lower()

    for f in (data.get("value") or []):
        if (f.get("displayName") or "").strip().lower() == target:
            return f.get("id")

    # If not found, default to Inbox as last resort (keeps pipeline running)
    return "Inbox"


def fetch_unread_messages(token: str) -> List[Dict[str, Any]]:
    """
    Fetch unread messages from configured mailbox+folder.
    Keeps filter simple to avoid InefficientFilter.
    """
    folder_id = _resolve_folder_id(token)

    url = f"{GRAPH_ROOT}/users/{RFQ_MAILBOX}/mailFolders/{folder_id}/messages"
    params = {
        "$top": MAIL_FETCH_TOP,
        "$select": ",".join(
            [
                "id",
                "subject",
                "receivedDateTime",
                "from",
                "replyTo",
                "toRecipients",
                "ccRecipients",  
                "flag", 
                "internetMessageHeaders",
                "body",
                "bodyPreview",
                "webLink",
                "internetMessageId",
                "conversationId",
                "isRead",
                "hasAttachments",
            ]
        ),
        "$filter": "isRead eq false ",
        "$orderby": "receivedDateTime desc",
    }

    data = graph_get(url, token, params=params)
    msgs = data.get("value", []) or []

    blocked = ["out of office", "automatic reply", "auto reply", "autoreply", "ooo"]

    msgs = [
        m for m in msgs
        if not any(b in (m.get("subject") or "").lower() for b in blocked)
    ]

    return msgs



def mark_as_read(token: str, message_id: str) -> None:
    """
    Mark email as read after successful processing.
    NOTE: We still mark as read even when Project Details are Pending,
    because you want the system to reply + create SFDC entry and not keep retrying.
    """
    url = f"{GRAPH_ROOT}/users/{RFQ_MAILBOX}/messages/{message_id}"
    graph_patch(url, token, {"isRead": True})


def _pick_internal_sender(m: Dict[str, Any]) -> str:
    """
    Find the internal user who sent/forwarded to rfq@ mailbox.
    Prefer:
      1) message.from if it's @millenniumsemi.com
      2) first replyTo if it's @millenniumsemi.com
      3) fallback to message.from
    """
    from_addr = (((m.get("from") or {}).get("emailAddress") or {}).get("address") or "").strip().lower()

    reply_to_list = m.get("replyTo") or []
    reply_to_first = ""
    if isinstance(reply_to_list, list) and reply_to_list:
        reply_to_first = (((reply_to_list[0] or {}).get("emailAddress") or {}).get("address") or "").strip().lower()

    if from_addr.endswith(f"@{INTERNAL_DOMAIN}"):
        return from_addr
    if reply_to_first.endswith(f"@{INTERNAL_DOMAIN}"):
        return reply_to_first
    return from_addr

def _send_lead_created_ack(
    token: str,
    message: Dict[str, Any],
    lead_id: str,
    internal_email: str,
) -> None:
    """
    Send a simple 'Lead created' acknowledgement email
    from the RFQ mailbox to the internal colleague who sent/forwarded the RFQ.
    """
    internal_email = (internal_email or "").strip().lower()
    if not internal_email:
        return
        # Only send acknowledgement to internal users
    if not internal_email.endswith(f"@{INTERNAL_DOMAIN}"):
        return

    # Friendly name for greeting – from internal email local-part
    sender_name = _email_local_to_name(internal_email) or "Team"

    info = get_lead_display_info(lead_id)
    display_ref = info.get("display_ref") or lead_id
    company = info.get("company") or ""
    lead_url = info.get("url") or ""

    subject = f"RFQ Lead Created – {display_ref}"

    company_line = f"<b>Customer:</b> {company}<br/>" if company else ""
    link_line = f'<b>Open in Salesforce:</b> <a href="{lead_url}">Click here</a><br/>' if lead_url else ""

    body_html = f"""
    <html>
    <body>
        <p>Hi {sender_name},</p>

        <p>
        Your RFQ email to <b>{RFQ_MAILBOX}</b> has been processed and
        a Salesforce Lead has been created successfully.
        </p>

        <p>
        <b>Lead Reference:</b> {display_ref}<br/>
        {company_line}
        {link_line}
        </p>

        <p>
        You can now proceed with quotation / next actions in Salesforce.
        </p>

        <p>Regards,<br/>
        RFQ Automation Bot</p>
    </body>
    </html>
    """


    mail_payload = {
        "message": {
            "subject": subject,
            "body": {
                "contentType": "HTML",
                "content": body_html,
            },
            "toRecipients": [
                {
                    "emailAddress": {
                        "address": internal_email
                    }
                }
            ],
        },
        "saveToSentItems": True,
    }

    try:
        # Uses existing Graph client helper (expects payload as 3rd positional arg)
        graph_post(
            f"{GRAPH_ROOT}/users/{RFQ_MAILBOX}/sendMail",
            token,
            mail_payload,
        )
    except Exception as e:
        # Don't break RFQ flow if mail fails – just log it
        logger.warning(
            "Failed to send lead-created acknowledgement to %s: %r",
            internal_email,
            e,
        )

def _extract_recipients_emails(m: Dict[str, Any]) -> List[str]:
    out: List[str] = []

    for r in (m.get("toRecipients") or []):
        addr = (((r or {}).get("emailAddress") or {}).get("address") or "").strip().lower()
        if addr:
            out.append(addr)

    for r in (m.get("ccRecipients") or []):
        addr = (((r or {}).get("emailAddress") or {}).get("address") or "").strip().lower()
        if addr:
            out.append(addr)

    # de-dupe keep order
    seen = set()
    uniq: List[str] = []
    for e in out:
        if e not in seen:
            seen.add(e)
            uniq.append(e)
    return uniq


def _escape_odata_string(v: str) -> str:
    """Escape single quotes in OData string literals (double them per OData spec)."""
    return (v or "").replace("'", "''")


def _find_primary_external_sender_from_conversation(token: str, conversation_id: str) -> str:
    """
    Returns the FIRST external sender email in the conversation thread (oldest-first).
    Preferred rule:
      - external sender AND (sent to internal domain OR rfq mailbox)
    Fallback:
      - oldest external sender in thread (even if recipient check fails)

    NOTE:
      We DO NOT use $orderby with conversationId filter because many tenants return:
      400 InefficientFilter. Instead, fetch and sort locally.
    """
    if not conversation_id:
        return ""

    url = f"{GRAPH_ROOT}/users/{RFQ_MAILBOX}/messages"
    params = {
        "$top": 50,
        "$select": "id,from,toRecipients,ccRecipients,receivedDateTime,conversationId",
        "$filter": f"conversationId eq '{_escape_odata_string(conversation_id)}'",
    }

    data = graph_get(url, token, params=params)
    msgs = data.get("value") or []

    # ✅ Sort locally oldest-first (ascending)
    msgs.sort(key=lambda x: (x.get("receivedDateTime") or ""))

    # 1) Preferred match
    for msg in msgs:
        from_email = (((msg.get("from") or {}).get("emailAddress") or {}).get("address") or "").strip().lower()
        if not from_email:
            continue

        # must be external sender
        if from_email.endswith(f"@{INTERNAL_DOMAIN}"):
            continue

        recipients = _extract_recipients_emails(msg)
        sent_to_internal = any(r.endswith(f"@{INTERNAL_DOMAIN}") for r in recipients)
        sent_to_rfq = any((RFQ_MAILBOX or "").strip().lower() == r for r in recipients)

        if sent_to_internal or sent_to_rfq:
            return from_email

    # 2) Fallback: oldest external sender in conversation
    for msg in msgs:
        from_email = (((msg.get("from") or {}).get("emailAddress") or {}).get("address") or "").strip().lower()
        if from_email and not from_email.endswith(f"@{INTERNAL_DOMAIN}"):
            return from_email

    return ""

def fetch_and_process_rfq_emails() -> Dict[str, Any]:
    """
    End-to-end:
      - get token
      - fetch unread messages
      - fetch attachments (Graph)
      - parse RFQ (body + attachments)
      - apply Fields Logic (Project Details gate)
      - save to DB (conversation-aware upsert via rfq_saver.py)
      - upsert SFDC Lead ONLY when Project Details are complete (status != "Project Details Pending")
      - mark email as read only on success

    Two-phase lifecycle:
      1) Missing details -> status "Project Details Pending" + reply on same thread (NO SFDC Lead created)
      2) Later reply in same email chain -> same Quote updated (conversationId), status moves forward, SFDC fields updated
    """
    token = get_graph_token()
    msgs = fetch_unread_messages(token)

    processed = 0
    leads_upserted = 0
    errors: List[Dict[str, Any]] = []

    for m in msgs:
        mid = m.get("id")
        if not mid:
            errors.append({"message_id": None, "error": "Missing message id", "meta": _email_debug_meta(m)})
            continue

        # ✅ 0) Skip auto-replies (do nothing => stays unread)
        if is_auto_reply(m):
            logger.info("Skipping auto-reply (marking read): %s", m.get("subject", ""))
            mark_as_read(token, mid)
            continue

        try:
            # 1) Attachments
            attachments = fetch_attachments(token, mid)
            att_names = [a.get("name") for a in attachments if a.get("name")]

            # 2) Parse (header + items)
            header, items = parse_rfq(m, attachments)

            # 2.5) Internal sender (Lead Owner + RFQ Internal Owner)
            internal_sender = _pick_internal_sender(m)

            # ✅ populate header meta used later by DB + SFDC mapping
            # Lead Owner must be internal sender (SFDC OwnerId is resolved in sfdc_service.py)
            header["lead_owner_email"] = internal_sender

            # RFQ internal owner
            header["rfq_internal_owner_email"] = internal_sender
            header["rfq_internal_owner_name"] = _email_local_to_name(internal_sender)

            # Urgency checkbox (email flagged)
            header["is_urgent"] = _is_flagged(m)

            # Store CC list (even if you skip mapping now, this is useful later)
            header["cc_emails"] = _extract_cc_emails(m)

            # -------------------------------------------------------
            # ✅ Lock Lead identity fields to ONE person per thread
            # Priority:
            # 1) If DB already has external contact_email -> keep it (hard lock)
            # 2) Else if conversation has external sender -> pick first external (oldest-first)
            # 3) Else fallback to internal sender
            # -------------------------------------------------------
            conv_id = (m.get("conversationId") or "").strip()

            existing_quote = Quote.query.filter_by(conversation_id=conv_id).first() if conv_id else None
            existing_contact_email = (getattr(existing_quote, "contact_email", None) or "").strip().lower()

            # ✅ NEW: external email from parser (signature/body)
            parsed_customer_email = (header.get("customer_email") or "").strip().lower()

            # 1) If DB already has external contact_email -> keep it (hard lock)
            if _is_external_email(existing_contact_email):
                header["contact_email"] = existing_contact_email
                header["contact_name"] = (
                    (getattr(existing_quote, "contact_name", None) or "").strip()
                    or header.get("contact_name")
                    or _email_local_to_name(existing_contact_email)
                )
                header["contact_company"] = (
                    (getattr(existing_quote, "contact_company", None) or "").strip()
                    or header.get("contact_company")
                    or header.get("customer_name")
                    or header.get("client_name")
                    or ""
                )

            else:
                # ✅ 1.5) If parser found external customer_email -> USE IT (this fixes your case)
                if _is_external_email(parsed_customer_email):
                    header["contact_email"] = parsed_customer_email
                    header["contact_name"] = header.get("contact_name") or _email_local_to_name(parsed_customer_email)
                    header["contact_company"] = (
                        header.get("contact_company")
                        or header.get("customer_name")
                        or header.get("client_name")
                        or ""
                    )

                else:
                    # 2) Else if conversation has external sender -> pick first external (oldest-first)
                    primary_external = _find_primary_external_sender_from_conversation(token, conv_id)

                    if _is_external_email(primary_external):
                        header["contact_email"] = primary_external
                        header["contact_name"] = header.get("contact_name") or _email_local_to_name(primary_external)
                        header["contact_company"] = (
                            header.get("contact_company")
                            or header.get("customer_name")
                            or header.get("client_name")
                            or ""
                        )

                    else:
                        # 3) Else fallback to internal sender
                        header["contact_email"] = internal_sender
                        header["contact_name"] = _email_local_to_name(internal_sender)
                        header["contact_company"] = header.get("contact_company") or "Millenniumsemi"


            # 2.6) Apply Fields Logic / Project Details gate
            header, items = gate_on_project_details(
                email_data={
                    "sender_email": internal_sender,     # INTERNAL user
                    "subject": m.get("subject"),
                    "message_id": mid,                  # REQUIRED for Graph reply-on-thread
                    "conversation_id": m.get("conversationId"),
                    "customer_email": header.get("customer_email"),
                    "customer_name": header.get("customer_name") or header.get("client_name"),
                },
                quote=header,
                items=items,
                access_token=token,
            )

            logger.debug("currency after gate: %s", header.get("currency"))

            # 3) Save to DB (conversation-aware upsert in rfq_saver.py)
            quote = save_rfq_to_db(m, header, items)
            processed += 1
            lead_id = None

            # 4) Upsert SFDC (ONLY if Project Details complete + Line mandatory fields complete)
            if ENABLE_SFDC:
                st = (quote.status or "").strip().lower()

                if st != "project details pending":
                    # ✅ NEW: block SFDC if any line missing MPN/Make/Qty
                    ok_lines = gate_on_mandatory_line_fields(
                        quote=quote,
                        email_data={
                            "message_id": mid,
                            "conversation_id": m.get("conversationId"),
                            "subject": m.get("subject"),
                        },
                        access_token=token,
                    )

                    if ok_lines:
                        lead_id = upsert_lead_for_quote(quote)
                        if lead_id:
                            leads_upserted += 1
                            try:
                                _send_lead_created_ack(
                                    token=token,
                                    message=m,
                                    lead_id=lead_id,
                                    internal_email=internal_sender,
                                )
                            except Exception as ack_err:
                                logger.warning("Lead created but failed to send acknowledgement: %r", ack_err)

            # 5) Mark read after success
            mark_as_read(token, mid)

        except Exception as e:
            errors.append(
                {
                    "message_id": mid,
                    "error": str(e),
                    "traceback": traceback.format_exc(),
                    "meta": _email_debug_meta(m),
                    "debug": {
                        "attachments_count": len(locals().get("attachments", []) or []),
                        "attachments_names": locals().get("att_names", []),
                        "items_count": len(locals().get("items", []) or []),
                    },
                }
            )

    return {"processed": processed, "leads_upserted": leads_upserted, "errors": errors}
