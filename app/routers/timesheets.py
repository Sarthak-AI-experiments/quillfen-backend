from datetime import date, datetime, timezone, timedelta
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from sqlalchemy import or_, and_

from pydantic import BaseModel, Field

from app.database import get_db
from app.auth.jwt import get_current_user, require_admin, require_non_candidate
from app.auth.permissions import require, is_self_scoped
from app.models.user import User
from app.models.project import Project, ProjectMember
from app.models.timesheet import Timesheet, TimesheetEntry, TimesheetStep
from app.models.leave import LeaveRequest, Holiday
from app.schemas.timesheet import (
    TimesheetSave, TimesheetOut, TimesheetEntryOut, TimesheetListRequest,
    TimesheetDecision, TimesheetBulkDecision, TimesheetStepOut, TimesheetHistoryStepOut, TimesheetUnlockRequest, TimesheetAuditStatsRow, TimesheetAuditRequest, TimesheetAuditStepOut,
)
from app.services.timesheet import (
    get_or_create_timesheet, save_entries, submit, decide, reopen, monday_of,
)
from app.services.entity_settings import load_definitions
from app.schemas.custom_fields import validate_partial_custom_fields
from app.services.notifications import notify
from app.services.timesheet_action_tokens import make_action_token
from app.services.timesheet_emails import hours_details, week_label, week_link


def _action_links(timesheet_id: str, actor_ids: list) -> dict:
    """Per-recipient 'decide from this email' links (signed, 7-day tokens)."""
    from app.config import get_settings
    base = get_settings().api_public_url.rstrip("/")
    return {
        uid: ("Approve or return directly from this email",
              f"{base}/api/timesheets/email-action?token={make_action_token(timesheet_id, uid)}")
        for uid in actor_ids if uid
    }


router = APIRouter(prefix="/timesheets", tags=["Timesheets"])


def _is_authorized_ts_approver(db: Session, current_user_id: str, ts: Timesheet) -> bool:
    """Approver assignment stores the primary manager at submit time, but the
    secondary manager is also authorized to decide. Resolve at decision time
    so re-assignments after submission still work."""
    if current_user_id == ts.approver_id:
        return True
    user = db.query(User).filter(User.id == ts.user_id).first()
    if not user:
        return False
    return current_user_id in (user.manager_id, user.secondary_manager_id)


def _week_amount(ts: Timesheet) -> str:
    """'4.5 days' in the day-state era; 'Xg hours' for legacy typed weeks."""
    days = float(ts.total_days or 0)
    if days > 0:
        return f"{days:g} day{'s' if days != 1 else ''}"
    return f"{ts.total_hours:g} hours"


def _entry_out(e: TimesheetEntry) -> TimesheetEntryOut:
    return TimesheetEntryOut(
        id=e.id, timesheet_id=e.timesheet_id, project_id=e.project_id,
        date=e.date, hours=e.hours, day_type=e.day_type, note=e.note, billable=e.billable,
        custom_fields=e.custom_fields or {},
        created_at=e.created_at, updated_at=e.updated_at,
    )


def _ts_out(ts: Timesheet, entries: Optional[List[TimesheetEntry]] = None) -> TimesheetOut:
    es = entries if entries is not None else (ts.entries if hasattr(ts, "entries") and ts.entries else [])
    return TimesheetOut(
        id=ts.id, user_id=ts.user_id, period_start=ts.period_start, period_end=ts.period_end,
        status=ts.status, submitted_at=ts.submitted_at, approver_id=ts.approver_id,
        decided_at=ts.decided_at, total_hours=ts.total_hours, locked=ts.locked,
        custom_fields=ts.custom_fields or {},
        entries=[_entry_out(e) for e in es],
        created_at=ts.created_at, updated_at=ts.updated_at,
    )


def _enforce_view(current: dict, ts: Timesheet, db: Optional[Session] = None) -> None:
    if current["is_admin"]:
        return
    if ts.user_id == current["id"]:
        return
    if ts.approver_id == current["id"]:
        return
    # Either of the assignee's managers may read their timesheets.
    if db is not None:
        u = db.query(User).filter(User.id == ts.user_id).first()
        if u and current["id"] in (u.manager_id, u.secondary_manager_id):
            return
    raise HTTPException(status_code=403, detail="Forbidden")


@router.get("/me", response_model=TimesheetOut)
def my_week(
    period_start: Optional[date] = Query(default=None),
    db: Session = Depends(get_db),
    current: dict = Depends(require("timesheets", "view")),
):
    """Return (and create if missing) my timesheet for the given week.
    Defaults to the current week. Always returns entries inline."""
    ps = monday_of(period_start) if period_start else monday_of(date.today())
    ts = get_or_create_timesheet(db, current["id"], ps)
    entries = db.query(TimesheetEntry).filter(TimesheetEntry.timesheet_id == ts.id).all()
    return _ts_out(ts, entries)


