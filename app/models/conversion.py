import uuid
from sqlalchemy import (
    Column, String, Text, Date, Integer, DateTime, ForeignKey, Index,
    Numeric, CheckConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base

# Opportunity-reachable states (deal record, Stages 5–6).
OPPORTUNITY_STATES = (
    "MEETING_SCHEDULED", "PROPOSAL_SENT", "NEGOTIATION",
    "CLOSED_WON", "CLOSED_LOST", "DISQUALIFIED",
)
ENGAGEMENT_MODELS = ("onsite", "remote", "hybrid")
LOSS_REASONS = (
    "price", "timing", "competitor", "no_budget",
    "no_decision", "lost_to_internal", "other",
)

# Probability auto-set by state (M4 stage-gate defaults).
PROBABILITY_BY_STATE = {
    "MEETING_SCHEDULED": 30,
    "PROPOSAL_SENT": 50,
    "NEGOTIATION": 70,
    "CLOSED_WON": 100,
    "CLOSED_LOST": 0,
    "DISQUALIFIED": 0,
}


class Opportunity(Base):
    """The deal record (Stages 5–6), created by converting a Lead on
    MEETING_SCHEDULED. Stored in the `conversions` table, which was reshaped
    from the legacy append-only conversion event log into this stateful entity
    (per discovery decision Q2/Q3). Per-state history lives in
    `state_transitions`; cadence attribution survives via cadence_enrollment_id.
    """
    __tablename__ = "conversions"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))

    # Originating lead (1:1, NOT NULL) and its account.
    lead_id = Column(String, ForeignKey("leads.id", ondelete="CASCADE"), nullable=False)
    account_id = Column(String, ForeignKey("companies.id", ondelete="SET NULL"), nullable=True)

    state = Column(String, nullable=False, default="MEETING_SCHEDULED", server_default="MEETING_SCHEDULED")

    requirement_summary = Column(Text, nullable=True)
    roles_required = Column(JSONB, nullable=True)  # list/struct of roles
    engagement_model = Column(String, nullable=True)  # onsite|remote|hybrid

    estimated_value = Column(Numeric(18, 2), nullable=True)
    currency = Column(String(3), nullable=True)
    probability = Column(Integer, nullable=False, default=30, server_default="30")
    expected_close_date = Column(Date, nullable=True)

    loss_reason = Column(String, nullable=True)  # mandatory when CLOSED_LOST

    notes = Column(Text, nullable=True)

    # Cadence enrollment in flight when the deal was created (attribution).
    cadence_enrollment_id = Column(String, ForeignKey("cadence_enrollments.id"), nullable=True)

    converted_by = Column(String, ForeignKey("users.id"), nullable=True)
    custom_fields = Column(JSONB, nullable=False, default=dict, server_default="{}")

    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        CheckConstraint(
            "state IN (%s)" % ", ".join("'%s'" % s for s in OPPORTUNITY_STATES),
            name="conversions_state_check",
        ),
        CheckConstraint(
            "engagement_model IS NULL OR engagement_model IN (%s)"
            % ", ".join("'%s'" % m for m in ENGAGEMENT_MODELS),
            name="conversions_engagement_model_check",
        ),
        CheckConstraint(
            "loss_reason IS NULL OR loss_reason IN (%s)"
            % ", ".join("'%s'" % r for r in LOSS_REASONS),
            name="conversions_loss_reason_check",
        ),
        Index("conversions_lead_idx", "lead_id"),
        Index("conversions_state_idx", "state"),
        Index("conversions_account_idx", "account_id"),
        Index("conversions_expected_close_idx", "expected_close_date"),
        Index("conversions_converted_by_idx", "converted_by"),
        Index("conversions_custom_fields_gin_idx", "custom_fields", postgresql_using="gin"),
    )


# Back-compat alias: existing imports reference `Conversion`. The table is now
# the Opportunity deal entity; the alias keeps those imports valid while call
# sites migrate to the Opportunity name.
Conversion = Opportunity
