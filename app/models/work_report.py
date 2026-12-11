"""Monthly work reports — one per employee per month, built from four modules.

Nobody types a report. The generator (services/work_reports.py) reads what the
employee already recorded in Timesheets, Requirements (JDs and submissions),
Deployments and the AI Screener, and freezes it here as a snapshot. The
employee reviews it and submits; an approver approves or sends it back.

Why a snapshot (`data`) and not a live view: an approved report is a record of
what was signed off. A timesheet edited in March must not rewrite what was
approved for February. So the snapshot only changes while the report is with
the employee (generated / rejected); once submitted it is frozen, and after
approval only an explicit, logged reopen can unfreeze it.

Status ladder:
  generated     built from the modules, not yet submitted (the "draft")
  submitted     with the approver for the first time ("pending approval")
  approved      signed off — frozen
  rejected      sent back with feedback; the employee fixes the source
                records, refreshes and resubmits
  resubmitted   with the approver again after a rejection

One row per (user, month) — the unique index is what makes generation
idempotent: the scheduler and a manual Generate both upsert into it.
"""
import uuid

from sqlalchemy import Boolean, Column, Date, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


WORK_REPORT_STATUSES = ("generated", "submitted", "approved", "rejected", "resubmitted")
# Statuses an approver acts on.
AWAITING_STATUSES = ("submitted", "resubmitted")
# Statuses in which the snapshot may be rebuilt from the modules.
REFRESHABLE_STATUSES = ("generated", "rejected")


class MonthlyWorkReport(Base):
    __tablename__ = "monthly_work_reports"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    month = Column(Date, nullable=False)  # first day of the month (IST calendar)
    status = Column(String, nullable=False, default="generated", server_default="generated")

    # The four-module snapshot + derived totals/completeness. Shape is owned
    # by services/work_reports.build_report (schema_version inside).
    data = Column(JSONB, nullable=False, default=dict, server_default="{}")
    # Copied out of `data` so the team list can filter/sort without unpacking it.
    activity_count = Column(Integer, nullable=False, default=0, server_default="0")
    issue_count = Column(Integer, nullable=False, default=0, server_default="0")
    # Generated while the month was still running (partial data).
    partial = Column(Boolean, nullable=False, default=False, server_default="false")

    generated_at = Column(DateTime(timezone=True), nullable=True)
    generated_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)  # null = scheduler
    generation_count = Column(Integer, nullable=False, default=0, server_default="0")

    # The employee's own word on the report: what is missing or wrong.
    employee_note = Column(Text, nullable=True)
    submitted_at = Column(DateTime(timezone=True), nullable=True)
    submitted_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    decided_at = Column(DateTime(timezone=True), nullable=True)
    decided_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    decision_note = Column(Text, nullable=True)  # required on reject

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("monthly_work_reports_user_month_uniq", "user_id", "month", unique=True),
        Index("monthly_work_reports_month_status_idx", "month", "status"),
    )


class MonthlyWorkReportEvent(Base):
    """Append-only trail: generated | refreshed | submitted | resubmitted |
    approved | rejected | reopened. Same idea as timesheet_steps — the report
    row holds the current state, this holds every transition with its time."""
    __tablename__ = "monthly_work_report_events"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    report_id = Column(String, ForeignKey("monthly_work_reports.id", ondelete="CASCADE"), nullable=False)
    event = Column(String, nullable=False)
    actor_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)  # null = scheduler
    note = Column(Text, nullable=True)
    from_status = Column(String, nullable=True)
    to_status = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("monthly_work_report_events_report_idx", "report_id", "created_at"),
    )


# What an employee may file an added activity under.
ACTIVITY_CATEGORIES = ("development", "research", "meetings", "marketing", "documentation",
                       "client_work", "training", "support", "other")


class WorkReportActivity(Base):
    """Work the employee adds to their own month by hand — anything the four
    modules don't capture (a client call, research, a presentation).

    Keyed by (user, month), not by report row, so it can be added all month
    long, before the report exists. Read into the report snapshot as its own
    section and never merged into, or allowed to change, module data.
    Editable only while that month's report is with the employee (no report
    yet, generated, rejected); deletes are soft so the trail survives.
    """
    __tablename__ = "work_report_activities"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    month = Column(Date, nullable=False)           # first day of activity_date's month
    activity_date = Column(Date, nullable=False)
    title = Column(String(200), nullable=False)
    description = Column(Text, nullable=False)
    category = Column(String(40), nullable=False)
    project_name = Column(String(200), nullable=True)
    link_url = Column(String(1000), nullable=True)
    # Optional file: the generic upload flow's S3 key (attachments/…).
    attachment_key = Column(String(500), nullable=True)
    attachment_name = Column(String(300), nullable=True)

    created_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    updated_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("work_report_activities_user_month_idx", "user_id", "month"),
    )
