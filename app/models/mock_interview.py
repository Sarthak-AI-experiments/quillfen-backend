"""Mock interview records for bench training.

Distinct from `interviews` (which is candidate-hiring-focused). Subject is
polymorphic — exactly one of user_id / candidate_id set.
"""
import uuid
from sqlalchemy import (
    Column, String, Text, DateTime, Float, ForeignKey, Index,
    CheckConstraint, JSON,
)
from sqlalchemy.sql import func

from app.database import Base


MOCK_STATUSES = ("pending", "completed", "qualified", "needs_improvement", "rejected")


class MockInterview(Base):
    __tablename__ = "mock_interviews"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=True)
    candidate_id = Column(String, ForeignKey("candidates.id", ondelete="CASCADE"), nullable=True)
    mock_date = Column(DateTime(timezone=True), nullable=False)
    mode = Column(String, nullable=True)
    domain_skill = Column(String, nullable=True)
    panel_member_ids = Column(JSON, nullable=True)
    status = Column(String, nullable=False, default="pending")
    gcal_event_id = Column(String, nullable=True)
    meet_link = Column(String, nullable=True)
    score = Column(Float, nullable=True)
    panel_feedback = Column(Text, nullable=True)
    improvement_areas = Column(Text, nullable=True)
    final_recommendation = Column(Text, nullable=True)

    created_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        CheckConstraint(
            "((user_id IS NOT NULL)::int + (candidate_id IS NOT NULL)::int) = 1",
            name="mock_interviews_subject_chk",
        ),
        Index("mock_interviews_status_idx", "status"),
        Index("mock_interviews_user_idx", "user_id", "mock_date"),
        Index("mock_interviews_candidate_idx", "candidate_id", "mock_date"),
    )
