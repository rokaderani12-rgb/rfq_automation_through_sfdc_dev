# models.py (DROP-IN REPLACEMENT)
# ✅ Adds Quote fields needed for your new logic:
#    - lead_owner_email (Lead Owner email basis)
#    - rfq_internal_owner_email / rfq_internal_owner_name
#    - contact_name / contact_mobile / contact_company / contact_email
#    - is_urgent (email flagged)
#    - cc_emails (stores CC list as JSON string)
# ✅ Adds optional SalesPerson table for CC -> Sales Person Name + Region mapping
#    (you can start with it empty and fill via DB)

from datetime import datetime
from app import db
from app.services.time_utils import ist_now

class Quote(db.Model):
    __tablename__ = "quotes"
    id = db.Column(db.Integer, primary_key=True)

    # email/meta
    original_message_id = db.Column(db.Text, unique=True, index=True)
    internet_message_id = db.Column(db.Text, unique=True, index=True, nullable=True)
    conversation_id = db.Column(db.Text, nullable=True)
    custom_rfq_id = db.Column(db.String(64), unique=True, index=True)
    rfq_received_at = db.Column(db.DateTime(timezone=True), default=ist_now)

    email_subject = db.Column(db.Text, nullable=True)
    email_from = db.Column(db.Text, nullable=True)
    email_link = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(32), default="Pending")

    # -----------------------------
    # NEW: Lead/RFQ ownership + contact fields
    # -----------------------------
    lead_owner_email = db.Column(db.Text, nullable=True)                 # internal sender email for Lead Owner
    rfq_internal_owner_email = db.Column(db.Text, nullable=True)         # internal sender email (rfq internal owner)
    rfq_internal_owner_name = db.Column(db.Text, nullable=True)          # name fallback from email local-part

    contact_name = db.Column(db.Text, nullable=True)                     # external contact full name
    contact_mobile = db.Column(db.Text, nullable=True)                   # external contact phone
    contact_company = db.Column(db.Text, nullable=True)                  # resolved company (project details else domain)
    contact_email = db.Column(db.Text, nullable=True)                    # external email used for lead/contact

    is_urgent = db.Column(db.Boolean, default=False)                     # based on email flag
    cc_emails = db.Column(db.Text, nullable=True)                        # JSON string list of cc emails (for mapping)

    # Project details (from body)
    project_name = db.Column(db.Text, nullable=True)
    customer_email = db.Column(db.Text, nullable=True)
    customer_name = db.Column(db.Text, nullable=True)
    end_customer_name = db.Column(db.Text, nullable=True)
    annual_quantity = db.Column(db.Text, nullable=True)
    stage_of_project = db.Column(db.Text, nullable=True)
    application = db.Column(db.Text, nullable=True)
    sop_date = db.Column(db.Text, nullable=True)  # keep text; parse later if consistent
    segment = db.Column(db.Text, nullable=True)
    equivalent_acceptance = db.Column(db.Text, nullable=True)
    sales_person_name = db.Column(db.Text, nullable=True)
    region = db.Column(db.Text, nullable=True)
    potential = db.Column(db.Text, nullable=True)
    currency = db.Column(db.Text, nullable=True)
    confidence = db.Column(db.Text, nullable=True)
    probability = db.Column(db.Text, nullable=True)
    address = db.Column(db.Text, nullable=True)

    # SFDC trace
    sfdc_lead_id = db.Column(db.String(32), nullable=True)
    sfdc_lead_url = db.Column(db.Text, nullable=True)

    created_at = db.Column(db.DateTime(timezone=True), default=ist_now)
    updated_at = db.Column(db.DateTime(timezone=True), default=ist_now, onupdate=ist_now)


class SalesPerson(db.Model):
    """
    Optional mapping table:
    - Fill this with your internal sales team.
    - Used to map CC recipients -> Sales Person Name + Region.
    """
    __tablename__ = "sales_persons"
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.Text, unique=True, index=True, nullable=False)
    name = db.Column(db.Text, nullable=False)
    region = db.Column(db.Text, nullable=True)

    created_at = db.Column(db.DateTime(timezone=True), default=ist_now)
    updated_at = db.Column(db.DateTime(timezone=True), default=ist_now, onupdate=ist_now)


class QuoteItem(db.Model):
    __tablename__ = "quote_items"
    __table_args__ = (
        # Prevent duplicate line numbers per quote (helps SFDC upsert consistency)
        db.UniqueConstraint("quote_id", "line_no", name="uq_quote_line_no"),
    )

    id = db.Column(db.Integer, primary_key=True)
    quote_id = db.Column(db.Integer, db.ForeignKey("quotes.id", ondelete="CASCADE"), index=True)

    line_no = db.Column(db.Integer, nullable=False)

    # Stable content hash (recommended for SFDC external id in future)
    # If you don’t use it in SFDC yet, still helpful for dedupe/debug.
    line_hash = db.Column(db.String(64), nullable=True, index=True)

    customer_part_number = db.Column(db.Text, nullable=True)
    customer_description = db.Column(db.Text, nullable=True)
    customer_make = db.Column(db.Text, nullable=True)
    qty_required = db.Column(db.Text, nullable=True)
    qps = db.Column(db.Text, nullable=True)
    urgency = db.Column(db.Text, nullable=True)
    comments = db.Column(db.Text, nullable=True)

    mpn = db.Column(db.Text, nullable=True)
    ms_suggested_part = db.Column(db.Text, nullable=True)
    ms_suggested_make = db.Column(db.Text, nullable=True)
    target_price = db.Column(db.Text, nullable=True)

    attachment_names = db.Column(db.Text, nullable=True)  # comma-separated attachment filenames


    created_at = db.Column(db.DateTime(timezone=True), default=ist_now)

    quote = db.relationship("Quote", backref=db.backref("items", cascade="all, delete-orphan", lazy=True, order_by="QuoteItem.line_no"))
