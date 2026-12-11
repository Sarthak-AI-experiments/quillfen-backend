"""Timesheet business logic: upsert grid, validate totals, transition state, audit.

Every mutation goes through here so the audit trail in `timesheet_steps` is the
sole source of truth about what changed.
"""
from datetime import date, datetime, timezone, timedelta
from typing import Optional, List, Dict, Any, Tuple
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.models.user import User
from app.models.project import Project, ProjectMember
from app.models.timesheet import Timesheet, TimesheetEntry, TimesheetStep


MAX_DAILY_HOURS = 24
SOFT_DAILY_WARN_THRESHOLD = 16


def monday_of(d: date) -> date:
    return d - timedelta(days=d.weekday())


def get_or_create_timesheet(db: Session, user_id: str, period_start: date) -> Timesheet:
    if period_start.weekday() != 0:
        raise ValueError("period_start must be a Monday")
    ts = (
        db.query(Timesheet)
        .filter(
            Timesheet.user_id == user_id,
            Timesheet.period_start == period_start,
            Timesheet.deleted_at.is_(None),
        )
        .first()
    )
    if ts:
        return ts
    ts = Timesheet(
        user_id=user_id,
        period_start=period_start,
        period_end=period_start + timedelta(days=6),
        status="draft",
        total_hours=0,
    )
    db.add(ts)
    db.commit()
    db.refresh(ts)
    db.add(TimesheetStep(timesheet_id=ts.id, step="created", actor_id=user_id))
    db.commit()
    return ts


