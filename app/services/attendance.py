"""Derived attendance — the nightly verdict engine (Phase 1).

A day is PRESENT if a daily update exists (a non-empty note — the exact signal
the 18:30 nudge already chases), LEAVE if an approved request covers it,
HOLIDAY/WEEKEND from the calendar, and ABSENT only when none of those is true.
Recomputed nightly over the open window; frozen at month-close (Phase 3).

Two deliberate wrinkles from the spec:
  - WFH-kind leave counts as a present day — it left the leave system (Q6).
  - A half-day leave day still expects a note for the worked half. With the
    note the row is a settled half_day; without it the row stays provisional
    so month-close reviews it as 0.5 absent rather than silently docking.

The provisional-absent nudge fires when a day crosses the grace age (so a
fresh deploy over old blank history stays quiet — those days crossed long
ago) and once more just before the timesheet week locks.
"""
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.models.attendance import AttendanceDay
from app.models.leave import LeaveRequest, LeaveType, Holiday
from app.models.permission import Profile
from app.models.project import Project, ProjectMember
from app.models.timesheet import Timesheet, TimesheetEntry
from app.models.user import User
from app.services.notifications import notify

GRACE_WORKING_DAYS = 2   # flag a bare day as provisionally absent after this many working days
PRELOCK_NOTICE_AGE = 12  # days after the week's Sunday when the "about to lock" nudge fires (weeks lock at 14)

# September is the observe-quietly month (spec: "no behaviour change for the
# team"); the nudge's job starts with the parallel run. Until then the derive
# fills the grid silently and HR reviews — nobody gets a novel email about a
# rule that hasn't been announced.
NUDGE_START = date(2026, 10, 1)

_STATUS_LABEL = {
    "present": "Present",
    "half_day": "Half day",
    "leave_paid": "Paid leave",
    "leave_unpaid": "Unpaid leave",
    "holiday": "Holiday",
    "weekend": "Weekend",
    "absent": "Absent",
}


def _ist_today() -> date:
    return (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).date()


def _month_start(d: date) -> date:
    return d.replace(day=1)


def _prev_month_start(d: date) -> date:
    return (d.replace(day=1) - timedelta(days=1)).replace(day=1)


def _month_end(month_start: date) -> date:
    nxt = (month_start.replace(day=28) + timedelta(days=4)).replace(day=1)
    return nxt - timedelta(days=1)


def _noted_ids_by_day(db: Session, start: date, end: date) -> dict:
    """day -> set of user_ids with a non-empty note that day (any project)."""
    rows = (
        db.query(TimesheetEntry.date, Timesheet.user_id)
        .join(Timesheet, TimesheetEntry.timesheet_id == Timesheet.id)
        .filter(
            Timesheet.deleted_at.is_(None),
            TimesheetEntry.date >= start,
            TimesheetEntry.date <= end,
            TimesheetEntry.note.isnot(None),
            TimesheetEntry.note != "",
        )
        .distinct()
        .all()
    )
    out: dict = {}
    for d, uid in rows:
        out.setdefault(d, set()).add(uid)
    return out


def _holiday_days(db: Session, start: date, end: date) -> set:
    """Non-optional holidays only — mirrors leave.working_days()."""
    rows = (
        db.query(Holiday.date)
        .filter(Holiday.date >= start, Holiday.date <= end, Holiday.optional.is_(False))
        .all()
    )
    return {r[0] for r in rows}


def _leave_by_user_day(db: Session, start: date, end: date) -> dict:
    """(user_id, day) -> (request, leave_type) for approved leave. Reuses the
    live-attendance predicate: approved, not deleted, range covers the day."""
    reqs = (
        db.query(LeaveRequest, LeaveType)
        .join(LeaveType, LeaveRequest.leave_type_id == LeaveType.id)
        .filter(
            LeaveRequest.status == "approved",
            LeaveRequest.deleted_at.is_(None),
            LeaveRequest.start_date <= end,
            LeaveRequest.end_date >= start,
        )
        .all()
    )
    out: dict = {}
    for req, lt in reqs:
        d = max(req.start_date, start)
        stop = min(req.end_date, end)
        while d <= stop:
            out[(req.user_id, d)] = (req, lt)
            d += timedelta(days=1)
    return out