@router.post("/save", response_model=TimesheetOut)
def save(
    body: TimesheetSave,
    db: Session = Depends(get_db),
    current: dict = Depends(require("timesheets", "edit")),
):
    target_user = body.user_id or current["id"]
    if target_user != current["id"] and current["profile_name"] not in ("Administrator", "Manager"):
        raise HTTPException(status_code=403, detail="Cannot save another user's timesheet")
    ts = get_or_create_timesheet(db, target_user, body.period_start)

    # Custom-field partial validation
    cf_to_save = None
    if body.custom_fields is not None:
        defs = load_definitions(db, "timesheet")
        try:
            normalized = validate_partial_custom_fields(defs, body.custom_fields)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        existing = dict(ts.custom_fields or {})
        for def_id, val in normalized.items():
            if val is None:
                existing.pop(def_id, None)
            else:
                existing[def_id] = val
        cf_to_save = existing

    try:
        ts = save_entries(
            db, ts,
            entries_in=[e.model_dump() for e in body.entries],
            actor_id=current["id"],
            custom_fields=cf_to_save,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    entries = db.query(TimesheetEntry).filter(TimesheetEntry.timesheet_id == ts.id).all()
    return _ts_out(ts, entries)


@router.post("/{timesheet_id}/submit", response_model=TimesheetOut)
def submit_ts(timesheet_id: str, db: Session = Depends(get_db), current: dict = Depends(require("timesheets", "edit"))):
    ts = db.query(Timesheet).filter(Timesheet.id == timesheet_id, Timesheet.deleted_at.is_(None)).first()
    if not ts:
        raise HTTPException(status_code=404, detail="Timesheet not found")
    if ts.user_id != current["id"] and not current["is_admin"]:
        raise HTTPException(status_code=403, detail="Forbidden")
    try:
        ts = submit(db, ts, current["id"])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if ts.approver_id:
        employee_u = db.query(User).filter(User.id == ts.user_id).first()
        # Secondary managers carry the same review weight (Satish 2026-09-02):
        # they get the submission email and its approve/return action links too.
        secondary_id = employee_u.secondary_manager_id if employee_u else None
        reviewer_ids = [ts.approver_id]
        if secondary_id and secondary_id not in (ts.approver_id, ts.user_id):
            reviewer_ids.append(secondary_id)
        notify(
            db, user_ids=reviewer_ids, actor_id=current["id"],
            kind="timesheet_pending",
            title=f"Timesheet to review — {week_label(ts.period_start)}",
            body=f"{current['name']} submitted {_week_amount(ts)}.",
            entity_type="timesheet", entity_id=ts.id,
            payload={"period_start": ts.period_start.isoformat()},
            also_email=True,
            party_targets={
                "approver": [ts.approver_id],
                "secondary_manager": [secondary_id] if secondary_id else [],
            },
            email_context={
                "employee_name": current["name"], "actor_name": current["name"],
                "week": week_label(ts.period_start), "total_hours": f"{ts.total_hours:g}", "week_amount": _week_amount(ts),
            },
            email_details=[("Employee", current["name"])] + hours_details(ts),
            email_link_path=f"/admin/timesheets/team?open={ts.id}",
            email_action_links=_action_links(ts.id, reviewer_ids),
        )
    # Feedback request: line manager(s) + per-project resource managers.
    # Both can post (private) feedback that's hidden from the employee.
    from app.routers.timesheet_feedback import _eligible_reviewers
    line, resource = _eligible_reviewers(db, ts)
    excluded = {ts.user_id, ts.approver_id or ""}
    line_ids = list(line - excluded)
    resource_ids = list(resource - excluded - line)
    if line_ids or resource_ids:
        notify(
            db, user_ids=line_ids + resource_ids, actor_id=current["id"],
            kind="timesheet_feedback_request",
            title=f"Feedback requested — {current['name']}'s timesheet, {week_label(ts.period_start)}",
            body="Add your private feedback — it stays hidden from the employee.",
            entity_type="timesheet", entity_id=ts.id,
            payload={"period_start": ts.period_start.isoformat()},
            also_email=True,
            party_targets={"line_manager": line_ids, "resource_managers": resource_ids},
            email_context={
                "employee_name": current["name"], "actor_name": current["name"],
                "week": week_label(ts.period_start), "total_hours": f"{ts.total_hours:g}", "week_amount": _week_amount(ts),
            },
            email_details=[("Employee", current["name"])] + hours_details(ts),
            email_link_path="/admin/timesheets/team",
        )
    entries = db.query(TimesheetEntry).filter(TimesheetEntry.timesheet_id == ts.id).all()
    return _ts_out(ts, entries)


@router.post("/{timesheet_id}/decide", response_model=TimesheetOut)
def decide_ts(
    timesheet_id: str, data: TimesheetDecision,
    db: Session = Depends(get_db),
    current: dict = Depends(require("timesheets", "edit", min_scope="team")),
):
    ts = db.query(Timesheet).filter(Timesheet.id == timesheet_id, Timesheet.deleted_at.is_(None)).first()
    if not ts:
        raise HTTPException(status_code=404, detail="Timesheet not found")
    is_admin = current["is_admin"]
    if not is_admin and not _is_authorized_ts_approver(db, current["id"], ts):
        raise HTTPException(status_code=403, detail="You are not the assigned approver")
    if not is_admin and ts.user_id == current["id"]:
        raise HTTPException(status_code=403, detail="You cannot decide on your own timesheet")
    try:
        ts = decide(db, ts, current["id"], data.action, data.note)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    notify(
        db, user_ids=[ts.user_id], actor_id=current["id"],
        kind=f"timesheet_{ts.status}",
        title=f"Timesheet {ts.status} — {week_label(ts.period_start)}",
        body=data.note,
        entity_type="timesheet", entity_id=ts.id,
        payload={"period_start": ts.period_start.isoformat()},
        also_email=True,
        party_targets={"employee": [ts.user_id]},
        email_context={
            "actor_name": current["name"], "manager_note": data.note or "",
            "week": week_label(ts.period_start), "total_hours": f"{ts.total_hours:g}", "week_amount": _week_amount(ts),
        },
        email_details=hours_details(ts),
        email_note=data.note,
        email_note_label="From your manager",
        email_link_path=week_link(ts.period_start),
    )
    entries = db.query(TimesheetEntry).filter(TimesheetEntry.timesheet_id == ts.id).all()
    return _ts_out(ts, entries)


@router.post("/bulk-decide")
def bulk_decide(
    data: TimesheetBulkDecision,
    db: Session = Depends(get_db),
    current: dict = Depends(require("timesheets", "edit", min_scope="team")),
):
    updated = 0
    skipped: List[str] = []
    skipped_reasons: dict[str, str] = {}
    seen: set[str] = set()

    def _skip(tid: str, reason: str) -> None:
        skipped.append(tid)
        skipped_reasons[tid] = reason

    for tid in data.timesheet_ids:
        if tid in seen:
            continue
        seen.add(tid)
        ts = db.query(Timesheet).filter(Timesheet.id == tid, Timesheet.deleted_at.is_(None)).first()
        if not ts or ts.status != "submitted":
            _skip(tid, "not submitted" if ts else "not found")
            continue
        if not current["is_admin"] and not _is_authorized_ts_approver(db, current["id"], ts):
            _skip(tid, "not your report")
            continue
        if not current["is_admin"] and ts.user_id == current["id"]:
            _skip(tid, "own timesheet")
            continue
        try:
            ts = decide(db, ts, current["id"], data.action, data.note)
            notify(
                db, user_ids=[ts.user_id], actor_id=current["id"],
                kind=f"timesheet_{ts.status}",
                title=f"Timesheet {ts.status} — {week_label(ts.period_start)}",
                body=data.note,
                entity_type="timesheet", entity_id=ts.id,
                payload={"period_start": ts.period_start.isoformat()},
                also_email=True,
                party_targets={"employee": [ts.user_id]},
                email_context={
                    "actor_name": current["name"], "manager_note": data.note or "",
                    "week": week_label(ts.period_start), "total_hours": f"{ts.total_hours:g}", "week_amount": _week_amount(ts),
                },
                email_details=hours_details(ts),
                email_note=data.note,
                email_note_label="From your manager",
                email_link_path=week_link(ts.period_start),
            )
            updated += 1
        except ValueError as e:
            _skip(tid, str(e))
    return {"updated": updated, "skipped": skipped, "skipped_reasons": skipped_reasons}


@router.post("/{timesheet_id}/reopen", response_model=TimesheetOut)
def reopen_ts(
    timesheet_id: str,
    note: Optional[str] = None,
    db: Session = Depends(get_db),
    _: dict = Depends(require_admin),
):
    """Admin-only: unlock an approved/rejected timesheet so it can be edited again."""
    ts = db.query(Timesheet).filter(Timesheet.id == timesheet_id, Timesheet.deleted_at.is_(None)).first()
    if not ts:
        raise HTTPException(status_code=404, detail="Timesheet not found")
    try:
        ts = reopen(db, ts, _["id"], note)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    entries = db.query(TimesheetEntry).filter(TimesheetEntry.timesheet_id == ts.id).all()
    return _ts_out(ts, entries)


@router.post("/list", response_model=List[TimesheetOut])
def list_timesheets(
    body: TimesheetListRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("timesheets", "view")),
):
    q = db.query(Timesheet).filter(Timesheet.deleted_at.is_(None))

    user_id = current["id"] if body.user_id == "me" else body.user_id
    approver_id = current["id"] if body.approver_id == "me" else body.approver_id

    # Self-scoped callers get pinned to their own rows. Scope-based, not a
    # profile-name check, so custom profiles don't fall through unfiltered.
    if not user_id and not approver_id and not body.team and is_self_scoped(db, current["id"], "timesheets"):
        user_id = current["id"]

    if user_id:
        q = q.filter(Timesheet.user_id == user_id)
    if approver_id:
        q = q.filter(Timesheet.approver_id == approver_id, Timesheet.status == "submitted")
    if body.team:
        if current["is_admin"]:
            pass
        else:
            # Team data needs team scope. Being someone's manager in the org
            # chart is not on its own a grant to read their timesheets.
            if is_self_scoped(db, current["id"], "timesheets"):
                raise HTTPException(status_code=403, detail="Missing permission: team view on timesheets")
            report_ids = [
                u.id for u in db.query(User).filter(
                    or_(User.manager_id == current["id"], User.secondary_manager_id == current["id"])
                ).all()
            ]
            if not report_ids:
                return []
            q = q.filter(Timesheet.user_id.in_(report_ids))
    if body.status:
        q = q.filter(Timesheet.status.in_(body.status))
    if body.period_start:
        q = q.filter(Timesheet.period_end >= body.period_start)
    if body.period_end:
        q = q.filter(Timesheet.period_start <= body.period_end)

    rows = q.order_by(Timesheet.period_start.desc()).offset(body.offset).limit(body.limit).all()

    # Holiday-adjusted expectation per week (one query for the whole page),
    # so reviewers don't see everyone flagged SHORT on holiday weeks.
    hdays: list = []
    if rows:
        lo = min(t.period_start for t in rows)
        hi = max(t.period_end for t in rows)
        hdays = [
            h.date for h in db.query(Holiday).filter(
                Holiday.optional.is_(False), Holiday.date >= lo, Holiday.date <= hi,
            ).all()
        ]

    out: List[TimesheetOut] = []
    for ts in rows:
        entries = db.query(TimesheetEntry).filter(TimesheetEntry.timesheet_id == ts.id).all()
        o = _ts_out(ts, entries)
        off = sum(1 for d in hdays if ts.period_start <= d <= ts.period_end and d.weekday() < 5)
        o.expected_hours = max(0.0, 40.0 - 8.0 * off)
        out.append(o)
    return out


