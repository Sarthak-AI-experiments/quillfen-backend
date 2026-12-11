"""Month-close (Phase 3): freeze, grade, snapshot, export.

The calendar this encodes (anchored on payroll day 7, Satish 2026-08-30):
HR reviews 1st–3rd and clicks Close → the month freezes, the hours ladder
grades post-cutover days, LOP is computed, the payroll CSV is emailed. The
3rd–7th buffer is actionable: re-open (logged) is allowed until payroll runs,
and closing again sends a superseding "v2" export. After the 7th the month is
truly immutable — late timesheet edits surface as next month's carried
adjustment, never a rewrite.

Closing December also writes the encashment entries: the year's unused PL
converts to the January-payroll payout (Q1), computed from frozen numbers —
never by the clock.
"""
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.models.attendance import AttendanceDay, AttendanceMonth
from app.models.leave import LeaveBalance, LeaveRequest, LeaveType
from app.models.timesheet import Timesheet, TimesheetEntry
from app.models.user import User
from app.services.attendance import (
    NUDGE_START as CUTOVER,  # 1 Oct — the hours ladder starts with the cutover
    _day_scaffold, _hr_user_ids, _ist_today, _month_end, derive_window,
)
from app.services.leave_ledger import write_entry, sync_entitled_from_ledger, is_ledger_type
from app.services.notifications import notify

log = logging.getLogger(__name__)

PAYROLL_DAY = 7  # payroll runs on the 7th of the following month

CSV_HEADERS = (
    "employee", "email", "department", "working_days", "days_present",
    "half_days", "paid_leave_days", "unpaid_leave_days", "absent_lop_days",
    "ladder_half_pl", "ladder_half_lop", "sandwich_days", "request_lop_days",
    "total_deductible_days", "proration", "encashable_pl_days",
    "carried_adjustment_days", "carried_notes",
)


def month_state(db: Session, month_iso: str) -> Optional[AttendanceMonth]:
    return db.query(AttendanceMonth).filter(AttendanceMonth.month == month_iso).first()


def _day_hours(db: Session, start: date, end: date) -> dict:
    """(user_id, day) -> total hours logged that day (all projects)."""
    rows = (
        db.query(Timesheet.user_id, TimesheetEntry.date, TimesheetEntry.hours)
        .join(TimesheetEntry, TimesheetEntry.timesheet_id == Timesheet.id)
        .filter(
            Timesheet.deleted_at.is_(None),
            TimesheetEntry.date >= start,
            TimesheetEntry.date <= end,
        )
        .all()
    )
    out: dict = {}
    for uid, d, h in rows:
        out[(uid, d)] = out.get((uid, d), 0.0) + float(h or 0)
    return out


def _day_states(db: Session, start: date, end: date) -> dict:
    """(user_id, day) -> explicit day state ('full'|'half') where one was set.
    The state outranks the hours ladder: it is what the person MEANT."""
    rows = (
        db.query(Timesheet.user_id, TimesheetEntry.date, TimesheetEntry.day_type)
        .join(TimesheetEntry, TimesheetEntry.timesheet_id == Timesheet.id)
        .filter(
            Timesheet.deleted_at.is_(None),
            TimesheetEntry.day_type.isnot(None),
            TimesheetEntry.date >= start,
            TimesheetEntry.date <= end,
        )
        .all()
    )
    return {(uid, d): dt for uid, d, dt in rows if dt in ("full", "half")}


def _pl_type(db: Session) -> Optional[LeaveType]:
    return (
        db.query(LeaveType)
        .filter(LeaveType.accrual == "monthly", LeaveType.kind == "leave",
                LeaveType.paid.is_(True), LeaveType.active.is_(True),
                LeaveType.deleted_at.is_(None))
        .first()
    )