def _population(db: Session) -> list:
    return db.query(User).filter(User.active.is_(True)).all()


def _eligible(u: User, day: date) -> bool:
    if u.hire_date and u.hire_date > day:
        return False
    if u.exit_date and u.exit_date < day:
        return False
    return True


def _verdict(uid: str, day: date, noted: set, holidays: set, leave_map: dict):
    """Returns (status, decided_by, provisional, leave_request_id)."""
    if day.weekday() >= 5:
        return ("weekend", "calendar", False, None)
    if day in holidays:
        return ("holiday", "calendar", False, None)
    hit = leave_map.get((uid, day))
    if hit:
        req, lt = hit
        if lt.kind == "wfh":
            # WFH is a present day — out of the leave system entirely (Q6).
            return ("present", "leave", False, req.id)
        if req.half_day:
            # Worked half needs a note; without it the 0.5 stays provisional.
            return ("half_day", "leave", uid not in noted, req.id)
        status = "leave_paid" if lt.paid else "leave_unpaid"
        return (status, "leave", False, req.id)
    if uid in noted:
        return ("present", "derived", False, None)
    return ("absent", "derived", True, None)


def derive_window(db: Session, start: Optional[date] = None, end: Optional[date] = None) -> dict:
    """Recompute the open window: first of the previous month → yesterday
    (IST). Covers the whole 14-day timesheet edit horizon with slack.
    Finalized rows and HR overrides are never touched."""
    today = _ist_today()
    end = end or (today - timedelta(days=1))
    start = start or _prev_month_start(end)
    if start > end:
        return {"scanned": 0, "written": 0, "updated": 0}

    users = _population(db)
    noted_by_day = _noted_ids_by_day(db, start, end)
    holidays = _holiday_days(db, start, end)
    leave_map = _leave_by_user_day(db, start, end)
    existing = {
        (r.user_id, r.day): r
        for r in db.query(AttendanceDay)
        .filter(AttendanceDay.day >= start, AttendanceDay.day <= end)
        .all()
    }

    written = updated = scanned = 0
    d = start
    while d <= end:
        noted = noted_by_day.get(d, set())
        for u in users:
            if not _eligible(u, d):
                continue
            scanned += 1
            row = existing.get((u.id, d))
            if row and (row.finalized or row.decided_by == "override"):
                continue
            if u.attendance_tracked is False and d.weekday() < 5 and d not in holidays:
                # roles that never write notes: neither present nor absent — the day is simply not tracked
                status, decided_by, provisional, lrid = ("not_tracked", "policy", False, None)
            else:
                status, decided_by, provisional, lrid = _verdict(u.id, d, noted, holidays, leave_map)
            if row is None:
                db.add(AttendanceDay(
                    user_id=u.id, day=d, status=status, decided_by=decided_by,
                    provisional=provisional, leave_request_id=lrid,
                ))
                written += 1
            elif (row.status, row.decided_by, row.provisional, row.leave_request_id) != (
                status, decided_by, provisional, lrid
            ):
                row.status = status
                row.decided_by = decided_by
                row.provisional = provisional
                row.leave_request_id = lrid
                updated += 1
        d += timedelta(days=1)

    db.commit()
    return {"scanned": scanned, "written": written, "updated": updated,
            "window": [start.isoformat(), end.isoformat()]}


def _working_age(day: date, today: date, holidays: set) -> int:
    """Working days elapsed strictly after `day` up to and including today."""
    age = 0
    d = day + timedelta(days=1)
    while d <= today:
        if d.weekday() < 5 and d not in holidays:
            age += 1
        d += timedelta(days=1)
    return age


def _week_sunday(day: date) -> date:
    return day + timedelta(days=6 - day.weekday())


