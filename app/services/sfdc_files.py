import base64, json, requests
from typing import Dict, Any, Optional, List
from datetime import datetime

def upload_file_as_contentversion(instance_url: str, token: str, filename: str, data_bytes: bytes, api_version: str="60.0") -> Dict[str,Any]:
    """Creates ContentVersion. Returns json including id."""
    url = f"{instance_url}/services/data/v{api_version}/sobjects/ContentVersion"
    payload = {
        "Title": filename,
        "PathOnClient": filename,
        "VersionData": base64.b64encode(data_bytes).decode("utf-8")
    }
    r = requests.post(url, headers={"Authorization": f"Bearer {token}", "Content-Type":"application/json"}, data=json.dumps(payload), timeout=120)
    if not r.ok:
        raise RuntimeError(f"ContentVersion create failed {r.status_code}: {r.text}")
    return r.json()

def link_contentdocument(instance_url: str, token: str, content_document_id: str, linked_entity_id: str, api_version: str="60.0") -> Dict[str,Any]:
    url = f"{instance_url}/services/data/v{api_version}/sobjects/ContentDocumentLink"
    payload = {"ContentDocumentId": content_document_id, "LinkedEntityId": linked_entity_id, "ShareType":"V", "Visibility":"AllUsers"}
    r = requests.post(url, headers={"Authorization": f"Bearer {token}", "Content-Type":"application/json"}, data=json.dumps(payload), timeout=60)
    if not r.ok:
        raise RuntimeError(f"ContentDocumentLink create failed {r.status_code}: {r.text}")
    return r.json()
