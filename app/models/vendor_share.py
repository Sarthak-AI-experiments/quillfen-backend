"""Floating a requirement out to vendors.

One row per (requirement, vendor) send. The text and rate are a SNAPSHOT, not a
reference to the JD: recruiters edit what goes out, and each vendor may be shown
a different monthly rate, so the sent version has to survive independently of
later edits to the requirement itself.

Margin is never stored — it is the difference between the internal budget on the
JD and `monthly_rate` here, computed when an internal user asks. It must never
reach a vendor-facing surface.
"""
import uuid
from sqlalchemy import (
    Column, String, Text, DateTime, ForeignKey, Index, Integer, Float,
    UniqueConstraint, func,
)

from app.database import Base


class JDVendorShare(Base):
    __tablename__ = "jd_vendor_shares"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    jd_id = Column(String, ForeignKey("job_descriptions.id", ondelete="CASCADE"), nullable=False)
    vendor_company_id = Column(String, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False)

    # Who it went to. Denormalised on purpose: contacts get edited and deleted,
    # and "what address did we actually send to" is an audit fact.
    contact_email = Column(String, nullable=False)
    contact_name = Column(String, nullable=True)

    # The snapshot the vendor received.
    sent_title = Column(String, nullable=False)
    sent_description = Column(Text, nullable=True)
    # Monthly rate shown to THIS vendor, after our margin. Structured, unlike
    # the JD's free-text rate_or_salary, so it can be compared and summed.
    monthly_rate = Column(Float, nullable=True)
    rate_currency = Column(String, nullable=True, default="INR")

    # sent → viewed → responded, or declined. Not a workflow engine: single
    # level, no threading (Satish, 2026-08-28).
    status = Column(String, nullable=False, default="sent", server_default="sent")
    channel = Column(String, nullable=False, default="email", server_default="email")  # email | whatsapp

    # Reply routing: jd-{token}@reply.example.com resolves to this share
    # without guessing at the sender. It has to live inside an email local part,
    # so it stays a short opaque string rather than a JWT — which means expiry
    # is enforced here on the row, not inside the token.
    #
    # Only the sha256 is stored (same rule as screening_tokens): a database dump
    # can't be turned into a working reply address.
    reply_token_hash = Column(String, nullable=False)
    reply_expires_at = Column(DateTime(timezone=True), nullable=True)

    sent_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    sent_at = Column(DateTime(timezone=True), nullable=True)
    viewed_at = Column(DateTime(timezone=True), nullable=True)
    responded_at = Column(DateTime(timezone=True), nullable=True)
    response_note = Column(Text, nullable=True)
    profiles_received = Column(Integer, nullable=False, default=0, server_default="0")

    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("reply_token_hash", name="jd_vendor_shares_reply_token_key"),
        Index("jd_vendor_shares_jd_idx", "jd_id"),
        Index("jd_vendor_shares_vendor_idx", "vendor_company_id"),
        Index("jd_vendor_shares_token_idx", "reply_token_hash"),
    )
