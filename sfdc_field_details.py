from dotenv import load_dotenv
load_dotenv(override=True)

import os
import json
import requests
from typing import Any, Dict, List

from app import create_app
from app.models import Quote
from app.services.sfdc_service import get_sfdc_token, _norm_url, _sfdc_headers
from app.services.sfdc_mapper import lead_payload_from_quote


QUOTE_ID = int(os.getenv("QUOTE_ID_FOR_TEST", "1"))
LEAD_OBJ = os.getenv("SFDC_LEAD_OBJECT", "Lead").strip()
API_VER = os.getenv("SFDC_API_VERSION", "60.0").strip()

def is_required_create_field(f: dict) -> bool:
    # practical "required on create" definition
    return bool(f.get("createable")) and (not f.get("nillable", True)) and (not f.get("defaultedOnCreate", False))

def picklist_active_values(f: dict) -> List[str]:
    vals = f.get("picklistValues") or []
    return [v["value"] for v in vals if v.get("active")]

def infer_python_type(v: Any) -> str:
    if v is None:
        return "None"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float"
    if isinstance(v, str):
        return "str"
    if isinstance(v, list):
        return "list"
    if isinstance(v, dict):
        return "dict"
    return type(v).__name__

def normalize_sf_type(sf_type: str) -> str:
    # SF describe types: string, textarea, picklist, boolean, double, currency, date, datetime, int, phone, email, url...
    return (sf_type or "").lower()

def type_risk(sf_type: str, value: Any, pick_vals: List[str]) -> str:
    t = normalize_sf_type(sf_type)
    if value is None:
        return ""  # missing handled elsewhere

    # Picklist validation
    if t in ("picklist", "multipicklist"):
        if isinstance(value, str):
            if value not in pick_vals:
                return "PICKLIST_VALUE_NOT_ALLOWED"
        else:
            return "PICKLIST_NON_STRING"

    # Numeric types
    if t in ("double", "currency", "percent", "int"):
        if not isinstance(value, (int, float)):
            return "NUMERIC_EXPECTED"

    # Boolean types
    if t == "boolean":
        if not isinstance(value, bool):
            return "BOOLEAN_EXPECTED"

    # Date/DateTime: we are sending strings usually
    if t in ("date", "datetime"):
        if not isinstance(value, str):
            return "DATE_EXPECTED_ISO_STRING"

    return ""

app = create_app()

with app.app_context():
    q = Quote.query.get(QUOTE_ID)
    if not q:
        raise SystemExit(f"Quote not found: {QUOTE_ID}")

    tok = get_sfdc_token()
    base = f"{_norm_url(tok['instance_url'])}/services/data/v{API_VER}"

    # Describe Lead object
    r = requests.get(f"{base}/sobjects/{LEAD_OBJ}/describe", headers=_sfdc_headers(tok["access_token"]), timeout=60)
    r.raise_for_status()
    desc = r.json()

    fields = desc.get("fields", []) or []

    # Index SF fields by API name
    sf_by_name: Dict[str, dict] = {f["name"]: f for f in fields}

    payload = lead_payload_from_quote(q)

    report = {
        "lead_object": LEAD_OBJ,
        "quote_id": QUOTE_ID,
        "payload_key_count": len(payload),
        "sections": {
            "missing_required": [],
            "mapped_ok": [],
            "mapped_risky": [],
            "mapped_not_in_sfdc": [],
            "unmapped_required_in_sfdc": [],
        }
    }

    # 1) Check required fields in SFDC that are missing in payload
    required_fields = [f for f in fields if is_required_create_field(f)]
    for f in required_fields:
        name = f["name"]
        if name not in payload or payload.get(name) in (None, ""):
            report["sections"]["missing_required"].append({
                "field": name,
                "label": f.get("label"),
                "type": f.get("type"),
                "picklist_values": picklist_active_values(f)[:50] if f.get("type") in ("picklist", "multipicklist") else None
            })

    # 2) For each payload key, compare to SF describe
    for k, v in payload.items():
        sf = sf_by_name.get(k)
        if not sf:
            report["sections"]["mapped_not_in_sfdc"].append({
                "field": k,
                "value_preview": (str(v)[:120] if v is not None else None)
            })
            continue

        sf_type = sf.get("type")
        pick_vals = picklist_active_values(sf) if sf_type in ("picklist", "multipicklist") else []

        risk = type_risk(sf_type, v, pick_vals)

        row = {
            "field": k,
            "label": sf.get("label"),
            "sf_type": sf_type,
            "required_on_create": is_required_create_field(sf),
            "value_preview": (str(v)[:120] if v is not None else None),
            "python_type": infer_python_type(v),
        }

        if risk:
            row["risk"] = risk
            if pick_vals and risk.startswith("PICKLIST"):
                row["allowed_picklist_values"] = pick_vals[:50]
            report["sections"]["mapped_risky"].append(row)
        else:
            report["sections"]["mapped_ok"].append(row)

    # 3) Required fields in SFDC that you didn't map at all
    payload_keys = set(payload.keys())
    for f in required_fields:
        if f["name"] not in payload_keys:
            report["sections"]["unmapped_required_in_sfdc"].append({
                "field": f["name"],
                "label": f.get("label"),
                "type": f.get("type"),
                "picklist_values": picklist_active_values(f)[:50] if f.get("type") in ("picklist", "multipicklist") else None
            })

    # Pretty print summary + save JSON file
    print("\n=== SFDC Mapping Audit Summary ===")
    print("Lead object:", report["lead_object"])
    print("Quote ID:", report["quote_id"])
    print("Payload keys:", report["payload_key_count"])
    for sec in report["sections"]:
        print(f"{sec}: {len(report['sections'][sec])}")

    out_file = "sfdc_mapping_audit_report.json"
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    print("\nSaved report:", out_file)