@router.get("/my/history", response_model=List[TimesheetHistoryStepOut])
def my_history(
    limit: int = 200, offset: int = 0,
    db: Session = Depends(get_db),
    current: dict = Depends(require("timesheets", "view")),
):
    """Every step across the caller's own weeks, newest first — the employee's
    personal ledger (edits with diffs, submissions, decisions, locks)."""
    rows = (
        db.query(TimesheetStep, Timesheet.period_start)
        .join(Timesheet, Timesheet.id == TimesheetStep.timesheet_id)
        .filter(
            Timesheet.user_id == current["id"], Timesheet.deleted_at.is_(None),
            ~TimesheetStep.step.like("feedback%"),
        )
        .order_by(TimesheetStep.created_at.desc())
        .offset(offset).limit(min(limit, 500))
        .all()
    )
    actor_ids = {s.actor_id for s, _ in rows if s.actor_id}
    names = dict(db.query(User.id, User.name).filter(User.id.in_(list(actor_ids))).all()) if actor_ids else {}
    return [
        TimesheetHistoryStepOut(
            id=s.id, timesheet_id=s.timesheet_id, step=s.step, actor_id=s.actor_id,
            note=s.note, diff=s.diff or {}, snapshot=s.snapshot, created_at=s.created_at,
            period_start=ps, actor_name=names.get(s.actor_id),
        )
        for s, ps in rows
    ]


