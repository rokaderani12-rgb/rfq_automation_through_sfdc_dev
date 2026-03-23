from dotenv import load_dotenv
load_dotenv(override=True)

from app import create_app
from app.models import Quote

QUOTE_ID = 1

app = create_app()
with app.app_context():
    q = Quote.query.get(QUOTE_ID)
    if not q:
        print("Quote not found:", QUOTE_ID)
    else:
        print("Quote found:", q.id)
        print("status:", q.status)
        print("custom_rfq_id:", q.custom_rfq_id)
        print("conversation_id:", q.conversation_id)
        print("email_subject:", q.email_subject)
        print("email_from:", q.email_from)
