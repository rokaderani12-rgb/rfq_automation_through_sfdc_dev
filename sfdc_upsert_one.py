# sfdc_upsert_one.py
"""
Purpose:
  - Upsert ONE Quote -> Salesforce Lead__c (and Lines if enabled)
  - Prints Lead Id and Lead URL

How to run:
  (venv) python sfdc_upsert_one.py

Notes:
  - Make sure you already ran: python db_init.py
  - Make sure you already inserted a quote: python quote_seed.py
  - Set QUOTE_ID below if needed
"""

import os
from dotenv import load_dotenv

load_dotenv(override=True)

# Change this if you want to upsert a different quote
QUOTE_ID = int(os.getenv("QUOTE_ID", "1"))

from app import create_app
from app.services.sfdc_service import upsert_lead_for_quote_id
from app.models import Quote


def main():
    app = create_app()

    with app.app_context():
        q = Quote.query.get(QUOTE_ID)
        if not q:
            print(f"Quote not found: {QUOTE_ID}")
            return

        print(f"Using Quote ID: {QUOTE_ID}")
        print(f"custom_rfq_id: {q.custom_rfq_id}")
        print(f"status: {q.status}")

        lead_id = upsert_lead_for_quote_id(QUOTE_ID)

        if not lead_id:
            print("Upsert done. Lead Id: None (check logs/debug.log for details)")
            return

        # Refresh quote to get URL saved by sfdc_service
        q2 = Quote.query.get(QUOTE_ID)
        print("Upsert done. Lead Id:", lead_id)
        print("Lead URL:", getattr(q2, "sfdc_lead_url", None))


if __name__ == "__main__":
    main()