def _working_days_late(day: date, written) -> int:
    """Working days (Mon–Fri) strictly after `day`, up to the calendar day of
    `written`. Mirrors the frontend helper so both tell the same number."""
    wd = written.date() if isinstance(written, datetime) else written
    if wd is None or wd <= day:
        return 0
    n, d = 0, day + timedelta(days=1)
    while d <= wd:
        if d.weekday() < 5:
            n += 1
        d += timedelta(days=1)
    return n


def _audit_scope_ids(db: Session, current: dict) -> Optional[List[str]]:
    """None = unrestricted (admin); otherwise the caller + their reports."""
    if current["is_admin"]:
        return None
    ids = [
        u.id for u in db.query(User.id).filter(
            or_(User.manager_id == current["id"], User.secondary_manager_id == current["id"])
        ).all()
    ]
    return [current["id"], *ids]


@router.post("/audit", response_model=List[TimesheetAuditStepOut])
def timesheet_audit(
    body: TimesheetAuditRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("timesheets", "edit", min_scope="team")),
):
    """Cross-user step feed — the manager/admin audit lens. Managers see their
    reports; admins see everyone."""
    q = (
        db.query(TimesheetStep, Timesheet.period_start, Timesheet.user_id)
        .join(Timesheet, Timesheet.id == TimesheetStep.timesheet_id)
        .filter(Timesheet.deleted_at.is_(None))
    )
    scope_ids = _audit_scope_ids(db, current)
    if scope_ids is not None:
        q = q.filter(Timesheet.user_id.in_(scope_ids))
    if body.user_id:
        q = q.filter(Timesheet.user_id == body.user_id)
    if body.steps:
        q = q.filter(TimesheetStep.step.in_(body.steps))
    if body.date_from:
        q = q.filter(TimesheetStep.created_at >= body.date_from)
    if body.date_to:
        q = q.filter(TimesheetStep.created_at < body.date_to + timedelta(days=1))
    rows = (
        q.order_by(TimesheetStep.created_at.desc())
        .offset(body.offset).limit(min(body.limit, 500)).all()
    )
    ids = {s.actor_id for s, _, _ in rows if s.actor_id} | {uid for _, _, uid in rows}
    names = dict(db.query(User.id, User.name).filter(User.id.in_(list(ids))).all()) if ids else {}
    return [
        TimesheetAuditStepOut(
            id=s.id, timesheet_id=s.timesheet_id, step=s.step, actor_id=s.actor_id,
            note=s.note, diff=s.diff or {}, snapshot=s.snapshot, created_at=s.created_at,
            period_start=ps, actor_name=names.get(s.actor_id),
            user_id=uid, user_name=names.get(uid),
        )
        for s, ps, uid in rows
    ]


