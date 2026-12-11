"""Derived attendance endpoints (Phase 1: read-only).

Gated on the `leaves` module — the same grants that already govern the leave
pages — so nobody needs a permission-set change to see their own strip or, at
team scope, the HR month grid. (The declared-but-unused `attendance`
permission module stays unclaimed until overrides land in Phase 3, which is a
real write and may deserve its own grant.)
"""
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from pydantic import BaseModel

from app.auth.permissions import require
from app.database import get_db
from app.models.attendance import AttendanceDay
from app.services.attendance import month_grid, my_month

router = APIRouter(prefix="/attendance-days", tags=["Attendance"])


def _parse_month(month: Optional[str]) -> date:
    if not month:
        return date.today().replace(day=1)
    try:
        return datetime.strptime(month, "%Y-%m").date().replace(day=1)
    except ValueError:
        raise HTTPException(status_code=400, detail="month must be YYYY-MM")


@router.get("/grid")
def get_grid(
    month: Optional[str] = None,
    scope: Optional[str] = None,  # "reports" scopes to my direct/secondary reports
    db: Session = Depends(get_db),
    current: dict = Depends(require("leaves", "view", min_scope="team")),
):
    only = None
    if scope == "reports":
        from sqlalchemy import or_

        from app.models.user import User
        only = {
            u[0] for u in db.query(User.id).filter(
                User.active.is_(True),
                or_(User.manager_id == current["id"],
                    User.secondary_manager_id == current["id"]),
            ).all()
        }
    return month_grid(db, _parse_month(month), only_user_ids=only)


@router.get("/me")
def get_my_month(
    month: Optional[str] = None,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leaves", "view")),
):
    return my_month(db, current["id"], _parse_month(month))


class OverrideIn(BaseModel):
    user_id: str
    day: date
    end_day: Optional[date] = None  # inclusive; applies to working days only
    status: str  # present | half_day | leave_paid | leave_unpaid | absent
    reason: str


@router.patch("/override")
def override_day(
    data: OverrideIn,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leaves", "edit", min_scope="team")),
):
    """HR override with a reason — the logged exception, never the job.
    Refused once the month is closed (re-open first)."""
    from app.services.attendance_close import month_state
    if not data.reason.strip():
        raise HTTPException(status_code=400, detail="A reason is required")
    if data.status not in ("present", "half_day", "leave_paid", "leave_unpaid", "absent"):
        raise HTTPException(status_code=400, detail="Invalid status")
    end_day = data.end_day or data.day
    if end_day < data.day:
        raise HTTPException(status_code=400, detail="end_day before day")
    if (end_day - data.day).days > 31:
        raise HTTPException(status_code=400, detail="Range too large — one month at most")
    from app.services.attendance import _holiday_days
    hols = _holiday_days(db, data.day, end_day)
    changed = []
    d = data.day
    while d <= end_day:
        # working days only — weekends/holidays keep their calendar verdicts
        if d.weekday() < 5 and d not in hols:
            state = month_state(db, d.strftime("%Y-%m"))
            if state and state.status == "closed":
                raise HTTPException(status_code=409, detail=f"{d.strftime('%B %Y')} is closed — re-open it to change verdicts")
            row = db.query(AttendanceDay).filter(
                AttendanceDay.user_id == data.user_id, AttendanceDay.day == d,
            ).first()
            if not row:
                row = AttendanceDay(user_id=data.user_id, day=d, status=data.status)
                db.add(row)
            row.status = data.status
            row.decided_by = "override"
            row.provisional = False
            row.override_reason = data.reason.strip()
            row.override_by = current["id"]
            changed.append(d.isoformat())
        d += timedelta(days=1)
    db.commit()
    return {"ok": True, "days": changed, "status": data.status}


class CloseIn(BaseModel):
    month: str  # YYYY-MM


@router.post("/close")
def close(
    data: CloseIn,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leaves", "edit", min_scope="team")),
):
    from app.services.attendance_close import close_month
    try:
        return close_month(db, data.month, current["id"])
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))


