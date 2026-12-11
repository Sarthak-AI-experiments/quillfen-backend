import uuid
from sqlalchemy import Column, String, Text, Integer, DateTime, ForeignKey, Index, CheckConstraint
from sqlalchemy.sql import func

from app.database import Base


class SequenceEnrollment(Base):
    """Tracks the Day-4/8/12 outreach task sequence for a lead.

    step semantics:
      0 = first outreach logged (Day-0); a Day-4 task is open
      1 = Day-4 done; a Day-8 task is open
      2 = Day-8 done; a Day-12 task is open
      3 = Day-12 reached with no reply -> lead transitioned to PARKED (completed)
    `current_task_id` points at the open task spawned for the current step.
    """
    __tablename__ = "sequence_enrollments"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    lead_id = Column(String, ForeignKey("leads.id", ondelete="CASCADE"), nullable=False)
    owner_id = Column(String, ForeignKey("users.id"), nullable=True)
    contact_id = Column(String, ForeignKey("company_contacts.id", ondelete="SET NULL"), nullable=True)
    status = Column(String, nullable=False, default="active")  # active|completed|stopped|parked
    current_step = Column(Integer, nullable=False, default=0)
    current_task_id = Column(String, ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True)

    started_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    last_step_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        CheckConstraint(
            "status IN ('active','completed','stopped','parked')",
            name="sequence_enrollments_status_check",
        ),
        Index("sequence_enrollments_lead_idx", "lead_id"),
        Index("sequence_enrollments_status_idx", "status"),
        Index("sequence_enrollments_owner_idx", "owner_id"),
    )


class SendWindowOverride(Base):
    """Append-only log of sends outside approved send windows (AUT-12)."""
    __tablename__ = "send_window_overrides"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id"), nullable=True)
    lead_id = Column(String, ForeignKey("leads.id", ondelete="SET NULL"), nullable=True)
    contact_id = Column(String, ForeignKey("company_contacts.id", ondelete="SET NULL"), nullable=True)
    channel = Column(String, nullable=True)  # email|call|linkedin_touch
    override_reason = Column(Text, nullable=False)
    attempted_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    contact_timezone = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("send_window_overrides_user_idx", "user_id", "attempted_at"),
    )
