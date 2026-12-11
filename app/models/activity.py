import uuid
from sqlalchemy import Column, String, Date, DateTime, ForeignKey, Index, CheckConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


class Activity(Base):
    """Append-only audit log AND sales-touch record.

    A plain audit row sets entity_type/entity_id/action/actor_id/payload.
    A "sales touch" additionally sets `touch_type` (and direction/outcome/etc.)
    — the typed outreach record used by the Outreach Hub and dashboards.
    """
    __tablename__ = "activities"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    entity_type = Column(String, nullable=False)  # 'lead' | 'opportunity' | 'company' | ...
    entity_id = Column(String, nullable=False)
    action = Column(String, nullable=False)  # created|updated|deleted|status_changed|custom
    actor_id = Column(String, ForeignKey("users.id"), nullable=True)
    payload = Column(JSONB, nullable=True)   # diff, notes, etc.

    # Sales-touch fields (nullable; present only on outreach touches).
    touch_type = Column(String, nullable=True)   # email_out|email_in|call|linkedin_touch|meeting|note
    direction = Column(String, nullable=True)    # outbound|inbound
    outcome = Column(String, nullable=True)      # connected|voicemail|no_answer|replied|bounced
    contact_id = Column(String, ForeignKey("company_contacts.id", ondelete="SET NULL"), nullable=True)
    template_id = Column(String, ForeignKey("cadences.id", ondelete="SET NULL"), nullable=True)
    occurred_at = Column(DateTime(timezone=True), nullable=True)
    next_action_date = Column(Date, nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        CheckConstraint(
            "touch_type IS NULL OR touch_type IN "
            "('email_out','email_in','call','linkedin_touch','meeting','note')",
            name="activities_touch_type_check",
        ),
        CheckConstraint(
            "direction IS NULL OR direction IN ('outbound','inbound')",
            name="activities_direction_check",
        ),
        CheckConstraint(
            "outcome IS NULL OR outcome IN "
            "('connected','voicemail','no_answer','replied','bounced')",
            name="activities_outcome_check",
        ),
        Index("activities_entity_idx", "entity_type", "entity_id", "created_at"),
        Index("activities_actor_idx", "actor_id", "created_at"),
        Index(
            "activities_touch_entity_idx", "entity_type", "entity_id", "occurred_at",
            postgresql_where=text("touch_type IS NOT NULL"),
        ),
        Index(
            "activities_next_action_idx", "next_action_date",
            postgresql_where=text("next_action_date IS NOT NULL"),
        ),
    )