@router.get("/audit/stats", response_model=List[TimesheetAuditStatsRow])
def timesheet_audit_stats(
    days: int = Query(60, ge=7, le=365),
    db: Session = Depends(get_db),
    current: dict = Depends(require("timesheets", "edit", min_scope="team")),
):
    """Per-person diary hygiene: lag between the day a note describes and when
    it was first written. Same thresholds as the UI: ≤1 on time, 3–7 late,
    >7 backdated (working days)."""
    import statistics
    since = date.today() - timedelta(days=days)
    rows = (
        db.query(TimesheetEntry.date, TimesheetEntry.created_at, TimesheetEntry.note, Timesheet.user_id)
        .join(Timesheet, Timesheet.id == TimesheetEntry.timesheet_id)
        .filter(Timesheet.deleted_at.is_(None), TimesheetEntry.date >= since)
        .all()
    )
    scope_ids = _audit_scope_ids(db, current)
    per: dict[str, list[int]] = {}
    for d, created, note, uid in rows:
        if scope_ids is not None and uid not in scope_ids:
            continue
        if not (note or "").strip():
            continue
        per.setdefault(uid, []).append(_working_days_late(d, created))
    if not per:
        return []
    names = dict(db.query(User.id, User.name).filter(User.id.in_(list(per.keys()))).all())
    out = []
    for uid, lags in per.items():
        out.append(TimesheetAuditStatsRow(
            user_id=uid, user_name=names.get(uid),
            notes=len(lags),
            same_day_pct=round(100 * sum(1 for n in lags if n <= 1) / len(lags), 1),
            median_lag=round(float(statistics.median(lags)), 1),
            late=sum(1 for n in lags if 3 <= n <= 7),
            backdated=sum(1 for n in lags if n > 7),
        ))
    out.sort(key=lambda r: (-r.backdated, -r.late, r.same_day_pct))
    return out


