"""Manager feedback on submitted timesheets — strictly hidden from the
employee who owns the timesheet.

Visibility:
  - Admins: see all rows
  - Line manager (user.manager_id or secondary_manager_id of ts.user_id):
    see only own rows
  - Resource manager (project.resource_manager_id for any project on the
    timesheet): see only own rows
  - The owning employee: 403 (we never confirm or deny existence)
  - Anyone else: 403

Reviewers can edit their own feedback (one row per reviewer per timesheet),
but cannot delete it.
"""
from datetime import datetime, timezone
from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.services.timesheet_emails import week_label
from app.services.notification_text import status_label, fmt_date, fmt_date_range, fmt_time_range, days_label, person, excerpt
from app.auth.jwt import get_current_user
from app.models.timesheet import Timesheet, TimesheetEntry, TimesheetStep
from app.models.timesheet_feedback import TimesheetFeedback
from app.models.user import User
from app.models.project import Project
from app.services.notifications import notify
from app.schemas.timesheet_feedback import (
    TimesheetFeedbackUpsert, TimesheetFeedbackOut, TimesheetFeedbackListResponse,
)


router = APIRouter(tags=["TimesheetFeedback"])


def _eligible_reviewers(db: Session, ts: Timesheet) -> tuple[set[str], set[str]]:
    """Return (line_manager_ids, resource_manager_ids) for this timesheet.

    Line managers: user.manager_id + user.secondary_manager_id.
    Resource managers: unique resource_manager_id from every project on
    the timesheet's entries. Excludes the timesheet owner and any None.
    """
    owner = db.query(User).filter(User.id == ts.user_id).first()
    line = set()
    if owner:
        if owner.manager_id:
            line.add(owner.manager_id)
        if owner.secondary_manager_id:
            line.add(owner.secondary_manager_id)

    project_ids = [
        row[0] for row in db.query(TimesheetEntry.project_id)
        .filter(TimesheetEntry.timesheet_id == ts.id)
        .distinct().all()
    ]
    resource = set()
    if project_ids:
        for rm_id, in db.query(Project.resource_manager_id).filter(
            Project.id.in_(project_ids),
            Project.resource_manager_id.isnot(None),
        ).distinct().all():
            resource.add(rm_id)

    # Owner never reviews their own timesheet.
    line.discard(ts.user_id)
    resource.discard(ts.user_id)
    return line, resource


def _resolve_role(
    db: Session, ts: Timesheet, user_id: str, is_admin: bool,
) -> Optional[str]:
    """Returns 'admin' | 'line_manager' | 'resource_manager' | None.

    None means the caller has no feedback role here (and we should 403 — but
    importantly, only 403 *after* we've also rejected the owner with 403, so
    employees can't tell the difference between 'you're not a reviewer' and
    'no feedback exists')."""
    if is_admin:
        return "admin"
    line, resource = _eligible_reviewers(db, ts)
    if user_id in line:
        return "line_manager"
    if user_id in resource:
        return "resource_manager"
    return None


def _to_out(f: TimesheetFeedback) -> TimesheetFeedbackOut:
    return TimesheetFeedbackOut(
        id=f.id, timesheet_id=f.timesheet_id, reviewer_id=f.reviewer_id,
        reviewer_role=f.reviewer_role, body=f.body,
        created_at=f.created_at, updated_at=f.updated_at,
    )