def grade_hours_ladder(db: Session, month_start: date, actor_id: Optional[str]) -> dict:
    """The hours ladder (from the cutover): ≥6h full · 3–5.9h half day (0.5
    from PL, LOP when the balance is empty) · under 3h flagged, never
    auto-docked. Only derived-present days are graded — leave, holidays,
    overrides and pre-cutover history are untouched."""
    end = _month_end(month_start)
    start = max(month_start, CUTOVER)
    if start > end:
        return {"graded_half": 0, "flagged": [], "half_pl": {}, "half_lop": {}}

    from app.services.leave import get_or_create_balance, available_days  # lazy

    pl = _pl_type(db)
    hours = _day_hours(db, start, end)
    states = _day_states(db, start, end)
    rows = (
        db.query(AttendanceDay)
        .filter(
            AttendanceDay.day >= start, AttendanceDay.day <= end,
            AttendanceDay.status == "present",
            AttendanceDay.decided_by == "derived",
            AttendanceDay.finalized.is_(False),
        )
        .all()
    )
    graded = 0
    flagged: list = []
    half_pl: dict = {}
    half_lop: dict = {}
    for r in rows:
        state = states.get((r.user_id, r.day))
        if state == "full":
            continue  # said so explicitly — never re-graded by the ladder
        h = hours.get((r.user_id, r.day), 0.0)
        if state is None and h >= 6:
            continue
        if state == "half" or h >= 3:
            r.status = "half_day"
            r.provisional = False
            graded += 1
            covered = 0.0
            if pl:
                bal = get_or_create_balance(db, r.user_id, pl.id, r.day.year)
                if available_days(bal) >= 0.5:
                    # Dedupe first: a re-closed month re-grades the same day,
                    # and the balance must not drift from the ledger.
                    row_w = write_entry(
                        db, user_id=r.user_id, leave_type_id=pl.id,
                        year=r.day.year, kind="consumption", days=-0.5,
                        note=(f"Half-day grade at month-close: {h:g}h logged on "
                              f"{r.day.isoformat()}"),
                        actor_id=actor_id, entry_date=r.day,
                        dedupe_key=f"ladder:{r.user_id}:{r.day.isoformat()}",
                    )
                    if row_w is not None:
                        bal.used = float(bal.used) + 0.5
                    covered = 0.5  # charged now or on a prior close — either way PL-covered
            if covered:
                half_pl[r.user_id] = half_pl.get(r.user_id, 0.0) + 0.5
            else:
                half_lop[r.user_id] = half_lop.get(r.user_id, 0.0) + 0.5
        else:
            # under 3h (including a bare-note 0) — surfaced, never docked
            flagged.append({"user_id": r.user_id, "day": r.day.isoformat(), "hours": h})
    return {"graded_half": graded, "flagged": flagged, "half_pl": half_pl, "half_lop": half_lop}


