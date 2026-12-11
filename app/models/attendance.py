"""Derived attendance register — Phase 1 of the "Attendance on Autopilot" spec.

One row per person per working day. Verdicts are DERIVED nightly from the
timesheet daily-update signal (a non-empty note — the same query that powers
the evening nudge), approved leave, and the holiday calendar. Nobody marks
attendance by hand: HR overrides are the logged exception (Phase 3), and rows
freeze at month-close (Phase 3). Until then every row stays recomputable while
its timesheet week is editable.
"""
import uuid

from sqlalchemy import Column, Integer, String, Text, DateTime, Date, Boolean, ForeignKey, Index
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


class AttendanceDay(Base):
    __tablename__ = "attendance_days"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    day = Column(Date, nullable=False)
    # present | half_day | leave_paid | leave_unpaid | holiday | weekend | absent
    status = Column(String, nullable=False)
    # derived (daily update) | leave (approved request) | calendar (holiday /
    # weekend) | override (HR, with reason — never recomputed)
    decided_by = Column(String, nullable=False, default="derived")
    # An absent day starts provisional: the person can still fix it (write the
    # update while the week is editable, or apply leave) right up to
    # month-close. A half-day row is provisional while the worked half has no
    # note yet — reviewed at close as 0.5 absent, never silently docked.
    provisional = Column(Boolean, nullable=False, default=False)
    # Month-close freeze (Phase 3). Finalized rows are never recomputed; late
    # timesheet edits surface as next month's carried adjustment instead.
    finalized = Column(Boolean, nullable=False, default=False)
    leave_request_id = Column(String, ForeignKey("leave_requests.id", ondelete="SET NULL"), nullable=True)
    override_reason = Column(Text, nullable=True)
    override_by = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("attendance_days_user_day_uniq", "user_id", "day", unique=True),
        Index("attendance_days_day_idx", "day"),
    )


class AttendanceMonth(Base):
    """Month-close state (Phase 3). One row per month once anyone acts on it.
    Close freezes the month's attendance_days, grades the hours ladder,
    computes LOP, snapshots the payroll numbers, and emails the CSV. Re-open
    is allowed until payroll runs (the 7th of the following month); closing
    again sends a superseding export ("v2")."""
    __tablename__ = "attendance_months"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    month = Column(String, nullable=False, unique=True)  # "YYYY-MM"
    status = Column(String, nullable=False, default="open")  # open | closed
    export_version = Column(Integer, nullable=False, default=0)
    snapshot = Column(JSONB, nullable=True)  # per-user payroll numbers at close
    # Post-close corrections (shadow recompute): [{user_id, day, from, to,
    # delta_days, note}] — next month's export carries them as adjustments.
    carried = Column(JSONB, nullable=True)
    closed_by = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    closed_at = Column(DateTime(timezone=True), nullable=True)
    reopened_by = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    reopened_at = Column(DateTime(timezone=True), nullable=True)
    reopen_reason = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
