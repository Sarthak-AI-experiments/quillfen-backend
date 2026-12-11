import uuid
from sqlalchemy import Column, String, Text, DateTime, ForeignKey, Index, Integer, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


class Cadence(Base):
    """A reusable sequence of email steps that can be applied to leads."""
    __tablename__ = "cadences"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    status = Column(String, nullable=False, default="draft")  # draft|active|archived

    # steps: list[{order:int, kind:"email", delay_days:int, subject_template:str, body_template:str}]
    steps = Column(JSONB, nullable=False, default=list, server_default="[]")

    created_by = Column(String, ForeignKey("users.id"), nullable=True)
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("cadences_status_idx", "status"),
    )


class CadenceEnrollment(Base):
    """A specific lead enrolled into a specific cadence under a sender (owner)."""
    __tablename__ = "cadence_enrollments"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    cadence_id = Column(String, ForeignKey("cadences.id", ondelete="CASCADE"), nullable=False)
    lead_id = Column(String, ForeignKey("leads.id", ondelete="CASCADE"), nullable=False)
    owner_id = Column(String, ForeignKey("users.id"), nullable=False)  # who sends
    status = Column(String, nullable=False, default="active")  # active|paused|completed|cancelled
    current_step_index = Column(Integer, nullable=False, default=0)
    paused_reason = Column(String, nullable=True)  # 'reply' | 'manual' | ...
    started_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    last_advanced_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("cadence_id", "lead_id", name="cadence_enrollments_unique"),
        Index("cadence_enrollments_cadence_idx", "cadence_id"),
        Index("cadence_enrollments_lead_idx", "lead_id"),
        Index("cadence_enrollments_status_idx", "status"),
        Index("cadence_enrollments_owner_idx", "owner_id"),
    )


class CadenceStepRun(Base):
    """A scheduled or completed send for a particular enrollment + step."""
    __tablename__ = "cadence_step_runs"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    enrollment_id = Column(String, ForeignKey("cadence_enrollments.id", ondelete="CASCADE"), nullable=False)
    step_index = Column(Integer, nullable=False)
    scheduled_at = Column(DateTime(timezone=True), nullable=False)
    sent_at = Column(DateTime(timezone=True), nullable=True)
    gmail_message_id = Column(String, nullable=True)
    status = Column(String, nullable=False, default="pending")  # pending|sent|skipped|failed
    error = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("cadence_step_runs_status_sched_idx", "status", "scheduled_at"),
        Index("cadence_step_runs_enrollment_idx", "enrollment_id"),
    )
