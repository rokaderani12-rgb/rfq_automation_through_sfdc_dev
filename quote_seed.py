from dotenv import load_dotenv
load_dotenv(override=True)

from datetime import datetime, timezone
from app import create_app, db
from app.models import Quote

app = create_app()

with app.app_context():
    q = Quote(
        custom_rfq_id="RFQ-TEST-0001",          # ✅ External ID candidate
        conversation_id="CONV-TEST-0001",
        rfq_received_at=datetime.now(timezone.utc),
        email_subject="Test RFQ for SFDC upsert",
        email_from="customer@example.com",
        status="New",                           # ✅ NOT "Project Details Pending"
        lead_owner_email="shahid@millenniumsemi.com",
        contact_name="Test Contact",
        contact_company="Test Company",
        contact_email="customer@example.com",
    )

    db.session.add(q)
    db.session.commit()
    print("Inserted Quote ID:", q.id)
    print("custom_rfq_id:", q.custom_rfq_id)
