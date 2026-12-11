from pydantic import BaseModel, Field, model_validator
from typing import Optional, List, Dict, Any, Literal
from datetime import datetime, date


LeaveKind = Literal["leave", "wfh", "comp_off"]
LeaveAccrual = Literal["upfront", "monthly", "quarterly", "yearly"]
LeaveStatus = Literal["pending", "approved", "rejected", "cancelled", "withdrawn"]
WorkflowStep = Literal["l1", "done"]


# ─── LeaveType ────────────────────────────────────────────────────────────
class LeaveTypeBase(BaseModel):
    code: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=120)
    color: Optional[str] = None
    paid: bool = True
    kind: LeaveKind = "leave"
    default_annual_quota: float = 0
    accrual: LeaveAccrual = "upfront"
    carry_forward_cap: float = 0
    encashable: bool = False
    allow_half_day: bool = True
    allow_negative: bool = False
    allow_backdate: bool = False
    requires_attachment_after_days: Optional[float] = None
    min_days: Optional[float] = None
    max_days: Optional[float] = None
    notice_days: Optional[int] = None
    gender_restriction: Optional[str] = None
    profile_restriction: Optional[str] = None
    active: bool = True


class LeaveTypeCreate(LeaveTypeBase):
    pass


class LeaveTypeUpdate(BaseModel):
    name: Optional[str] = None
    color: Optional[str] = None
    paid: Optional[bool] = None
    kind: Optional[LeaveKind] = None
    default_annual_quota: Optional[float] = None
    accrual: Optional[LeaveAccrual] = None
    carry_forward_cap: Optional[float] = None
    encashable: Optional[bool] = None
    allow_half_day: Optional[bool] = None
    allow_negative: Optional[bool] = None
    allow_backdate: Optional[bool] = None
    requires_attachment_after_days: Optional[float] = None
    min_days: Optional[float] = None
    max_days: Optional[float] = None
    notice_days: Optional[int] = None
    gender_restriction: Optional[str] = None
    profile_restriction: Optional[str] = None
    active: Optional[bool] = None


class LeaveTypeOut(LeaveTypeBase):
    id: str
    created_at: datetime
    updated_at: datetime


# ─── LeaveBalance ─────────────────────────────────────────────────────────
class LeaveBalanceOut(BaseModel):
    id: str
    user_id: str
    leave_type_id: str
    year: int
    entitled: float
    used: float
    pending: float
    carried_forward: float
    available: float  # computed
    notes: Optional[str] = None


class LeaveBalanceUpsert(BaseModel):
    user_id: str
    leave_type_id: str
    year: int
    entitled: Optional[float] = None
    carried_forward: Optional[float] = None
    notes: Optional[str] = None


# ─── LeaveRequest ─────────────────────────────────────────────────────────
class Attachment(BaseModel):
    s3_key: str
    filename: str
    content_type: Optional[str] = None
    size: Optional[int] = None


MAX_ATTACHMENTS_PER_REQUEST = 5


class LeaveRequestCreate(BaseModel):
    leave_type_id: str
    start_date: date
    end_date: date
    half_day: bool = False
    half_day_slot: Optional[Literal["first", "second"]] = None
    note: Optional[str] = None
    attachments: List[Attachment] = Field(default_factory=list, max_length=MAX_ATTACHMENTS_PER_REQUEST)
    custom_fields: Optional[Dict[str, Any]] = None
    user_id: Optional[str] = None  # admin can apply on behalf

    @model_validator(mode="after")
    def _sanity(self) -> "LeaveRequestCreate":
        if self.end_date < self.start_date:
            raise ValueError("end_date must be on or after start_date")
        if self.half_day:
            if self.start_date != self.end_date:
                raise ValueError("Half-day requests must be a single date")
            if not self.half_day_slot:
                raise ValueError("half_day_slot ('first' or 'second') is required when half_day is true")
        else:
            if self.half_day_slot:
                raise ValueError("half_day_slot is only valid when half_day is true")
        return self