def _entries_snapshot(entries: List[TimesheetEntry]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for e in entries:
        out[e.id] = {
            "project_id": e.project_id,
            "date": e.date.isoformat(),
            "hours": float(e.hours),
            "note": e.note,
            "billable": e.billable,
            "custom_fields": dict(e.custom_fields or {}),
        }
    return out


def _diff(before: Dict[str, Dict[str, Any]], after: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Diff per-entry. Returns {entry_id: {field: {before, after}}} for changes,
    plus 'added' / 'removed' lists for whole-row deltas."""
    out: Dict[str, Any] = {}
    added = [k for k in after if k not in before]
    removed = [k for k in before if k not in after]
    if added:
        out["added"] = [after[k] for k in added]
    if removed:
        out["removed"] = [before[k] for k in removed]
    for k in before:
        if k not in after:
            continue
        b, a = before[k], after[k]
        delta = {f: {"before": b[f], "after": a[f]} for f in b if b[f] != a.get(f)}
        if delta:
            out[k] = delta
    return out


def save_entries(
    db: Session,
    ts: Timesheet,
    entries_in: List[Dict[str, Any]],
    actor_id: str,
    *,
    custom_fields: Optional[Dict[str, Any]] = None,
) -> Timesheet:
    """Upsert grid for the timesheet's week.

    Rules:
      - hours == 0 AND no note → delete that entry
      - hours == 0 WITH a note → kept (daily-first: the note is the update,
        hours are optional; e.g. "blocked all day")
      - sum of hours per day ≤ MAX_DAILY_HOURS
      - project must be active and the user must be a member (admin override)
    """
    if ts.status not in ("draft", "returned"):
        raise ValueError(f"Timesheet is {ts.status} and cannot be edited")
    if ts.locked:
        raise ValueError("Timesheet is locked")

    existing = db.query(TimesheetEntry).filter(TimesheetEntry.timesheet_id == ts.id).all()
    by_key = {(e.project_id, e.date): e for e in existing}
    before = _entries_snapshot(existing)

    # Pre-load projects referenced + membership cache
    project_ids = {e["project_id"] for e in entries_in} | {e.project_id for e in existing}
    projects = {p.id: p for p in db.query(Project).filter(Project.id.in_(project_ids)).all()}
    member_pairs = {
        (m.project_id, m.user_id)
        for m in db.query(ProjectMember).filter(
            ProjectMember.user_id == ts.user_id,
            ProjectMember.project_id.in_(project_ids),
        ).all()
    }

    daily: Dict[date, float] = {}
    keep_keys: set[Tuple[str, date]] = set()

    for payload in entries_in:
        pid = payload["project_id"]
        d = payload["date"]
        hrs = float(payload["hours"])
        proj = projects.get(pid)
        if not proj or proj.deleted_at is not None:
            raise ValueError(f"Project {pid} not found")
        if proj.status != "active":
            raise ValueError(f"Project {proj.code} is not active")
        if (pid, ts.user_id) not in member_pairs:
            raise ValueError(f"User is not a member of project {proj.code}")

        key = (pid, d)
        note_text = (payload.get("note") or "").strip()
        if hrs <= 0 and not note_text:
            # Nothing logged and nothing said — mark for deletion.
            continue
        # A day log is a real update, not a token (2026-08-31): at least 10
        # words. Enforced only when the note CHANGES, so pre-rule short notes
        # survive untouched until someone edits them.
        prev = by_key.get(key)
        if note_text and len(note_text.split()) < 10 and note_text != ((prev.note or "").strip() if prev else None):
            raise ValueError(
                f"The update for {d.isoformat()} needs at least 10 words "
                f"({len(note_text.split())} so far) — say what actually happened."
            )
        # Daily-first policy: the note IS the update, hours are optional. A
        # zero-hour row carrying a note ("blocked all day", "client call only")
        # is real information and must persist — the UI sends these on purpose.
        keep_keys.add(key)

        entry = by_key.get(key)
        if entry:
            entry.hours = hrs
            entry.day_type = payload.get("day_type") or None
            entry.note = payload.get("note")
            if payload.get("billable") is not None:
                entry.billable = payload["billable"]
            else:
                entry.billable = proj.billable
            cf = payload.get("custom_fields")
            if cf is not None:
                entry.custom_fields = cf
                flag_modified(entry, "custom_fields")
        else:
            entry = TimesheetEntry(
                timesheet_id=ts.id,
                project_id=pid,
                date=d,
                hours=hrs,
                day_type=payload.get("day_type") or None,
                note=payload.get("note"),
                billable=payload.get("billable") if payload.get("billable") is not None else proj.billable,
                custom_fields=payload.get("custom_fields") or {},
            )
            db.add(entry)

        daily[d] = daily.get(d, 0) + hrs

    # Delete entries that disappeared (or hours == 0)
    for key, entry in by_key.items():
        if key not in keep_keys:
            db.delete(entry)

    # Days are the unit (2026-08-31). A state-carrying day earns its credit
    # once (full 1.0 / half 0.5); its entries carry NO hours — the even 8/4
    # split across engagements was fiction (2.67+2.67+2.67 that nobody typed).
    # Hours survive only on stateless legacy rows; day-level 8/4 derives at
    # read time where a display still wants it.
    live = [e for e in list(db.new) + list(by_key.values()) if isinstance(e, TimesheetEntry)
            and e not in db.deleted and e.timesheet_id == ts.id]
    by_day: Dict[date, list] = {}
    for e in live:
        if (e.project_id, e.date) in keep_keys:
            by_day.setdefault(e.date, []).append(e)
    credits: Dict[date, float] = {}
    for d, day_entries in by_day.items():
        state = next((e.day_type for e in day_entries if e.day_type in ("full", "half")), None)
        if not state:
            continue
        for e in day_entries:
            e.day_type = state  # the state is the DAY's, kept identical on every entry
            e.hours = 0
        credits[d] = 1.0 if state == "full" else 0.5
        daily[d] = 0  # typed-hours cap doesn't apply to state days

    # Daily cap check
    over = [d for d, total in daily.items() if total > MAX_DAILY_HOURS]
    if over:
        raise ValueError(f"More than {MAX_DAILY_HOURS} hours logged on {', '.join(d.isoformat() for d in over)}")

    if custom_fields is not None:
        ts.custom_fields = custom_fields
        flag_modified(ts, "custom_fields")

    legacy_hours = float(sum(daily.values()))
    ts.total_days = float(sum(credits.values()))
    # Legacy/presentation only: a full day shows as 8, a half as 4.
    ts.total_hours = legacy_hours + ts.total_days * 8.0
    db.flush()

    after_entries = db.query(TimesheetEntry).filter(TimesheetEntry.timesheet_id == ts.id).all()
    after = _entries_snapshot(after_entries)
    diff = _diff(before, after)
    if diff:
        db.add(TimesheetStep(
            timesheet_id=ts.id,
            step="edited",
            actor_id=actor_id,
            diff=diff,
        ))

    db.commit()
    db.refresh(ts)
    return ts


def submit(db: Session, ts: Timesheet, actor_id: str) -> Timesheet:
    if ts.status not in ("draft", "returned"):
        raise ValueError(f"Cannot submit a {ts.status} timesheet")
    if ts.locked:
        raise ValueError("Timesheet is locked")
    entries = db.query(TimesheetEntry).filter(TimesheetEntry.timesheet_id == ts.id).count()
    if entries == 0:
        raise ValueError("Cannot submit an empty timesheet")
    ts.status = "submitted"
    ts.submitted_at = datetime.now(timezone.utc)
    user = db.query(User).filter(User.id == ts.user_id).first()
    ts.approver_id = user.manager_id if user else None
    db.add(TimesheetStep(timesheet_id=ts.id, step="submitted", actor_id=actor_id))
    db.commit()
    db.refresh(ts)
    return ts


def decide(db: Session, ts: Timesheet, actor_id: str, action: str, note: Optional[str] = None) -> Timesheet:
    if ts.status != "submitted":
        raise ValueError(f"Cannot {action} a {ts.status} timesheet")
    if action == "approve":
        ts.status = "approved"
        ts.locked = True
        ts.decided_at = datetime.now(timezone.utc)
    elif action == "reject":
        ts.status = "rejected"
        ts.decided_at = datetime.now(timezone.utc)
    elif action == "return":
        ts.status = "returned"
        ts.decided_at = None
        ts.submitted_at = None
    else:
        raise ValueError(f"Unknown action: {action}")
    db.add(TimesheetStep(timesheet_id=ts.id, step=action_to_step(action), actor_id=actor_id, note=note))
    db.commit()
    db.refresh(ts)
    return ts


def action_to_step(action: str) -> str:
    return {"approve": "approved", "reject": "rejected", "return": "returned"}[action]


def reopen(db: Session, ts: Timesheet, actor_id: str, note: Optional[str] = None) -> Timesheet:
    """Admin-only: unlock an approved timesheet and revert to draft."""
    if not ts.locked and ts.status not in ("approved", "rejected"):
        raise ValueError("Timesheet is not in a re-openable state")
    snapshot = {
        "status": ts.status, "total_hours": ts.total_hours, "locked": ts.locked,
        "decided_at": ts.decided_at.isoformat() if ts.decided_at else None,
    }
    ts.status = "draft"
    ts.locked = False
    ts.decided_at = None
    ts.submitted_at = None
    db.add(TimesheetStep(
        timesheet_id=ts.id, step="reopened", actor_id=actor_id, note=note, snapshot=snapshot,
    ))
    db.commit()
    db.refresh(ts)
    return ts


LOCK_AFTER_WEEKS = 2


def lock_stale_timesheets(db: Session, older_than_weeks: int = LOCK_AFTER_WEEKS) -> dict:
    """Nightly: auto-lock unsubmitted weeks older than the window so backdated
    edits go through an explicit manager unlock instead of happening silently.
    The unlock endpoint reverses it; the next night re-locks if still stale."""
    from datetime import date as _date, timedelta as _timedelta
    cutoff = _date.today() - _timedelta(days=older_than_weeks * 7)
    rows = (
        db.query(Timesheet)
        .filter(
            Timesheet.deleted_at.is_(None),
            Timesheet.locked.is_(False),
            Timesheet.status.in_(("draft", "returned")),
            Timesheet.period_end < cutoff,
        )
        .all()
    )
    for ts in rows:
        ts.locked = True
        db.add(TimesheetStep(
            timesheet_id=ts.id, step="locked", actor_id=None,
            note=f"Auto-locked — the week ended more than {older_than_weeks} weeks ago. A manager can unlock it.",
        ))
    db.commit()
    return {"locked": len(rows)}
