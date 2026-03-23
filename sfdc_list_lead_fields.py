"""
Lists all fields of Lead__c (or Lead) with:
- API Name
- Label
- Type
- Required on create
- Picklist values (if any)

Usage:
  python sfdc_list_lead_fields.py
"""

import requests
import time
import jwt
from cryptography.hazmat.primitives import serialization
from dotenv import load_dotenv
import os
import json

# -------------------------------------------------
# Load env + config (same as your project)
# -------------------------------------------------
load_dotenv()

SFDC_LOGIN_URL = os.getenv("SFDC_LOGIN_URL")
SFDC_CLIENT_ID = os.getenv("SFDC_CLIENT_ID")
SFDC_USERNAME = os.getenv("SFDC_USERNAME")
SFDC_PRIVATE_KEY_PATH = os.getenv("SFDC_PRIVATE_KEY_PATH")
SFDC_API_VERSION = os.getenv("SFDC_API_VERSION", "60.0")
SFDC_LEAD_OBJECT = os.getenv("SFDC_LEAD_OBJECT", "Lead__c")


# -------------------------------------------------
# Auth helpers
# -------------------------------------------------
def _load_private_key():
    with open(SFDC_PRIVATE_KEY_PATH, "rb") as f:
        return serialization.load_pem_private_key(f.read(), password=None)


def get_sfdc_token():
    now = int(time.time())
    key = _load_private_key()

    payload = {
        "iss": SFDC_CLIENT_ID,
        "sub": SFDC_USERNAME,
        "aud": SFDC_LOGIN_URL,
        "iat": now,
        "exp": now + 180,
    }

    assertion = jwt.encode(payload, key, algorithm="RS256")

    r = requests.post(
        f"{SFDC_LOGIN_URL.rstrip('/')}/services/oauth2/token",
        data={
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": assertion,
        },
        timeout=60,
    )

    r.raise_for_status()
    data = r.json()
    return data["access_token"], data["instance_url"]


# -------------------------------------------------
# Main logic
# -------------------------------------------------
def main():
    token, instance_url = get_sfdc_token()
    base = f"{instance_url.rstrip('/')}/services/data/v{SFDC_API_VERSION}"

    describe_url = f"{base}/sobjects/{SFDC_LEAD_OBJECT}/describe"
    r = requests.get(
        describe_url,
        headers={"Authorization": f"Bearer {token}"},
        timeout=60,
    )
    r.raise_for_status()

    fields = r.json().get("fields", [])

    print(f"\nLead object: {SFDC_LEAD_OBJECT}")
    print(f"Total fields: {len(fields)}\n")

    for f in fields:
        print("=" * 60)
        print(f"API Name           : {f['name']}")
        print(f"Label              : {f['label']}")
        print(f"Type               : {f['type']}")
        print(f"Required on create : {f.get('nillable') is False}")

        if f["type"] == "reference":
            print(f"Reference To       : {f.get('referenceTo')}")
            print(f"Relationship Name  : {f.get('relationshipName')}")

        if f["type"] == "picklist":
            values = [v["value"] for v in f.get("picklistValues", []) if v.get("active")]
            print(f"Picklist values    : {values}")

    print("\nDone.\n")


if __name__ == "__main__":
    main()