class LeaveRequestOut(BaseModel):
    id: str
    user_id: str
    user_name: Optional[str] = None  # employee the leave is for
    leave_type_id: str
    start_date: date
    end_date: date
    half_day: bool
    half_day_slot: Optional[str] = None
    total_days: float
    sandwich_days: float = 0
    lop_days: float = 0
    day_breakdown: Optional[List[Dict[str, Any]]] = None
    note: Optional[str] = None
    attachments: List[Attachment] = []
    status: str
    current_step: str
    l1_approver_id: Optional[str] = None
    custom_fields: Dict[str, Any] = {}
    decided_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


class LeaveRequestEdit(BaseModel):
    """Editable fields on a still-pending leave request. Workflow state cannot
    be modified here — only descriptive fields. Each save writes a diff'd
    `edited` step to the audit trail."""
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    note: Optional[str] = None
    attachments: Optional[List[Attachment]] = None
    custom_fields: Optional[Dict[str, Any]] = None
    edit_note: Optional[str] = None


class LeaveDecision(BaseModel):
    """Approver decision payload."""
    action: Literal["approve", "reject", "request_clarification", "add_note"]
    note: Optional[str] = None
    custom_fields: Optional[Dict[str, Any]] = None


class LeaveBulkDecision(BaseModel):
    request_ids: List[str]
    action: Literal["approve", "reject"]
    note: Optional[str] = None


class LeaveRequestListRequest(BaseModel):
    user_id: Optional[str] = None      # "me" = self
    approver_id: Optional[str] = None  # "me" = pending on me
    status: Optional[List[LeaveStatus]] = None
    leave_type_id: Optional[str] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    team: bool = False                 # manager view: my reports
    # Role-scoped view: filter to exactly what the caller's `leaves:view` scope
    # permits — own (Member), own + direct reports (Manager/team scope), or
    # everyone (admin/HR with scope 'all'). Used by the "Approved" leaves tab.
    scoped: bool = False
    limit: int = 100
    offset: int = 0


class LeaveRequestStepOut(BaseModel):
    id: str
    request_id: str
    step: str
    actor_id: Optional[str] = None
    actor_name: Optional[str] = None  # who performed this step (e.g. the L1 approver)
    note: Optional[str] = None
    custom_fields: Dict[str, Any] = {}
    created_at: datetime


# ─── Holiday ──────────────────────────────────────────────────────────────
class HolidayBase(BaseModel):
    name: str
    date: date
    optional: bool = False
    location: Optional[str] = None


class HolidayCreate(HolidayBase):
    pass


class HolidayUpdate(BaseModel):
    name: Optional[str] = None
    date: Optional[date] = None
    optional: Optional[bool] = None
    location: Optional[str] = None


class HolidayOut(HolidayBase):
    id: str
    created_at: datetime


# ─── CompOff ──────────────────────────────────────────────────────────────
class CompOffCreate(BaseModel):
    user_id: str
    earned_for_date: date
    days: float = 1
    expires_on: Optional[date] = None
    note: Optional[str] = None


class CompOffOut(BaseModel):
    id: str
    user_id: str
    earned_for_date: date
    days: float
    expires_on: Optional[date] = None
    consumed: bool
    note: Optional[str] = None
    approved_by_id: Optional[str] = None
    approved_at: Optional[datetime] = None
    created_at: datetime


# ─── CSV import ───────────────────────────────────────────────────────────
class CsvBalanceRow(BaseModel):
    user_email: str
    leave_type_code: str
    year: int
    entitled: float
    carried_forward: float = 0


CSV_IMPORT_MAX_ROWS = 5000


class CsvImportRequest(BaseModel):
    rows: List[CsvBalanceRow] = Field(..., max_length=CSV_IMPORT_MAX_ROWS)


class CsvImportResult(BaseModel):
    imported: int
    skipped: int
    errors: List[str] = []


# ─── Team overview ────────────────────────────────────────────────────────
class TeamMemberOverview(BaseModel):
    user_id: str
    user_name: str
    user_email: str
    on_leave_today: bool
    upcoming_leaves: int
    pending_requests: int
    balances: List[LeaveBalanceOut] = []