def build_snapshot(db: Session, month_start: date, ladder: dict) -> list:
    """Per-user payroll numbers, computed once at Close and stored verbatim —
    the CSV renders from this, and a re-opened month re-snapshots as v2."""
    end = _month_end(month_start)
    scaffold = _day_scaffold(db, month_start)
    working_days = sum(1 for d in scaffold if d["kind"] == "working")

    rows = (
        db.query(AttendanceDay)
        .filter(AttendanceDay.day >= month_start, AttendanceDay.day <= end)
        .all()
    )
    per: dict = {}
    for r in rows:
        u = per.setdefault(r.user_id, {
            "present": 0.0, "half": 0.0, "paid": 0.0, "unpaid": 0.0, "absent": 0.0,
        })
        if r.status == "present":
            u["present"] += 1
        elif r.status == "half_day":
            u["half"] += 1
            u["present"] += 0.5
        elif r.status == "leave_paid":
            u["paid"] += 1
        elif r.status == "leave_unpaid":
            u["unpaid"] += 1
        elif r.status == "absent":
            u["absent"] += 1

    # Request-level LOP and sandwich attribution: the month the leave starts.
    req_rows = (
        db.query(LeaveRequest)
        .filter(
            LeaveRequest.status == "approved",
            LeaveRequest.deleted_at.is_(None),
            LeaveRequest.start_date >= month_start,
            LeaveRequest.start_date <= end,
        )
        .all()
    )
    req_lop: dict = {}
    sandwich: dict = {}
    for r in req_rows:
        if float(r.lop_days or 0):
            req_lop[r.user_id] = req_lop.get(r.user_id, 0.0) + float(r.lop_days)
        if float(r.sandwich_days or 0):
            sandwich[r.user_id] = sandwich.get(r.user_id, 0.0) + float(r.sandwich_days)

    # Carried adjustments from the previous month's closed state — final by
    # now: its last week locked around the 14th, this close happens the 1st–3rd.
    prev_iso = (month_start - timedelta(days=1)).strftime("%Y-%m")
    prev_state = month_state(db, prev_iso)
    carried_by_user: dict = {}
    for c in (prev_state.carried if prev_state and prev_state.carried else []):
        cu = carried_by_user.setdefault(c["user_id"], {"days": 0.0, "notes": []})
        cu["days"] += float(c.get("delta_days") or 0)
        cu["notes"].append(c.get("note") or "")

    users = {u.id: u for u in db.query(User).filter(User.id.in_(per.keys())).all()} if per else {}
    out = []
    for uid, c in per.items():
        u = users.get(uid)
        if not u:
            continue
        proration = ""
        if u.hire_date and month_start <= u.hire_date <= end:
            proration = f"joined {u.hire_date.isoformat()}"
        if u.exit_date and month_start <= u.exit_date <= end:
            proration = (proration + " · " if proration else "") + f"exited {u.exit_date.isoformat()}"
        h_pl = ladder["half_pl"].get(uid, 0.0)
        h_lop = ladder["half_lop"].get(uid, 0.0)
        total_deductible = c["absent"] + c["unpaid"] + req_lop.get(uid, 0.0) + h_lop
        cu = carried_by_user.get(uid, {"days": 0.0, "notes": []})
        out.append({
            "user_id": uid, "employee": u.name or u.email, "email": u.email,
            "department": u.department or "",
            "working_days": working_days,
            "days_present": c["present"],
            "half_days": c["half"],
            "paid_leave_days": c["paid"],
            "unpaid_leave_days": c["unpaid"],
            "absent_lop_days": c["absent"],
            "ladder_half_pl": h_pl,
            "ladder_half_lop": h_lop,
            "sandwich_days": sandwich.get(uid, 0.0),
            "request_lop_days": req_lop.get(uid, 0.0),
            "total_deductible_days": round(total_deductible, 2),
            "proration": proration,
            "encashable_pl_days": 0.0,  # filled by the December close
            "carried_adjustment_days": round(cu["days"], 2),
            "carried_notes": " · ".join(cu["notes"]),
        })
    out.sort(key=lambda r: (r["employee"] or "").lower())
    return out


def _encash_december(db: Session, month_start: date, snapshot: list, actor_id: Optional[str]) -> int:
    """Closing December converts each person's remaining PL balance to an
    encashment ledger entry — the January payout (Q1). Computed here, from
    frozen numbers, never by the Jan-1 clock (audit fix, 30 Aug)."""
    pl = _pl_type(db)
    if not pl:
        return 0
    year = month_start.year
    by_uid = {row["user_id"]: row for row in snapshot}
    n = 0
    for bal in db.query(LeaveBalance).filter(
        LeaveBalance.leave_type_id == pl.id, LeaveBalance.year == year,
    ).all():
        remainder = round(float(bal.entitled or 0) + float(bal.carried_forward or 0)
                          - float(bal.used or 0), 2)
        if remainder <= 0:
            continue
        row = write_entry(
            db, user_id=bal.user_id, leave_type_id=pl.id, year=year,
            kind="encashment", days=-remainder,
            note=f"Unused {year} balance → January payroll payout",
            actor_id=actor_id, entry_date=_month_end(month_start),
            dedupe_key=f"encash:{bal.user_id}:{year}",
        )
        if row is None:
            continue
        sync_entitled_from_ledger(db, bal)
        if bal.user_id in by_uid:
            by_uid[bal.user_id]["encashable_pl_days"] = remainder
        notify(
            db, user_ids=[bal.user_id], actor_id=None, kind="leave_encashed",
            title=f"{remainder:g} unused PL day(s) → January payout",
            body=(f"Your unused {year} paid-leave balance of {remainder:g} day(s) "
                  "was encashed and will be paid out in the January payroll."),
            also_email=True,
            party_targets={"employee": [bal.user_id]},
            email_context={"leave_type": pl.name, "days": f"{remainder:g}"},
            email_link_path="/admin/attendance",
            email_dedupe_key=f"leave-encashed:{bal.user_id}:{year}",
            in_app_dedupe_window_hours=20,
            bd_copy=False,
        )
        n += 1
    return n


