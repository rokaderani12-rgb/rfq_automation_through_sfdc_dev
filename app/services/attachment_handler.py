# NOTE: We are NOT doing OCR here (better inside rfq_parser so it can decide scanned-vs-text).
# This file just ensures all required attachment info is always present.

import base64
import os
from typing import List, Dict, Any, Optional

from config import RFQ_MAILBOX
from app.services.graph_client import graph_get, graph_get_bytes

GRAPH_ROOT = "https://graph.microsoft.com/v1.0"


def _file_ext(name: str) -> str:
    n = (name or "").strip().lower()
    _, ext = os.path.splitext(n)
    return ext or ""


def _b64encode_bytes(b: bytes) -> str:
    try:
        return base64.b64encode(b).decode("ascii")
    except Exception:
        return ""


def fetch_attachments(token: str, message_id: str) -> List[Dict[str, Any]]:
    """
    Robust Graph attachment fetch.

    Why 2-step?
    - /attachments returns items typed as microsoft.graph.attachment (base type)
    - contentBytes exists only on microsoft.graph.fileAttachment
    - Selecting contentBytes on the collection can cause 400.

    Returns list of attachments with a consistent schema:
      [{
        "name": str,
        "contentType": str,
        "size": int|None,
        "file_ext": ".pdf"|".xlsx"|...,
        "content_bytes": bytes,        # preferred in our pipeline
        "bytes": bytes,                # alias for compatibility
        "contentBytes": base64_str,    # alias for compatibility
        "isInline": bool|None,
      }]
    """
    list_url = f"{GRAPH_ROOT}/users/{RFQ_MAILBOX}/messages/{message_id}/attachments"

    # Only select properties that exist on microsoft.graph.attachment (base type)
    params = {
        "$select": "id,name,contentType,size,isInline",
        "$top": 50,
    }

    data = graph_get(list_url, token, params=params)
    rows = data.get("value", []) or []

    out: List[Dict[str, Any]] = []

    for a in rows:
        atype = (a.get("@odata.type") or "").lower()

        # Keep only fileAttachment
        if "fileattachment" not in atype:
            continue

        if a.get("isInline"):
            continue

        att_id = a.get("id")
        if not att_id:
            continue

        detail_url = f"{list_url}/{att_id}"
        detail = graph_get(detail_url, token, params=None)

        name = (detail.get("name") or a.get("name") or "").strip()
        ctype = (detail.get("contentType") or a.get("contentType") or "application/octet-stream").strip()
        size = detail.get("size") if detail.get("size") is not None else a.get("size")

        content_bytes = b""
        b64 = detail.get("contentBytes")

        if isinstance(b64, str) and b64.strip():
            try:
                content_bytes = base64.b64decode(b64)
            except Exception:
                content_bytes = b""
        else:
            # Fallback: download raw content
            value_url = f"{detail_url}/$value"
            try:
                content_bytes = graph_get_bytes(value_url, token)
            except Exception:
                content_bytes = b""

        if not content_bytes:
            continue

        # Ensure base64 string is available (for components that expect it)
        content_b64 = b64 if isinstance(b64, str) and b64.strip() else _b64encode_bytes(content_bytes)

        out.append(
            {
                "name": name,
                "contentType": ctype,
                "size": size,
                "file_ext": _file_ext(name),
                "content_bytes": content_bytes,
                "bytes": content_bytes,           # compatibility alias
                "contentBytes": content_b64,      # compatibility alias
                "isInline": bool(a.get("isInline")) if a.get("isInline") is not None else None,
            }
        )

    return out
