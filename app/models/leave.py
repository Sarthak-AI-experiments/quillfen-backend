"""Attendance & Leave Management models.

Covers:
  - LeaveType: admin-defined leave categories with default policy.
  - LeaveBalance: per-user × type × year quota / used / pending.
  - LeaveRequest: an applied leave / WFH; carries attachments.
  - LeaveRequestStep: one row per workflow step (apply, L1, L2 …) — append-only audit + notes + custom_fields.
  - Holiday: org calendar.

All custom-field values stored as JSONB so admins may add/remove fields per step
without breaking historical rows.
"""
import uuid
from sqlalchemy import Column, String, Text, DateTime, ForeignKey, Index, Integer, Float, Boolean, Date
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


class LeaveType(Base):
    __tablename__ = "leave_types"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    code = Column(String, nullable=False, unique=True)         # e.g. CL, SL, PL, WFH, COMP_OFF
    name = Column(String, nullable=False)
    color = Column(String, nullable=True)                       # hex for UI pill
    paid = Column(Boolean, nullable=False, default=True)
    kind = Column(String, nullable=False, default="leave")      # leave | wfh | comp_off
    default_annual_quota = Column(Float, nullable=False, default=0)
    accrual = Column(String, nullable=False, default="upfront") # upfront | monthly | quarterly | yearly
    carry_forward_cap = Column(Float, nullable=False, default=0)
    encashable = Column(Boolean, nullable=False, default=False)
    allow_half_day = Column(Boolean, nullable=False, default=True)
    allow_negative = Column(Boolean, nullable=False, default=False)
    allow_backdate = Column(Boolean, nullable=False, default=False)  # e.g. sick leave can be applied retroactively
    requires_attachment_after_days = Column(Float, nullable=True)  # e.g. SL > 2 days needs medical cert
    min_days = Column(Float, nullable=True)
    max_days = Column(Float, nullable=True)
    notice_days = Column(Integer, nullable=True)
    gender_restriction = Column(String, nullable=True)          # null|male|female|other
    profile_restriction = Column(String, nullable=True)         # comma list of allowed profile names
    active = Column(Boolean, nullable=False, default=True)
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("leave_types_code_idx", "code"),
        Index("leave_types_kind_idx", "kind"),
    )


class LeaveBalance(Base):
    """Per user × leave_type × year balance."""
    __tablename__ = "leave_balances"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    leave_type_id = Column(String, ForeignKey("leave_types.id", ondelete="CASCADE"), nullable=False)
    year = Column(Integer, nullable=False)
    entitled = Column(Float, nullable=False, default=0)   # quota for the year (override of default)
    used = Column(Float, nullable=False, default=0)       # approved consumption
    pending = Column(Float, nullable=False, default=0)    # in-flight requests
    carried_forward = Column(Float, nullable=False, default=0)
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("leave_balances_user_type_year_idx", "user_id", "leave_type_id", "year", unique=True),
    )


class LeaveLedgerEntry(Base):
    """Balances as events, not a number (Phase 2). Every grant and consumption
    is a row; balance = sum. This is what makes a Zoho-style statement
    producible and disputes answerable. For monthly-accrual paid leave types
    the ledger is AUTHORITATIVE — LeaveBalance is kept in sync as a cache.

    kinds: accrual (+), consumption (−), adjustment (±, HR/opening),
    reversal (+, cancellation or exit-month claw-back), encashment (−, Dec
    close → January payout, Phase 3)."""
    __tablename__ = "leave_ledger"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    leave_type_id = Column(String, ForeignKey("leave_types.id", ondelete="CASCADE"), nullable=False)
    year = Column(Integer, nullable=False)
    kind = Column(String, nullable=False)
    days = Column(Float, nullable=False)          # signed
    note = Column(Text, nullable=True)            # the human trail, verbatim in statements
    request_id = Column(String, ForeignKey("leave_requests.id", ondelete="SET NULL"), nullable=True)
    actor_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    entry_date = Column(Date, nullable=False)
    # idempotency for job-written rows (accrual: "accrual:{uid}:{type}:{YYYY-MM}")
    dedupe_key = Column(String, nullable=True, unique=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("leave_ledger_user_type_year_idx", "user_id", "leave_type_id", "year"),
    )


class LeaveRequest(Base):
    __tablename__ = "leave_requests"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    leave_type_id = Column(String, ForeignKey("leave_types.id", ondelete="RESTRICT"), nullable=False)

    start_date = Column(Date, nullable=False)
    end_date = Column(Date, nullable=False)
    half_day = Column(Boolean, nullable=False, default=False)
    half_day_slot = Column(String, nullable=True)         # first | second
    total_days = Column(Float, nullable=False, default=0)
    # Sandwich-aware counting (Phase 2): weekends/holidays bracketed by
    # full-day leave on both ends count. sandwich_days ⊆ total_days;
    # lop_days = the part of total_days beyond the available balance at
    # approval (warn-don't-block: excess classifies unpaid, never rejects).
    sandwich_days = Column(Float, nullable=False, default=0)
    lop_days = Column(Float, nullable=False, default=0)
    day_breakdown = Column(JSONB, nullable=True)  # [{days:[iso..], with_request: id|null}] # computed at apply time

    note = Column(Text, nullable=True)
    attachments = Column(JSONB, nullable=False, default=list, server_default="[]")  # [{s3_key, filename, content_type, size}]

    # Workflow state
    status = Column(String, nullable=False, default="pending")  # pending | approved | rejected | cancelled | withdrawn
    current_step = Column(String, nullable=False, default="l1") # l1 | done (single-step since 2026-08-30)
    l1_approver_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    # Comp-off — if this request consumes a comp-off credit

    custom_fields = Column(JSONB, nullable=False, default=dict, server_default="{}")

    deleted_at = Column(DateTime(timezone=True), nullable=True)
    decided_at = Column(DateTime(timezone=True), nullable=True)
    last_reminder_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("leave_requests_user_idx", "user_id"),
        Index("leave_requests_type_idx", "leave_type_id"),
        Index("leave_requests_status_idx", "status"),
        Index("leave_requests_dates_idx", "start_date", "end_date"),
        Index("leave_requests_l1_idx", "l1_approver_id"),
        Index("leave_requests_custom_fields_gin_idx", "custom_fields", postgresql_using="gin"),
    )


class LeaveRequestStep(Base):
    """Append-only step / event on a leave request.

    `step` values: applied | l1_approved | l1_rejected | l2_approved | l2_rejected
                   | note_added | clarification_requested | reply | cancelled | withdrawn
    """
    __tablename__ = "leave_request_steps"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    request_id = Column(String, ForeignKey("leave_requests.id", ondelete="CASCADE"), nullable=False)
    step = Column(String, nullable=False)
    actor_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    note = Column(Text, nullable=True)
    custom_fields = Column(JSONB, nullable=False, default=dict, server_default="{}")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("leave_request_steps_req_idx", "request_id"),
        Index("leave_request_steps_step_idx", "step"),
    )


class Holiday(Base):
    __tablename__ = "holidays"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String, nullable=False)
    date = Column(Date, nullable=False)
    optional = Column(Boolean, nullable=False, default=False)
    location = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("holidays_date_idx", "date"),
        Index("holidays_date_location_uniq", "date", "location", unique=True),
    )