def _csv_body(snapshot: list) -> str:
    from app.services.csv_export import to_csv
    rows = [[row.get(h, "") for h in CSV_HEADERS] for row in snapshot]
    return to_csv(list(CSV_HEADERS), rows)


def _email_export(db: Session, state: AttendanceMonth, month_label: str) -> dict:
    from app.config import get_settings
    from app.services import s3 as s3svc
    settings = get_settings()
    from app.services.email_outbox import queue_email

    recipients_csv = (getattr(settings, "payroll_report_recipients", "") or "").strip()
    recipients = [r.strip() for r in recipients_csv.split(",") if r.strip()]
    if not recipients:
        return {"emailed": 0, "reason": "no payroll recipients configured"}

    version = state.export_version
    csv_body = _csv_body(state.snapshot or [])
    suffix = f"-v{version}" if version > 1 else ""
    csv_name = f"attendance-{state.month}{suffix}.csv"
    attachments = None
    try:
        key = s3svc.make_key("attendance-close", state.month, csv_name)
        s3svc.put_object_bytes(key, csv_body.encode("utf-8"), "text/csv")
        attachments = [{"name": csv_name, "s3_key": key, "content_type": "text/csv"}]
        text = (f"{month_label} attendance is closed. The payroll CSV is attached."
                + (f" This is export v{version} — it supersedes the earlier one." if version > 1 else ""))
    except Exception:
        log.warning("attendance close: CSV upload failed, inlining", exc_info=True)
        text = f"{month_label} attendance is closed.\n\n--- CSV ---\n{csv_body}"

    subject = f"[Payroll] {month_label} attendance{f' · v{version}' if version > 1 else ''}"
    for r in recipients:
        queue_email(
            db, kind="payroll_export_ready", to_email=r, subject=subject,
            html=f"<p>{text}</p>", text=text, audience="system", attachments=attachments,
            dedupe_key=f"att-export:{state.month}:v{version}:{r}",
        )
    return {"emailed": len(recipients), "version": version}


def close_month(db: Session, month_iso: str, actor_id: str) -> dict:
    month_start = datetime.strptime(month_iso, "%Y-%m").date().replace(day=1)
    end = _month_end(month_start)
    today = _ist_today()
    if end >= today:
        raise ValueError("A month can only be closed after it ends")

    state = month_state(db, month_iso)
    if state and state.status == "closed":
        raise ValueError("Month is already closed — re-open it first")

    # Final derive pass so the freeze captures the last edits.
    derive_window(db, start=month_start, end=end)
    ladder = grade_hours_ladder(db, month_start, actor_id)
    snapshot = build_snapshot(db, month_start, ladder)

    if not state:
        state = AttendanceMonth(month=month_iso)
        db.add(state)
    state.status = "closed"
    state.snapshot = snapshot
    state.export_version = int(state.export_version or 0) + 1
    state.closed_by = actor_id
    state.closed_at = datetime.now(timezone.utc)

    encashed = 0
    if month_start.month == 12:
        encashed = _encash_december(db, month_start, snapshot, actor_id)
        state.snapshot = snapshot  # encashable columns filled in place

    db.query(AttendanceDay).filter(
        AttendanceDay.day >= month_start, AttendanceDay.day <= end,
    ).update({"finalized": True, "provisional": False}, synchronize_session=False)

    month_label = month_start.strftime("%B %Y")
    emailed = _email_export(db, state, month_label)

    hr_ids = [u for u in _hr_user_ids(db) if u]
    if hr_ids:
        notify(
            db, user_ids=hr_ids, actor_id=actor_id, kind="payroll_export_ready",
            title=f"{month_label} closed — payroll CSV sent"
                  + (f" (v{state.export_version})" if state.export_version > 1 else ""),
            body=(f"{len(snapshot)} people · ladder graded {ladder['graded_half']} half-day(s) · "
                  f"{len(ladder['flagged'])} under-3h day(s) flagged"
                  + (f" · {encashed} encashment(s)" if encashed else "")),
            payload={"month": month_iso},
            also_email=False,
            party_targets={"hr": hr_ids},
            in_app_dedupe_window_hours=1,
            bd_copy=False,
        )
    db.commit()
    return {
        "month": month_iso, "version": state.export_version,
        "people": len(snapshot), "ladder": {k: ladder[k] for k in ("graded_half",)},
        "flagged": len(ladder["flagged"]), "encashed": encashed, **emailed,
    }


