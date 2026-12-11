"""Weekly timesheets with append-only audit log.

Each user has at most one timesheet per (period_start) week. The grid the user
sees is materialised on the frontend from `timesheet_entries` (one row per
project × day).

After approval, the timesheet is `locked` — only an admin can force-edit, which
writes a `force_edited` step with the original snapshot for audit.
"""
import uuid
from sqlalchemy import Column, String, Text, DateTime, Date, ForeignKey, Index, Boolean, Float
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


class Timesheet(Base):
    __tablename__ = "timesheets"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    period_start = Column(Date, nullable=False)  # Monday
    period_end = Column(Date, nullable=False)    # Sunday
    status = Column(String, nullable=False, default="draft")  # draft | submitted | returned | approved | rejected
    submitted_at = Column(DateTime(timezone=True), nullable=True)
    approver_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    decided_at = Column(DateTime(timezone=True), nullable=True)
    total_hours = Column(Float, nullable=False, default=0)
    # Days are the unit (2026-08-31): sum of day credits (full=1.0, half=0.5).
    # total_hours stays as legacy/presentation — nothing new reads it.
    total_days = Column(Float, nullable=False, default=0, server_default="0")
    locked = Column(Boolean, nullable=False, default=False)
    # Stamped by the review-escalation job so approvers are re-nudged at most
    # once per 24h about the same stale submission.
    last_review_nudge_at = Column(DateTime(timezone=True), nullable=True)

    custom_fields = Column(JSONB, nullable=False, default=dict, server_default="{}")

    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("timesheets_user_period_uniq", "user_id", "period_start", unique=True),
        Index("timesheets_status_idx", "status"),
        Index("timesheets_approver_idx", "approver_id"),
        Index("timesheets_custom_fields_gin_idx", "custom_fields", postgresql_using="gin"),
    )


class TimesheetEntry(Base):
    __tablename__ = "timesheet_entries"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    timesheet_id = Column(String, ForeignKey("timesheets.id", ondelete="CASCADE"), nullable=False)
    project_id = Column(String, ForeignKey("projects.id", ondelete="RESTRICT"), nullable=False)
    date = Column(Date, nullable=False)
    hours = Column(Float, nullable=False, default=0)
    # Day-level state (full | half), same value on every entry of the date.
    # Hours are derived from it (8/4 split across the day's entries) — the
    # team doesn't bill hours; a day is Full or Half (Satish, 2026-08-31).
    day_type = Column(String, nullable=True)
    note = Column(Text, nullable=True)
    billable = Column(Boolean, nullable=False, default=True)

    custom_fields = Column(JSONB, nullable=False, default=dict, server_default="{}")

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("ts_entries_timesheet_idx", "timesheet_id"),
        Index("ts_entries_project_date_idx", "project_id", "date"),
        Index("ts_entries_unique", "timesheet_id", "project_id", "date", unique=True),
        Index("ts_entries_custom_fields_gin_idx", "custom_fields", postgresql_using="gin"),
    )


class TimesheetStep(Base):
    """Append-only audit + workflow log.

    `step` values:
      created | edited | submitted | returned | approved | rejected
      | reopened | force_edited | unlocked | locked
    """
    __tablename__ = "timesheet_steps"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    timesheet_id = Column(String, ForeignKey("timesheets.id", ondelete="CASCADE"), nullable=False)
    step = Column(String, nullable=False)
    actor_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    note = Column(Text, nullable=True)
    diff = Column(JSONB, nullable=False, default=dict, server_default="{}")  # {entry_id: {field: {before, after}}}
    snapshot = Column(JSONB, nullable=True)  # full row snapshot pre-change for force_edited / locked transitions
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("ts_steps_timesheet_idx", "timesheet_id"),
        Index("ts_steps_step_idx", "step"),
    )
