"""Reviewer feedback on submitted timesheets.

One row per (timesheet, reviewer). Reviewers edit in place; no thread.
The employee whose timesheet it is never sees these rows — visibility is
enforced at the router layer.
"""
import uuid
from sqlalchemy import Column, String, Text, DateTime, ForeignKey, Index
from sqlalchemy.sql import func

from app.database import Base


REVIEWER_ROLES = ("line_manager", "resource_manager")


class TimesheetFeedback(Base):
    __tablename__ = "timesheet_feedback"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    timesheet_id = Column(
        String, ForeignKey("timesheets.id", ondelete="CASCADE"), nullable=False,
    )
    reviewer_id = Column(
        String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True,
    )
    # 'line_manager' or 'resource_manager'. Stored for display and to know which
    # capacity the reviewer wrote in.
    reviewer_role = Column(String, nullable=False)
    body = Column(Text, nullable=False)

    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("timesheet_feedback_ts_reviewer_uniq", "timesheet_id", "reviewer_id", unique=True),
        Index("timesheet_feedback_reviewer_idx", "reviewer_id", "created_at"),
    )