@router.get(
    "/timesheets/{timesheet_id}/feedback",
    response_model=TimesheetFeedbackListResponse,
)
def list_feedback(
    timesheet_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    ts = db.query(Timesheet).filter(
        Timesheet.id == timesheet_id, Timesheet.deleted_at.is_(None),
    ).first()
    if not ts:
        raise HTTPException(status_code=404, detail="Timesheet not found")

    # The owning employee is silently 403'd — we never even confirm feedback exists.
    if ts.user_id == current["id"] and not current.get("is_admin"):
        raise HTTPException(status_code=403, detail="Forbidden")

    role = _resolve_role(db, ts, current["id"], current.get("is_admin", False))
    if role is None:
        raise HTTPException(status_code=403, detail="Forbidden")

    q = db.query(TimesheetFeedback).filter(
        TimesheetFeedback.timesheet_id == timesheet_id,
        TimesheetFeedback.deleted_at.is_(None),
    )
    if role != "admin":
        # Reviewers see only their own rows.
        q = q.filter(TimesheetFeedback.reviewer_id == current["id"])

    rows = q.order_by(TimesheetFeedback.created_at).all()
    return TimesheetFeedbackListResponse(rows=[_to_out(r) for r in rows])


@router.post(
    "/timesheets/{timesheet_id}/feedback",
    response_model=TimesheetFeedbackOut,
)
def upsert_feedback(
    timesheet_id: str,
    data: TimesheetFeedbackUpsert,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    ts = db.query(Timesheet).filter(
        Timesheet.id == timesheet_id, Timesheet.deleted_at.is_(None),
    ).first()
    if not ts:
        raise HTTPException(status_code=404, detail="Timesheet not found")

    is_admin = bool(current.get("is_admin"))
    if ts.user_id == current["id"] and not is_admin:
        raise HTTPException(status_code=403, detail="Forbidden")

    role = _resolve_role(db, ts, current["id"], is_admin)
    if role is None or role == "admin":
        # Admins can read but don't post on behalf of a specific reviewer.
        # If you want admins to be able to leave their own admin-flagged
        # feedback, we'd add a third reviewer_role. For now, only L1/L2 post.
        raise HTTPException(status_code=403, detail="Not a reviewer for this timesheet")

    existing = db.query(TimesheetFeedback).filter(
        TimesheetFeedback.timesheet_id == timesheet_id,
        TimesheetFeedback.reviewer_id == current["id"],
        TimesheetFeedback.deleted_at.is_(None),
    ).first()

    if existing:
        before = existing.body
        existing.body = data.body
        # role can change if the user's manager/RM relationship changed since
        # they last posted; refresh to today's role so display stays accurate.
        existing.reviewer_role = role
        if before != data.body:
            # Content goes in the snapshot; these steps are hidden from the
            # timesheet's owner (feedback is private from its subject).
            db.add(TimesheetStep(
                timesheet_id=timesheet_id, step="feedback_edited", actor_id=current["id"],
                snapshot={"before": before, "after": data.body, "reviewer_role": role},
            ))
        db.commit()
        db.refresh(existing)
        return _to_out(existing)

    row = TimesheetFeedback(
        timesheet_id=timesheet_id,
        reviewer_id=current["id"],
        reviewer_role=role,
        body=data.body,
    )
    db.add(row)
    db.add(TimesheetStep(
        timesheet_id=timesheet_id, step="feedback_added", actor_id=current["id"],
        snapshot={"after": data.body, "reviewer_role": role},
    ))
    db.commit()
    db.refresh(row)

    # Tell the OTHER reviewers (not the employee) that new feedback exists.
    # Each reviewer sees only their own row, but the in-app ping lets them
    # know there's activity worth checking on the timesheet.
    line, resource = _eligible_reviewers(db, ts)
    watchers = (line | resource) - {current["id"]}
    employee_name = db.query(User.name).filter(User.id == ts.user_id).scalar() or "an employee"
    if watchers:
        notify(
            db, user_ids=list(watchers), actor_id=current["id"],
            kind="timesheet_feedback_added",
            title=f"New feedback on {employee_name}'s timesheet",
            body=f"{week_label(ts.period_start)} · from {person(current.get('name'))}",
            email_context={"employee_name": employee_name, "week": week_label(ts.period_start),
                           "actor_name": person(current.get("name"))},
            entity_type="timesheet", entity_id=ts.id,
            # No email — we already emailed everyone at submission.
            also_email=False,
        )

    return _to_out(row)


@router.patch(
    "/timesheet-feedback/{feedback_id}",
    response_model=TimesheetFeedbackOut,
)
def edit_feedback(
    feedback_id: str,
    data: TimesheetFeedbackUpsert,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    row = db.query(TimesheetFeedback).filter(
        TimesheetFeedback.id == feedback_id,
        TimesheetFeedback.deleted_at.is_(None),
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail="Feedback not found")
    if row.reviewer_id != current["id"]:
        raise HTTPException(status_code=403, detail="Can only edit your own feedback")
    if row.body != data.body:
        db.add(TimesheetStep(
            timesheet_id=row.timesheet_id, step="feedback_edited", actor_id=current["id"],
            snapshot={"before": row.body, "after": data.body, "reviewer_role": row.reviewer_role},
        ))
    row.body = data.body
    db.commit()
    db.refresh(row)
    return _to_out(row)
