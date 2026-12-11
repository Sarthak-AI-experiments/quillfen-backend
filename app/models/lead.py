import uuid
from sqlalchemy import (
    Column, String, Text, Date, Boolean, Integer, DateTime, ForeignKey,
    Index, CheckConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base

# Lead-reachable states (the full machine incl. deal-only states lives in
# app.services.state_machine; opportunities own PROPOSAL_SENT..CLOSED_*).
LEAD_STATES = (
    "NEW", "QUALIFIED", "CONTACTED", "IN_FOLLOW_UP", "ENGAGED",
    "MEETING_SCHEDULED", "PROPOSAL_SENT", "NEGOTIATION", "PARKED",
    "CLOSED_WON", "CLOSED_LOST", "DISQUALIFIED",
)


class Lead(Base):
    __tablename__ = "leads"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))

    # Core fixed columns
    full_name = Column(String, nullable=False)
    primary_email = Column(String, nullable=True)
    primary_phone = Column(String, nullable=True)
    source = Column(String, nullable=True)  # linkedin|apollo|referral|event|manual|other

    # State machine (replaces the legacy `status`). Enforced server-side by
    # app.services.state_machine; CHECK constraint guards the DB layer.
    state = Column(String, nullable=False, default="NEW", server_default="NEW")

    # The sales contact this lead is for (and through it, the account/company).
    contact_id = Column(String, ForeignKey("company_contacts.id", ondelete="SET NULL"), nullable=True)

    demand_signal = Column(Text, nullable=True)
    qual_need = Column(Boolean, nullable=True)
    qual_authority = Column(Boolean, nullable=True)
    qual_uses_contract_staffing = Column(Boolean, nullable=True)
    lead_score = Column(Integer, nullable=True)  # computed; see state_machine/scoring
    parked_until = Column(Date, nullable=True)
    disqualify_reason = Column(String, nullable=True)

    notes = Column(Text, nullable=True)
    tags = Column(JSONB, nullable=True)

    owner_id = Column(String, ForeignKey("users.id"), nullable=True)
    created_by = Column(String, ForeignKey("users.id"), nullable=True)

    # Custom field values keyed by definition id: {"<def_id>": <value>}
    custom_fields = Column(JSONB, nullable=False, default=dict, server_default="{}")

    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        CheckConstraint(
            "state IN (%s)" % ", ".join("'%s'" % s for s in LEAD_STATES),
            name="leads_state_check",
        ),
        Index("leads_owner_id_idx", "owner_id"),
        Index("leads_state_idx", "state"),
        Index("leads_owner_state_idx", "owner_id", "state"),
        Index("leads_parked_until_idx", "parked_until"),
        Index("leads_contact_id_idx", "contact_id"),
        Index("leads_created_at_idx", "created_at"),
        Index("leads_primary_email_idx", "primary_email"),
        Index("leads_primary_phone_idx", "primary_phone"),
        Index("leads_custom_fields_gin_idx", "custom_fields", postgresql_using="gin"),
        Index("leads_tags_gin_idx", "tags", postgresql_using="gin"),
    )