def _day_label(days: list) -> str:
    parts = [f"{d.strftime('%a')} {d.day} {d.strftime('%b')}" for d in sorted(days)]
    return " + ".join(parts[:4]) + (f" (+{len(parts) - 4} more)" if len(parts) > 4 else "")


def flag_provisional_absents(db: Session) -> dict:
    """Nudge people whose provisionally-absent days just crossed a threshold.

    Stage "flag": the day's working age hits the grace window — first the
    person hears of it (nobody else does). Stage "prelock": the timesheet week
    locks in ~2 days, last self-serve chance. Days crossing a threshold today
    are batched into one notification per person per stage, so this is never a
    daily drip — and a fresh deploy over old history stays quiet, because old
    days crossed their thresholds long ago.
    """
    today = _ist_today()
    horizon = today - timedelta(days=45)
    rows = (
        db.query(AttendanceDay)
        .filter(
            AttendanceDay.status == "absent",
            AttendanceDay.provisional.is_(True),
            AttendanceDay.finalized.is_(False),
            AttendanceDay.day >= horizon,
        )
        .all()
    )
    if not rows:
        return {"flagged": 0, "prelock": 0}
    holidays = _holiday_days(db, horizon, today)

    stages: dict = {}  # (uid, stage) -> [days]
    for r in rows:
        if _working_age(r.day, today, holidays) == GRACE_WORKING_DAYS:
            stages.setdefault((r.user_id, "flag"), []).append(r.day)
        elif (today - _week_sunday(r.day)).days == PRELOCK_NOTICE_AGE:
            stages.setdefault((r.user_id, "prelock"), []).append(r.day)

    counts = {"flagged": 0, "prelock": 0}
    for (uid, stage), days in stages.items():
        label = _day_label(days)
        n = len(days)
        if stage == "flag":
            title = f"{label}: no update and no leave yet"
            body = ("This day has no daily update and no approved leave, so it is "
                    "provisionally marked absent. Write the update, or apply for "
                    "leave if you were away.") if n == 1 else (
                    f"{n} days have no daily update and no approved leave, so they "
                    "are provisionally marked absent. Write the updates, or apply "
                    "for leave if you were away.")
        else:
            title = f"Last chance: {label} locks soon"
            body = ("The timesheet week containing this day locks in about 2 days. "
                    "After that, only a leave application or HR can clear the "
                    "absence.")
        sent = notify(
            db, user_ids=[uid], actor_id=None,
            kind="attendance_provisional_absent",
            title=title, body=body,
            payload={"days": [d.isoformat() for d in days], "stage": stage},
            also_email=True,
            party_targets={"employee": [uid]},
            email_context={"days": label, "count": str(n)},
            email_link_path="/admin/timesheets",
            email_dedupe_key=f"att-absent:{uid}:{stage}:{max(days).isoformat()}",
            in_app_dedupe_window_hours=20,
            bd_copy=False,
        )
        counts["flagged" if stage == "flag" else "prelock"] += sent
    db.commit()
    return counts


def run_nightly(db: Session) -> dict:
    derived = derive_window(db)
    if _ist_today() < NUDGE_START:
        return {**derived, "nudges": f"held until {NUDGE_START.isoformat()} (cutover)"}
    nudged = flag_provisional_absents(db)
    return {**derived, **nudged}


def _hr_user_ids(db: Session) -> list:
    """Active users on an HR profile; falls back to Administrators so the
    month-ready call to action never lands nowhere."""
    for names in (("HR", "Human Resources"), ("Administrator",)):
        pids = [p[0] for p in db.query(Profile.id).filter(Profile.name.in_(names)).all()]
        if not pids:
            continue
        ids = [u[0] for u in db.query(User.id).filter(
            User.active.is_(True), User.profile_id.in_(pids)).all()]
        if ids:
            return ids
    return []


