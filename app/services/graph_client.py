import time
import requests
from typing import Dict, Any, Optional, List
import msal

from config import CLIENT_ID, CLIENT_SECRET, AUTHORITY, GRAPH_SCOPE


def get_graph_token() -> str:
    if not (CLIENT_ID and CLIENT_SECRET and AUTHORITY):
        raise RuntimeError("Missing CLIENT_ID / CLIENT_SECRET / AUTHORITY in .env for Microsoft Graph")

    app = msal.ConfidentialClientApplication(
        CLIENT_ID,
        authority=AUTHORITY,
        client_credential=CLIENT_SECRET,
    )
    result = app.acquire_token_for_client(scopes=[GRAPH_SCOPE])

    if "access_token" not in result:
        # Give the real MSAL error details (very useful in production)
        raise RuntimeError(f"GRAPH TOKEN ERROR: {result}")

    return result["access_token"]


def _extract_graph_error(resp: requests.Response) -> str:
    """
    Try to extract the useful Graph error payload.
    """
    try:
        data = resp.json()
        err = data.get("error") or {}
        code = err.get("code")
        msg = err.get("message")
        inner = err.get("innerError") or {}
        rid = inner.get("request-id") or inner.get("requestId")
        dt = inner.get("date")
        parts = []
        if code:
            parts.append(f"code={code}")
        if msg:
            parts.append(f"message={msg}")
        if rid:
            parts.append(f"requestId={rid}")
        if dt:
            parts.append(f"date={dt}")
        if parts:
            return " | ".join(parts)
        return resp.text
    except Exception:
        return resp.text


def _request_with_retry(
    method: str,
    url: str,
    token: str,
    *,
    params: Optional[Dict[str, Any]] = None,
    json_body: Optional[Dict[str, Any]] = None,
    timeout: int = 60,
    expect_json: bool = True,
    max_retries: int = 5,
) -> requests.Response:
    """
    Retries on transient Graph failures:
    - 429 Too Many Requests (uses Retry-After)
    - 502/503/504
    """
    headers = {
        "Authorization": f"Bearer {token}",
    }

    if json_body is not None:
        headers["Content-Type"] = "application/json"

    last_err = None
    for attempt in range(max_retries + 1):
        try:
            resp = requests.request(
                method,
                url,
                headers=headers,
                params=params,
                json=json_body,
                timeout=timeout,
            )

            if resp.status_code in (429, 502, 503, 504):
                # Backoff
                retry_after = resp.headers.get("Retry-After")
                if retry_after:
                    try:
                        sleep_s = int(retry_after)
                    except Exception:
                        sleep_s = 2 + attempt
                else:
                    sleep_s = 2 + attempt

                last_err = f"{resp.status_code}: {_extract_graph_error(resp)}"
                time.sleep(min(sleep_s, 15))
                continue

            return resp

        except requests.RequestException as e:
            last_err = str(e)
            time.sleep(min(2 + attempt, 10))
            continue

    raise RuntimeError(f"GRAPH {method} failed after retries: {last_err}")

def graph_post(url: str, token: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """
    POST to Microsoft Graph (JSON).
    Returns JSON if present, else {}.
    """
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    r = requests.post(url, headers=headers, json=payload, timeout=30)

    # Graph sendMail often returns 202 with empty body
    if r.status_code not in (200, 201, 202):
        raise Exception(f"Graph POST failed {r.status_code}: {r.text}")

    try:
        return r.json() if r.text else {}
    except Exception:
        return {}


def graph_get(url: str, token: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    resp = _request_with_retry("GET", url, token, params=params, timeout=60, expect_json=True)
    if not resp.ok:
        raise RuntimeError(f"GRAPH GET failed {resp.status_code}: {_extract_graph_error(resp)}")
    try:
        return resp.json()
    except Exception:
        raise RuntimeError(f"GRAPH GET expected JSON but got: {resp.text[:500]}")


def graph_get_bytes(url: str, token: str) -> bytes:
    resp = _request_with_retry("GET", url, token, timeout=120, expect_json=False)
    if not resp.ok:
        raise RuntimeError(f"GRAPH GET bytes failed {resp.status_code}: {_extract_graph_error(resp)}")
    return resp.content


def graph_patch(url: str, token: str, payload: Dict[str, Any]) -> None:
    resp = _request_with_retry("PATCH", url, token, json_body=payload, timeout=60, expect_json=True)
    if not resp.ok:
        raise RuntimeError(f"GRAPH PATCH failed {resp.status_code}: {_extract_graph_error(resp)}")


# Optional helper (doesn't break anything if unused)
def graph_get_all(url: str, token: str, params: Optional[Dict[str, Any]] = None, max_pages: int = 20) -> List[Dict[str, Any]]:
    """
    Fetch all pages for Graph list endpoints that return:
      { "value": [...], "@odata.nextLink": "..." }
    """
    out: List[Dict[str, Any]] = []
    next_url = url
    next_params = dict(params or {})

    for _ in range(max_pages):
        data = graph_get(next_url, token, params=next_params)
        out.extend(data.get("value", []) or [])
        nxt = data.get("@odata.nextLink")
        if not nxt:
            break
        # nextLink already contains query string, so drop params for subsequent calls
        next_url = nxt
        next_params = None

    return out