@router.post("/{timesheet_id}/unlock", response_model=TimesheetOut)
def unlock_timesheet(
    timesheet_id: str,
    data: TimesheetUnlockRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("timesheets", "edit", min_scope="team")),
):
    """Reverse an auto-lock so the employee can update an old week. Decided
    weeks go through /reopen instead. Re-locks automatically the next night
    if it's still stale — the window reopens for a day, on the record."""
    ts = db.query(Timesheet).filter(Timesheet.id == timesheet_id, Timesheet.deleted_at.is_(None)).first()
    if not ts:
        raise HTTPException(status_code=404, detail="Timesheet not found")
    if not current["is_admin"] and not _is_authorized_ts_approver(db, current["id"], ts):
        raise HTTPException(status_code=403, detail="Only the employee's manager or an admin can unlock")
    if ts.status not in ("draft", "returned"):
        raise HTTPException(status_code=400, detail=f"This week is {ts.status} — use Reopen for decided weeks")
    if ts.locked:
        ts.locked = False
        db.add(TimesheetStep(timesheet_id=ts.id, step="unlocked", actor_id=current["id"], note=data.note))
        db.commit()
        db.refresh(ts)
        notify(
            db, user_ids=[ts.user_id], actor_id=current["id"],
            kind="timesheet_unlocked",
            title=f"Week unlocked — {week_label(ts.period_start)}",
            body=data.note,
            entity_type="timesheet", entity_id=ts.id,
            payload={"period_start": ts.period_start.isoformat()},
            also_email=True,
            party_targets={"employee": [ts.user_id]},
            email_context={"week": week_label(ts.period_start), "actor_name": current["name"],
                           "employee_name": "", "total_hours": "", "manager_note": data.note},
            email_note=data.note, email_link_path=week_link(ts.period_start),
            bd_copy=False,
        )
    entries = db.query(TimesheetEntry).filter(TimesheetEntry.timesheet_id == ts.id).all()
    return _ts_out(ts, entries)


@router.get("/{timesheet_id}", response_model=TimesheetOut)
def get_ts(
    timesheet_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("timesheets", "view")),
):
    ts = db.query(Timesheet).filter(Timesheet.id == timesheet_id, Timesheet.deleted_at.is_(None)).first()
    if not ts:
        raise HTTPException(status_code=404, detail="Timesheet not found")
    _enforce_view(current, ts, db)
    entries = db.query(TimesheetEntry).filter(TimesheetEntry.timesheet_id == ts.id).all()
    return _ts_out(ts, entries)


@router.get("/{timesheet_id}/steps", response_model=List[TimesheetStepOut])
def list_steps(
    timesheet_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("timesheets", "view")),
):
    ts = db.query(Timesheet).filter(Timesheet.id == timesheet_id, Timesheet.deleted_at.is_(None)).first()
    if not ts:
        raise HTTPException(status_code=404, detail="Timesheet not found")
    _enforce_view(current, ts, db)
    rows = db.query(TimesheetStep).filter(TimesheetStep.timesheet_id == timesheet_id).order_by(TimesheetStep.created_at).all()
    # Reviewer feedback is private from the person it's about — hide those
    # steps (and their snapshots) from the timesheet's owner.
    if current["id"] == ts.user_id:
        rows = [s for s in rows if not s.step.startswith("feedback")]
    return [
        TimesheetStepOut(
            id=s.id, timesheet_id=s.timesheet_id, step=s.step, actor_id=s.actor_id,
            note=s.note, diff=s.diff or {}, snapshot=s.snapshot, created_at=s.created_at,
        )
        for s in rows
    ]


@router.get("/leave-overlap/check")
def leave_overlap(
    period_start: date,
    db: Session = Depends(get_db),
    current: dict = Depends(require("timesheets", "view")),
):
    """Soft-warning helper. Returns dates in the week where the user has an
    approved leave so the UI can flag them."""
    end = period_start + timedelta(days=6)
    rows = db.query(LeaveRequest).filter(
        LeaveRequest.user_id == current["id"],
        LeaveRequest.status == "approved",
        LeaveRequest.deleted_at.is_(None),
        LeaveRequest.start_date <= end,
        LeaveRequest.end_date >= period_start,
    ).all()
    days: list[str] = []
    for r in rows:
        d = max(r.start_date, period_start)
        e = min(r.end_date, end)
        while d <= e:
            days.append(d.isoformat())
            d += timedelta(days=1)
    # Org holidays in the same window (optional holidays are personal choices
    # and are not auto-greyed). Lets the grid mark them and exclude them from
    # empty-day warnings and the expected-hours math.
    holidays = db.query(Holiday).filter(
        Holiday.date >= period_start,
        Holiday.date <= end,
        Holiday.optional.is_(False),
    ).all()
    return {
        "on_leave_dates": sorted(set(days)),
        "holiday_dates": sorted({h.date.isoformat() for h in holidays}),
        "holiday_names": {h.date.isoformat(): h.name for h in holidays},
    }