class ReopenIn(BaseModel):
    month: str
    reason: str


@router.post("/reopen")
def reopen(
    data: ReopenIn,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leaves", "edit", min_scope="team")),
):
    from app.services.attendance_close import reopen_month
    try:
        return reopen_month(db, data.month, current["id"], data.reason)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))


@router.get("/close-state")
def close_state(
    month: Optional[str] = None,
    db: Session = Depends(get_db),
    _: dict = Depends(require("leaves", "view", min_scope="team")),
):
    from app.services.attendance_close import month_state
    m = _parse_month(month).strftime("%Y-%m")
    state = month_state(db, m)
    if not state:
        return {"month": m, "status": "open", "export_version": 0}
    return {
        "month": m, "status": state.status,
        "export_version": state.export_version,
        "closed_at": state.closed_at.isoformat() if state.closed_at else None,
        "reopened_at": state.reopened_at.isoformat() if state.reopened_at else None,
        "reopen_reason": state.reopen_reason,
    }


@router.get("/export")
def export_csv(
    month: str,
    db: Session = Depends(get_db),
    _: dict = Depends(require("leaves", "view", min_scope="team")),
):
    """The payroll CSV — from the frozen snapshot once closed."""
    from fastapi.responses import PlainTextResponse
    from app.services.attendance_close import month_state, _csv_body
    state = month_state(db, month)
    if not state or state.status != "closed" or not state.snapshot:
        raise HTTPException(status_code=409, detail="Month is not closed yet")
    return PlainTextResponse(
        _csv_body(state.snapshot), media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="attendance-{month}.csv"'},
    )


@router.get("/day-detail")
def day_detail(
    user_id: str,
    day: date,
    db: Session = Depends(get_db),
    _: dict = Depends(require("leaves", "view", min_scope="team")),
):
    """Everything HR needs to see BEFORE changing a day's state: the day's
    timelogs (per project), any pending leave covering it, and the current
    verdict — evidence above action, review-first."""
    from app.models.leave import LeaveRequest, LeaveType
    from app.models.project import Project
    from app.models.timesheet import Timesheet, TimesheetEntry

    entries = (
        db.query(TimesheetEntry, Project.name)
        .join(Timesheet, TimesheetEntry.timesheet_id == Timesheet.id)
        .outerjoin(Project, TimesheetEntry.project_id == Project.id)
        .filter(
            Timesheet.user_id == user_id,
            Timesheet.deleted_at.is_(None),
            TimesheetEntry.date == day,
        )
        .all()
    )
    pending = (
        db.query(LeaveRequest, LeaveType.name)
        .join(LeaveType, LeaveRequest.leave_type_id == LeaveType.id)
        .filter(
            LeaveRequest.user_id == user_id,
            LeaveRequest.status == "pending",
            LeaveRequest.deleted_at.is_(None),
            LeaveRequest.start_date <= day,
            LeaveRequest.end_date >= day,
        )
        .first()
    )
    row = db.query(AttendanceDay).filter(
        AttendanceDay.user_id == user_id, AttendanceDay.day == day).first()
    return {
        "entries": [
            {"project": pname or "—", "hours": float(e.hours or 0), "note": e.note or ""}
            for e, pname in entries
        ],
        "total_hours": round(sum(float(e.hours or 0) for e, _ in entries), 2),
        "pending_request": {
            "id": pending[0].id,
            "type": pending[1],
            "start_date": pending[0].start_date.isoformat(),
            "end_date": pending[0].end_date.isoformat(),
            "total_days": float(pending[0].total_days),
            "half_day": pending[0].half_day,
            "note": pending[0].note or "",
        } if pending else None,
        "verdict": {
            "status": row.status, "decided_by": row.decided_by,
            "provisional": row.provisional,
            "override_reason": row.override_reason,
        } if row else None,
    }


@router.get("/close-preview")
def close_preview(
    month: str,
    db: Session = Depends(get_db),
    _: dict = Depends(require("leaves", "edit", min_scope="team")),
):
    from app.services.attendance_close import preview_close
    return preview_close(db, month)