def reopen_month(db: Session, month_iso: str, actor_id: str, reason: str) -> dict:
    month_start = datetime.strptime(month_iso, "%Y-%m").date().replace(day=1)
    end = _month_end(month_start)
    state = month_state(db, month_iso)
    if not state or state.status != "closed":
        raise ValueError("Month is not closed")
    today = _ist_today()
    payroll_date = (end + timedelta(days=1)).replace(day=PAYROLL_DAY)
    if today > payroll_date:
        raise ValueError(
            f"Payroll ran on {payroll_date.isoformat()} — the month is immutable now. "
            "Late corrections carry to next month's export.")
    if not (reason or "").strip():
        raise ValueError("A reason is required to re-open a closed month")

    state.status = "open"
    state.reopened_by = actor_id
    state.reopened_at = datetime.now(timezone.utc)
    state.reopen_reason = reason.strip()
    db.query(AttendanceDay).filter(
        AttendanceDay.day >= month_start, AttendanceDay.day <= end,
    ).update({"finalized": False}, synchronize_session=False)
    db.commit()
    return {"month": month_iso, "status": "open", "next_export_version": state.export_version + 1}


# What a verdict deducts from pay (the shadow diff speaks in these units).
_DEDUCT = {"absent": 1.0, "leave_unpaid": 1.0, "half_day": 0.5}


def reconcile_closed_months(db: Session) -> dict:
    """Nightly: a closed month's days stay timesheet-editable for ~2 weeks —
    shadow-recompute them, diff against the frozen verdicts, and record the
    payroll deltas as carried adjustments on the closed month (surfaced on the
    NEXT month's export). Frozen rows are never rewritten; overrides win."""
    from app.services.attendance import (
        _holiday_days, _leave_by_user_day, _noted_ids_by_day, _population, _verdict,
    )

    today = _ist_today()
    horizon = (today - timedelta(days=25)).strftime("%Y-%m")
    states = (
        db.query(AttendanceMonth)
        .filter(AttendanceMonth.status == "closed", AttendanceMonth.month >= horizon)
        .all()
    )
    changed = 0
    for state in states:
        month_start = datetime.strptime(state.month, "%Y-%m").date().replace(day=1)
        end = _month_end(month_start)
        if end >= today:
            continue
        users = {u.id: u for u in _population(db)}
        noted = _noted_ids_by_day(db, month_start, end)
        hols = _holiday_days(db, month_start, end)
        leave_map = _leave_by_user_day(db, month_start, end)
        hours = _day_hours(db, max(month_start, CUTOVER), end) if end >= CUTOVER else {}
        frozen = (
            db.query(AttendanceDay)
            .filter(
                AttendanceDay.day >= month_start, AttendanceDay.day <= end,
                AttendanceDay.finalized.is_(True),
                AttendanceDay.decided_by != "override",
            )
            .all()
        )
        carried = list(state.carried or [])
        seen = {(c["user_id"], c["day"]) for c in carried}
        for r in frozen:
            if (r.user_id, r.day.isoformat()) in seen:
                continue
            status, _, _, _ = _verdict(
                r.user_id, r.day, noted.get(r.day, set()), hols, leave_map)
            # Post-cutover noted days re-grade on the ladder, so an hours edit
            # after the 7th lands here — next month's payroll, never this one's.
            if status == "present" and r.day >= CUTOVER:
                h = hours.get((r.user_id, r.day), 0.0)
                if 3 <= h < 6:
                    status = "half_day"
            if status == r.status:
                continue
            delta = _DEDUCT.get(r.status, 0.0) - _DEDUCT.get(status, 0.0)
            u = users.get(r.user_id)
            label = (u.name or u.email) if u else r.user_id[:8]
            note = (f"{r.day.isoformat()}: {r.status} → {status}, edited after close"
                    + (f" ({delta:+g} payable day{'s' if abs(delta) != 1 else ''})" if delta else ""))
            carried.append({
                "user_id": r.user_id, "day": r.day.isoformat(),
                "from": r.status, "to": status,
                "delta_days": delta, "note": note,
            })
            seen.add((r.user_id, r.day.isoformat()))
            changed += 1
            notify(
                db, user_ids=[r.user_id], actor_id=None,
                kind="attendance_carried_adjustment",
                title=f"{r.day.strftime('%b %-d')} corrected after the close",
                body=(f"Your {r.day.strftime('%b %-d')} changed from {r.status} to "
                      f"{status} after {month_start.strftime('%B')} was closed. The "
                      "correction rides next month's payroll — this month's numbers "
                      "already went out."),
                payload={"day": r.day.isoformat(), "from": r.status, "to": status},
                also_email=True,
                party_targets={"employee": [r.user_id]},
                email_context={"days": r.day.strftime("%b %-d"),
                               "count": "1", "month": month_start.strftime("%B %Y")},
                email_link_path="/admin/attendance",
                email_dedupe_key=f"att-carried:{r.user_id}:{r.day.isoformat()}",
                in_app_dedupe_window_hours=20,
                bd_copy=False,
            )
        if carried != (state.carried or []):
            state.carried = carried
    if changed:
        db.commit()
    return {"carried_adjustments": changed}


