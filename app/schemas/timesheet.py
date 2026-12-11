from pydantic import BaseModel, Field, model_validator
from typing import Optional, List, Dict, Any, Literal
from datetime import date, datetime


TimesheetStatus = Literal["draft", "submitted", "returned", "approved", "rejected"]


class EntryUpsert(BaseModel):
    """One cell in the grid. Hours = 0 deletes the entry on save."""
    project_id: str
    date: date
    hours: float = Field(ge=0, le=24, default=0)
    # Day state: "full" | "half". When present, hours are derived (8/4 split
    # across the day's entries) and the incoming number is ignored.
    day_type: Optional[str] = None
    note: Optional[str] = None
    billable: Optional[bool] = None
    custom_fields: Optional[Dict[str, Any]] = None


class TimesheetEntryOut(BaseModel):
    id: str
    timesheet_id: str
    project_id: str
    date: date
    hours: float
    day_type: Optional[str] = None
    note: Optional[str] = None
    billable: bool
    custom_fields: Dict[str, Any] = {}
    # When the note was first written / last touched — lets the UI say
    # "written 3 days later" instead of pretending every note is same-day.
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class TimesheetSave(BaseModel):
    """Bulk-save the grid. Server upserts entries; missing rows are left alone,
    rows with hours == 0 are deleted."""
    period_start: date
    entries: List[EntryUpsert]
    custom_fields: Optional[Dict[str, Any]] = None
    user_id: Optional[str] = None  # admin/manager filing on behalf

    @model_validator(mode="after")
    def _period_is_monday(self) -> "TimesheetSave":
        if self.period_start.weekday() != 0:
            raise ValueError("period_start must be a Monday")
        # No two entries on same (project, date) — collapse client-side.
        seen = set()
        for e in self.entries:
            key = (e.project_id, e.date)
            if key in seen:
                raise ValueError(f"Duplicate entry for project {e.project_id} on {e.date.isoformat()}")
            seen.add(key)
            if e.date < self.period_start or (e.date - self.period_start).days > 6:
                raise ValueError(f"Entry date {e.date.isoformat()} outside week starting {self.period_start.isoformat()}")
        return self


class TimesheetOut(BaseModel):
    id: str
    user_id: str
    period_start: date
    period_end: date
    status: str
    submitted_at: Optional[datetime] = None
    approver_id: Optional[str] = None
    decided_at: Optional[datetime] = None
    total_hours: float
    total_days: float = 0
    # Holiday-adjusted expectation for the week (40 minus 8h per org holiday).
    # Only the /list endpoint computes it; elsewhere it defaults to 40.
    expected_hours: float = 40.0
    locked: bool
    custom_fields: Dict[str, Any] = {}
    entries: List[TimesheetEntryOut] = []
    created_at: datetime
    updated_at: datetime


class TimesheetListRequest(BaseModel):
    user_id: Optional[str] = None        # "me" -> self
    approver_id: Optional[str] = None    # "me" -> pending on me
    status: Optional[List[TimesheetStatus]] = None
    period_start: Optional[date] = None
    period_end: Optional[date] = None
    team: bool = False                   # manager: my reports
    limit: int = 100
    offset: int = 0


class TimesheetDecision(BaseModel):
    action: Literal["approve", "reject", "return"]
    note: Optional[str] = None


class TimesheetBulkDecision(BaseModel):
    timesheet_ids: List[str]
    action: Literal["approve", "reject", "return"]
    note: Optional[str] = None


class TimesheetStepOut(BaseModel):
    id: str
    timesheet_id: str
    step: str
    actor_id: Optional[str] = None
    note: Optional[str] = None
    diff: Dict[str, Any] = {}
    snapshot: Optional[Dict[str, Any]] = None
    created_at: datetime


class TimesheetHistoryStepOut(TimesheetStepOut):
    """A step joined with its week + actor name — the cross-week history feed."""
    period_start: date
    actor_name: Optional[str] = None


class TimesheetAuditStepOut(TimesheetHistoryStepOut):
    """Audit feed row: adds whose timesheet the step belongs to."""
    user_id: str
    user_name: Optional[str] = None


class TimesheetAuditRequest(BaseModel):
    user_id: Optional[str] = None
    steps: Optional[List[str]] = None
    date_from: Optional[date] = None
    date_to: Optional[date] = None
    limit: int = 100
    offset: int = 0


class TimesheetAuditStatsRow(BaseModel):
    """Per-person note hygiene over a window: how promptly the diary is kept."""
    user_id: str
    user_name: Optional[str] = None
    notes: int = 0
    same_day_pct: float = 0.0   # lag ≤ 1 working day
    median_lag: float = 0.0     # working days, first write vs day described
    late: int = 0               # 3–7 working days
    backdated: int = 0          # > 7 working days


class TimesheetUnlockRequest(BaseModel):
    note: str = Field(min_length=3, max_length=500)