def _zero_project_user_ids(db: Session) -> set:
    """Active users on no active project — attendance cannot derive for them."""
    member_ids = {
        r[0] for r in db.query(ProjectMember.user_id)
        .join(Project, ProjectMember.project_id == Project.id)
        .filter(Project.status == "active", Project.deleted_at.is_(None))
        .distinct()
        .all()
    }
    return {
        u[0] for u in db.query(User.id).filter(User.active.is_(True)).all()
        if u[0] not in member_ids
    }


def _grid_kpis(db: Session, month_start: date, rows: list) -> dict:
    provisional = sum(1 for r in rows if r.status == "absent" and r.provisional)
    zero_project = len(_zero_project_user_ids(db))
    pending = (
        db.query(LeaveRequest)
        .filter(LeaveRequest.status == "pending", LeaveRequest.deleted_at.is_(None))
        .count()
    )
    # Adoption pulse: of the working-day cells that needed an update, how many
    # had one. Leave/holiday/weekend cells are excluded — they owed nothing.
    noted = sum(1 for r in rows if r.status == "present" and r.decided_by == "derived")
    owed = noted + sum(1 for r in rows if r.status == "absent")
    # Encashment liability: the January payout building up all year (Q1) —
    # Σ max(0, available) across monthly-accrual paid types, current year.
    from app.models.leave import LeaveBalance, LeaveType  # local: avoid header noise
    liability = 0.0
    for bal, lt in (
        db.query(LeaveBalance, LeaveType)
        .join(LeaveType, LeaveBalance.leave_type_id == LeaveType.id)
        .filter(
            LeaveBalance.year == month_start.year,
            LeaveType.accrual == "monthly", LeaveType.kind == "leave",
            LeaveType.paid.is_(True),
        )
        .all()
    ):
        liability += max(0.0, float(bal.entitled or 0) + float(bal.carried_forward or 0)
                         - float(bal.used or 0))
    return {
        "provisional_absent": provisional,
        "zero_project_users": zero_project,
        "pending_leaves": pending,
        "adoption_noted": noted,
        "adoption_owed": owed,
        "adoption_pct": round(100.0 * noted / owed, 1) if owed else None,
        "encashment_liability_days": round(liability, 1),
    }


def _day_scaffold(db: Session, month_start: date) -> list:
    end = _month_end(month_start)
    hols = {
        h.date: h.name
        for h in db.query(Holiday)
        .filter(Holiday.date >= month_start, Holiday.date <= end, Holiday.optional.is_(False))
        .all()
    }
    days = []
    d = month_start
    while d <= end:
        kind = "weekend" if d.weekday() >= 5 else ("holiday" if d in hols else "working")
        entry = {"date": d.isoformat(), "weekday": d.strftime("%a"), "kind": kind}
        if d in hols:
            entry["holiday_name"] = hols[d]
        days.append(entry)
        d += timedelta(days=1)
    return days


def month_grid(db: Session, month_start: date, only_user_ids: Optional[set] = None) -> dict:
    """People × days for the month grid. `only_user_ids` scopes everything —
    people, KPIs, personnel — to a manager's reports (the audit's "team month
    summary" is this same page with a scope filter, not a new report)."""
    end = _month_end(month_start)
    rows = (
        db.query(AttendanceDay)
        .filter(AttendanceDay.day >= month_start, AttendanceDay.day <= end)
        .all()
    )
    if only_user_ids is not None:
        rows = [r for r in rows if r.user_id in only_user_ids]
    by_user: dict = {}
    for r in rows:
        by_user.setdefault(r.user_id, {})[r.day.isoformat()] = {
            "s": r.status, "d": r.decided_by, "p": r.provisional,
        }
    user_ids = set(by_user)
    users = {u.id: u for u in _population(db)}
    if only_user_ids is not None:
        users = {uid: u for uid, u in users.items() if uid in only_user_ids}
    user_ids |= set(users)
    extra = (
        db.query(User).filter(User.id.in_(user_ids - set(users))).all()
        if user_ids - set(users) else []
    )
    for u in extra:  # exited mid-month but has rows — still shown
        users[u.id] = u
    zero_project = _zero_project_user_ids(db)

    people = []
    for uid in user_ids:
        u = users.get(uid)
        if not u:
            continue
        people.append({
            "user_id": uid,
            "name": u.name or u.email,
            "email": u.email,
            "department": u.department or "",
            "zero_project": uid in zero_project,
            "cells": by_user.get(uid, {}),
        })
    people.sort(key=lambda p: (p["name"] or "").lower())
    return {
        "month": month_start.strftime("%Y-%m"),
        "days": _day_scaffold(db, month_start),
        "people": people,
        "kpis": _grid_kpis(db, month_start, rows),
        "personnel": [
            p for p in _month_personnel(db, month_start, end)
            if only_user_ids is None or p["user_id"] in only_user_ids
        ],
    }