def preview_close(db: Session, month_iso: str) -> dict:
    """Dry-run of Close for the confirm modal: what the ladder would grade and
    what becomes LOP — zero writes, so HR sees payroll consequences before the
    freeze, not in the emailed CSV after."""
    from app.services.leave import get_or_create_balance, available_days  # lazy

    month_start = datetime.strptime(month_iso, "%Y-%m").date().replace(day=1)
    end = _month_end(month_start)
    rows = (
        db.query(AttendanceDay)
        .filter(AttendanceDay.day >= month_start, AttendanceDay.day <= end,
                AttendanceDay.finalized.is_(False))
        .all()
    )
    ladder_start = max(month_start, CUTOVER)
    hours = _day_hours(db, ladder_start, end) if ladder_start <= end else {}
    per: dict = {}
    for r in rows:
        u = per.setdefault(r.user_id, {"absent": 0.0, "half_pl": 0.0, "half_lop": 0.0, "flagged": 0})
        if r.status == "absent":
            u["absent"] += 1
        elif (r.status == "present" and r.decided_by == "derived" and r.day >= ladder_start):
            h = hours.get((r.user_id, r.day), 0.0)
            if 3 <= h < 6:
                u["half_pl" if _pl_available(db, r.user_id, r.day.year,
                                             get_or_create_balance, available_days) else "half_lop"] += 0.5
            elif h < 3:
                u["flagged"] += 1
    users = {u.id: u for u in db.query(User).filter(User.id.in_(per.keys())).all()} if per else {}
    people = [
        {"name": (users[uid].name or users[uid].email) if uid in users else uid[:8], **c}
        for uid, c in per.items()
        if c["absent"] or c["half_pl"] or c["half_lop"] or c["flagged"]
    ]
    people.sort(key=lambda r: -(r["absent"] + r["half_pl"] + r["half_lop"]))
    return {
        "month": month_iso,
        "absent_lop_days": sum(c["absent"] for c in per.values()),
        "ladder_half_pl": sum(c["half_pl"] for c in per.values()),
        "ladder_half_lop": sum(c["half_lop"] for c in per.values()),
        "flagged_days": sum(c["flagged"] for c in per.values()),
        "people": people[:30],
    }


def _pl_available(db, user_id, year, get_bal, avail) -> bool:
    pl = _pl_type(db)
    if not pl:
        return False
    return avail(get_bal(db, user_id, pl.id, year)) >= 0.5