# ── Project totals report ──────────────────────────────────────────────
@router.get("/reports/project-totals")
def project_totals(
    period_start: date,
    period_end: date,
    db: Session = Depends(get_db),
    current: dict = Depends(require("timesheets", "view")),
):
    """Hours per project across approved timesheets in the date range.

    Members see only their own. Admin/manager see everyone (manager scope = team
    is a v2 nicety; right now manager sees all)."""
    q = (
        db.query(TimesheetEntry, Timesheet)
        .join(Timesheet, TimesheetEntry.timesheet_id == Timesheet.id)
        .filter(Timesheet.deleted_at.is_(None))
        .filter(TimesheetEntry.date >= period_start, TimesheetEntry.date <= period_end)
    )
    if is_self_scoped(db, current["id"], "timesheets"):
        q = q.filter(Timesheet.user_id == current["id"])
    totals: dict[str, dict] = {}
    for entry, ts in q.all():
        slot = totals.setdefault(entry.project_id, {"hours": 0.0, "billable": 0.0})
        slot["hours"] += float(entry.hours)
        if entry.billable:
            slot["billable"] += float(entry.hours)
    return [{"project_id": pid, **vals} for pid, vals in totals.items()]


# ── Team: unsubmitted weeks + manual reminder ───────────────────────────
@router.get("/team/missing")
def team_missing(
    period_start: date,
    db: Session = Depends(get_db),
    current: dict = Depends(require("timesheets", "view")),
):
    """The caller's reports whose timesheet for the given week is not yet
    submitted (absent, draft, returned, or rejected). Admins see all active
    members of active projects. Mirrors the team guard on /list."""
    ps = monday_of(period_start)
    if current["is_admin"]:
        candidate_ids = [
            r[0] for r in (
                db.query(ProjectMember.user_id)
                .join(Project, ProjectMember.project_id == Project.id)
                .filter(Project.status == "active", Project.deleted_at.is_(None))
                .distinct()
                .all()
            )
        ]
    else:
        if is_self_scoped(db, current["id"], "timesheets"):
            raise HTTPException(status_code=403, detail="Missing permission: team view on timesheets")
        candidate_ids = [
            u.id for u in db.query(User).filter(
                or_(User.manager_id == current["id"], User.secondary_manager_id == current["id"])
            ).all()
        ]
    if not candidate_ids:
        return []
    users = db.query(User).filter(User.id.in_(candidate_ids), User.active.is_(True)).all()
    if not users:
        return []
    ts_by_user = {
        t.user_id: t
        for t in db.query(Timesheet).filter(
            Timesheet.user_id.in_([u.id for u in users]),
            Timesheet.period_start == ps,
            Timesheet.deleted_at.is_(None),
        ).all()
    }
    out = []
    for u in users:
        t = ts_by_user.get(u.id)
        status = t.status if t else "none"
        if status in ("submitted", "approved"):
            continue
        out.append({
            "user_id": u.id,
            "name": u.name,
            "status": status,  # none | draft | returned | rejected
            "total_hours": float(t.total_hours) if t else 0.0,
            # Grouping keys — a manager chases a team, not a list of 20 names.
            "department": u.department or "",
            "designation": u.designation or "",
        })
    return out


@router.get("/team/daily-updates")
def team_daily_updates(
    day: Optional[date] = Query(default=None),
    db: Session = Depends(get_db),
    current: dict = Depends(require("timesheets", "view")),
):
    """The manager's daily-updates feed: each report's note-bearing entries
    for the given day (default today). Same team guard as /team/missing."""
    target = day or date.today()
    if current["is_admin"]:
        member_ids = None  # everyone
    else:
        if is_self_scoped(db, current["id"], "timesheets"):
            raise HTTPException(status_code=403, detail="Missing permission: team view on timesheets")
        member_ids = [
            u.id for u in db.query(User).filter(
                or_(User.manager_id == current["id"], User.secondary_manager_id == current["id"])
            ).all()
        ]
        if not member_ids:
            return {"day": target.isoformat(), "people": [], "missing": []}

    q = (
        db.query(TimesheetEntry, Timesheet.user_id, User.name, Project.name, Project.code)
        .join(Timesheet, TimesheetEntry.timesheet_id == Timesheet.id)
        .join(User, User.id == Timesheet.user_id)
        .join(Project, Project.id == TimesheetEntry.project_id)
        .filter(
            Timesheet.deleted_at.is_(None),
            TimesheetEntry.date == target,
            TimesheetEntry.note.isnot(None),
            TimesheetEntry.note != "",
        )
    )
    if member_ids is not None:
        q = q.filter(Timesheet.user_id.in_(member_ids))
    people: dict[str, dict] = {}
    for entry, uid, uname, pname, pcode in q.order_by(User.name).all():
        p = people.setdefault(uid, {"user_id": uid, "name": uname, "entries": []})
        p["entries"].append({
            "project": pname, "project_code": pcode,
            "hours": float(entry.hours or 0), "day_type": entry.day_type, "note": entry.note,
        })

    # Who hasn't written yet — the other half of the manager's question.
    # Population mirrors the evening nudge: active users on active projects,
    # narrowed to the caller's reports when they're not an admin.
    pop_ids = {
        r[0] for r in (
            db.query(ProjectMember.user_id)
            .join(Project, ProjectMember.project_id == Project.id)
            .filter(Project.status == "active", Project.deleted_at.is_(None))
            .distinct().all()
        )
    }
    if member_ids is not None:
        pop_ids &= set(member_ids)
    silent_ids = pop_ids - set(people.keys())
    missing = []
    if silent_ids:
        missing = [
            {"user_id": u.id, "name": u.name}
            for u in db.query(User)
            .filter(User.id.in_(silent_ids), User.active.is_(True))
            .order_by(User.name).all()
        ]
    return {"day": target.isoformat(), "people": list(people.values()), "missing": missing}