def _month_personnel(db: Session, month_start: date, month_end: date) -> list:
    """Joiners & leavers this month with the accrual rule that applied —
    replaces the tribal knowledge HR applies by hand at payroll (Q1/joins)."""
    out = []
    for u in db.query(User).filter(
        User.hire_date >= month_start, User.hire_date <= month_end
    ).all():
        eligible = u.hire_date.day <= 7
        out.append({
            "user_id": u.id, "name": u.name or u.email, "event": "joined",
            "date": u.hire_date.isoformat(),
            "rule": ("joined on or before the 7th — this month's PL granted"
                     if eligible else
                     "joined after the 7th — first PL grant next month"),
        })
    for u in db.query(User).filter(
        User.exit_date >= month_start, User.exit_date <= month_end
    ).all():
        mid_month = u.exit_date < month_end
        out.append({
            "user_id": u.id, "name": u.name or u.email, "event": "exited",
            "date": u.exit_date.isoformat(),
            "rule": ("mid-month exit — this month's PL grant reversed"
                     if mid_month else "worked the full month — grant stands"),
        })
    out.sort(key=lambda r: r["date"])
    return out


def my_month(db: Session, user_id: str, month_start: date) -> dict:
    """One person's month strip."""
    end = _month_end(month_start)
    rows = (
        db.query(AttendanceDay)
        .filter(
            AttendanceDay.user_id == user_id,
            AttendanceDay.day >= month_start,
            AttendanceDay.day <= end,
        )
        .all()
    )
    cells = {
        r.day.isoformat(): {"s": r.status, "d": r.decided_by, "p": r.provisional}
        for r in rows
    }
    return {
        "month": month_start.strftime("%Y-%m"),
        "days": _day_scaffold(db, month_start),
        "cells": cells,
    }


def send_month_ready(db: Session) -> dict:
    """1st of the month, 09:30 IST: tell HR last month's grid is ready."""
    today = _ist_today()
    month_start = _prev_month_start(today + timedelta(days=1))
    # today is the 1st — previous month is the one just ended
    if today.day == 1:
        month_start = _prev_month_start(today)
    grid = month_grid(db, month_start)
    k = grid["kpis"]
    issues = (
        f"{k['provisional_absent']} provisional absent day(s) · "
        f"{k['zero_project_users']} person(s) with no project · "
        f"{k['pending_leaves']} pending leave(s)"
    )
    month_label = month_start.strftime("%B %Y")
    hr_ids = _hr_user_ids(db)
    if not hr_ids:
        return {"sent": 0, "reason": "no HR recipients"}
    sent = notify(
        db, user_ids=hr_ids, actor_id=None,
        kind="attendance_month_ready",
        title=f"{month_label} attendance is ready to review",
        body=f"The derived grid for {month_label} is complete: {issues}.",
        payload={"month": grid["month"]},
        also_email=True,
        party_targets={"hr": hr_ids},
        email_context={"month": month_label, "issues": issues},
        email_link_path=f"/admin/attendance/grid?month={grid['month']}&close=1",
        email_dedupe_key=f"att-month-ready:{grid['month']}",
        in_app_dedupe_window_hours=20,
        bd_copy=False,
    )
    db.commit()
    return {"sent": sent, "month": grid["month"]}
