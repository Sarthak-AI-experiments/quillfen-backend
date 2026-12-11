"""Unified approvals feed for the RM Approvals tab.

Aggregates the *pending* items the current user can act on across leave and
timesheets into one list. Decisions are NOT made here — the frontend dispatches
approve/reject to the existing `/leave-requests/{id}/decide` and
`/timesheets/{id}/decide` endpoints so all the existing workflow logic
(L1/L2 steps, audit trail, notifications) is reused unchanged.
"""
from datetime import datetime
from typing import List, Optional
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.auth.jwt import get_current_user
from app.models.leave import LeaveRequest, LeaveType
from app.models.timesheet import Timesheet
from app.models.user import User

router = APIRouter(prefix="/approvals", tags=["Approvals"])


class ApprovalItem(BaseModel):
    kind: str                 # "leave" | "timesheet"
    id: str
    who: Optional[str] = None
    title: str
    detail: str
    step: Optional[str] = None
    created_at: Optional[datetime] = None
    # timesheet rows only: 7 mini-cells for the inbox preview (day credit + whether a note was written)
    days: Optional[list] = None
    # leave rows: the applicant's reason; timesheet rows: day credits and notes in the week
    note: Optional[str] = None
    total_days: Optional[float] = None
    notes: Optional[int] = None


class ApprovalsOut(BaseModel):
    items: List[ApprovalItem]
    leave_count: int
    timesheet_count: int


def _fmt(d) -> str:
    return d.strftime("%d %b %Y") if d else "—"


@router.get("", response_model=ApprovalsOut)
def list_approvals(db: Session = Depends(get_db), current: dict = Depends(get_current_user)):
    me = current["id"]
    is_admin = bool(current.get("is_admin"))

    pending_leave = (
        db.query(LeaveRequest)
        .filter(LeaveRequest.status == "pending", LeaveRequest.deleted_at.is_(None))
        .all()
    )
    pending_ts = db.query(Timesheet).filter(Timesheet.status == "submitted")
    if not is_admin:
        pending_ts = pending_ts.filter(Timesheet.approver_id == me)
    pending_ts = pending_ts.all()

    # Preload users + leave types in bulk.
    uids = {r.user_id for r in pending_leave} | {t.user_id for t in pending_ts}
    users = {u.id: u for u in db.query(User).filter(User.id.in_(uids)).all()} if uids else {}
    types = {t.id: t for t in db.query(LeaveType).all()}

    items: List[ApprovalItem] = []

    for r in pending_leave:
        applicant = users.get(r.user_id)
        can_act = is_admin
        if not can_act:
            if r.current_step == "l1":
                can_act = me == r.l1_approver_id or (
                    applicant is not None and me in (applicant.manager_id, applicant.secondary_manager_id)
                )
        if not can_act:
            continue
        lt = types.get(r.leave_type_id)
        items.append(ApprovalItem(
            kind="leave", id=r.id, who=applicant.name if applicant else None,
            title=f"{lt.name if lt else 'Leave'} · {applicant.name if applicant else 'Unknown'}",
            detail=f"{_fmt(r.start_date)} – {_fmt(r.end_date)} · {r.total_days} day(s)",
            step=r.current_step, created_at=r.created_at, note=(r.note or None), total_days=float(r.total_days or 0),
        ))

    leave_count = len(items)

    # One query for every pending week's entries — the inbox preview strip.
    from datetime import timedelta
    from app.models.timesheet import TimesheetEntry
    ts_ids = [t.id for t in pending_ts]
    day_agg: dict = {}
    if ts_ids:
        for e in db.query(TimesheetEntry).filter(TimesheetEntry.timesheet_id.in_(ts_ids)).all():
            key = (e.timesheet_id, e.date)
            agg = day_agg.setdefault(key, {"hours": 0.0, "noted": False, "day_type": None})
            agg["hours"] += float(e.hours or 0)
            agg["noted"] = agg["noted"] or bool((e.note or "").strip())
            if e.day_type in ("full", "half"):
                agg["day_type"] = e.day_type

    for t in pending_ts:
        u = users.get(t.user_id)
        days = []
        for i in range(7):
            d = t.period_start + timedelta(days=i)
            agg = day_agg.get((t.id, d), {"hours": 0.0, "noted": False, "day_type": None})
            days.append({
                "date": d.isoformat(),
                "weekday": d.strftime("%a"),
                "hours": round(agg["hours"], 2),
                "noted": agg["noted"],
                "day_type": agg["day_type"],
            })
        notes_n = sum(1 for x in days if x["noted"])
        items.append(ApprovalItem(
            kind="timesheet", id=t.id, who=u.name if u else None,
            title=f"Timesheet · {u.name if u else 'Unknown'}",
            detail=f"{_fmt(t.period_start)} – {_fmt(t.period_end)} · {round(t.total_days or 0, 1):g} days · {notes_n} notes",
            step=None, created_at=t.submitted_at or t.created_at,
            days=days, total_days=float(t.total_days or 0), notes=notes_n,
        ))

    items.sort(key=lambda x: (x.created_at or datetime.min), reverse=True)
    return ApprovalsOut(items=items, leave_count=leave_count, timesheet_count=len(pending_ts))