class TimesheetDailyNudgeRequest(BaseModel):
    user_ids: List[str]


@router.post("/team/daily-nudge")
def team_daily_nudge(
    body: TimesheetDailyNudgeRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("timesheets", "edit", min_scope="team")),
):
    """Manager's "Nudge now" for today's missing updates. Reuses the evening
    nudge (same kind and per-day dedupe key, so nobody gets emailed twice).
    Non-admin callers may only nudge their own reports."""
    from app.services.timesheet_daily import send_daily_update_nudges

    ids = list(dict.fromkeys(body.user_ids))
    if not current["is_admin"]:
        reports = {
            u.id for u in db.query(User).filter(
                or_(User.manager_id == current["id"], User.secondary_manager_id == current["id"])
            ).all()
        }
        ids = [i for i in ids if i in reports]
    if not ids:
        return {"nudged": 0}
    res = send_daily_update_nudges(db, only_user_ids=ids)
    db.commit()
    return {"nudged": res.get("nudged", 0)}


class TimesheetRemindRequest(BaseModel):
    user_ids: List[str]
    period_start: date


@router.post("/remind")
def remind_unsubmitted(
    body: TimesheetRemindRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("timesheets", "edit", min_scope="team")),
):
    """Nudge reports to submit the given week. Non-admin callers may only
    remind their own reports; already-submitted weeks are skipped."""
    ps = monday_of(body.period_start)
    users = db.query(User).filter(User.id.in_(body.user_ids), User.active.is_(True)).all()
    if current["is_admin"]:
        allowed = {u.id for u in users}
    else:
        allowed = {u.id for u in users if current["id"] in (u.manager_id, u.secondary_manager_id)}

    submitted: set[str] = set()
    if allowed:
        submitted = {
            t.user_id
            for t in db.query(Timesheet).filter(
                Timesheet.user_id.in_(list(allowed)),
                Timesheet.period_start == ps,
                Timesheet.status.in_(["submitted", "approved"]),
                Timesheet.deleted_at.is_(None),
            ).all()
        }
    targets = [uid for uid in allowed if uid not in submitted]

    reminded = 0
    if targets:
        reminded = notify(
            db,
            user_ids=targets,
            actor_id=current["id"],
            kind="timesheet_submit_reminder",
            title=f"Reminder: submit your timesheet — {week_label(ps)}",
            body="Your manager asked for this week's timesheet.",
            payload={"period_start": ps.isoformat()},
            also_email=True,
            party_targets={"employee": targets},
            email_context={"week": week_label(ps)},
            email_link_path=week_link(ps),
            # A manager mashing the button twice shouldn't double-email anyone.
            email_dedupe_key=f"ts-remind-manual:{ps.isoformat()}:{date.today().isoformat()}",
            in_app_dedupe_window_hours=20,
            bd_copy=False,
        )
    # Leave an audit trace on the weeks that already exist as drafts — "we
    # reminded them N times before this was filled" is an audit question.
    if targets:
        ts_rows = db.query(Timesheet).filter(
            Timesheet.user_id.in_(targets), Timesheet.period_start == ps,
            Timesheet.deleted_at.is_(None),
        ).all()
        for row in ts_rows:
            db.add(TimesheetStep(
                timesheet_id=row.id, step="reminded", actor_id=current["id"],
                note="Manual reminder to submit",
            ))
        if ts_rows:
            db.commit()
    skipped = [uid for uid in body.user_ids if uid not in targets]
    return {"reminded": reminded, "skipped": skipped}
