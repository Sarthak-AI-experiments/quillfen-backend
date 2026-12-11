"""Leave-management business logic.

Computes working days (excluding weekends + holidays), routes approvers based
on policy + manager hierarchy, applies decisions, and keeps balances in sync.
"""
from datetime import date, timedelta, datetime, timezone
from typing import Optional, Tuple, List
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.models.user import User
from app.models.permission import Profile
from app.models.leave import (
    LeaveType, LeaveBalance, LeaveRequest, LeaveRequestStep,
    Holiday, LeaveLedgerEntry,
)


def pending_notification_targets(db: Session, req: LeaveRequest) -> List[str]:
    """Recipient list for a pending-leave email: L1, L2, applicant's secondary
    manager, and every active Administrator. Deduped and excluding the applicant.

    Used by both the initial 'leave applied' email and the daily reminder."""
    targets: set[str] = set()
    if req.l1_approver_id:
        targets.add(req.l1_approver_id)
    applicant = db.query(User).filter(User.id == req.user_id).first()
    if applicant and applicant.secondary_manager_id:
        targets.add(applicant.secondary_manager_id)

    # Administrators and HR-profile users (Q4: HR is always in the approver
    # set) both hear about pending leave.
    profile_ids = [p[0] for p in db.query(Profile.id).filter(
        Profile.name.in_(("Administrator", "HR", "Human Resources"))).all()]
    if profile_ids:
        extra_ids = db.query(User.id).filter(
            User.profile_id.in_(profile_ids),
            User.active == True,  # noqa: E712
        ).all()
        targets.update(uid for (uid,) in extra_ids)

    targets.discard(req.user_id)
    return list(targets)


def is_hr_user(db: Session, user_id: str) -> bool:
    """Q4: HR-profile users are always in the approver set."""
    row = (
        db.query(User.id)
        .join(Profile, User.profile_id == Profile.id)
        .filter(User.id == user_id, User.active == True,  # noqa: E712
                Profile.name.in_(("HR", "Human Resources")))
        .first()
    )
    return row is not None


def working_days(db: Session, start: date, end: date, half_day: bool) -> float:
    """Days strictly between start and end (inclusive), minus weekends + holidays.

    Half-day flips total to 0.5 (half-day requests must have start==end).
    """
    if end < start:
        raise ValueError("end_date must be >= start_date")
    if half_day:
        if start != end:
            raise ValueError("half-day request must be a single date")
        # If the day is a weekend or holiday, no leave is consumed.
        if _is_off_day(db, start):
            return 0
        return 0.5

    holiday_set = {
        h.date
        for h in db.query(Holiday).filter(Holiday.date >= start, Holiday.date <= end).all()
        if not h.optional
    }
    days = 0
    cur = start
    while cur <= end:
        if cur.weekday() < 5 and cur not in holiday_set:
            days += 1
        cur += timedelta(days=1)
    return float(days)


def _is_off_day(db: Session, d: date) -> bool:
    if d.weekday() >= 5:
        return True
    h = db.query(Holiday).filter(Holiday.date == d, Holiday.optional == False).first()  # noqa: E712
    return h is not None


def _prorated_entitlement(
    annual_quota: float,
    hire_date: Optional[date],
    year: int,
) -> float:
    """Pro-rate a paid-leave annual quota by the months remaining from `hire_date`.

    The hire month counts only if the employee joined on or before the 7th —
    joining on the 8th or later forfeits that month's accrual credit (the
    policy rule; the code said 10 until 2026-08-30).
    Returns the full annual quota when the user joined before the balance year
    (or has no hire_date on file).
    """
    if not hire_date or hire_date.year < year:
        return float(annual_quota)
    if hire_date.year > year:
        return 0.0
    start_month = hire_date.month if hire_date.day <= 7 else hire_date.month + 1
    if start_month > 12:
        return 0.0
    months_credited = 12 - start_month + 1
    return round(float(annual_quota) * months_credited / 12.0, 2)


def get_or_create_balance(db: Session, user_id: str, leave_type_id: str, year: int) -> LeaveBalance:
    bal = (
        db.query(LeaveBalance)
        .filter(
            LeaveBalance.user_id == user_id,
            LeaveBalance.leave_type_id == leave_type_id,
            LeaveBalance.year == year,
        )
        .first()
    )
    if bal:
        return bal
    lt = db.query(LeaveType).filter(LeaveType.id == leave_type_id).first()
    annual = float(lt.default_annual_quota) if lt else 0.0
    if lt and lt.accrual == "monthly" and lt.kind == "leave" and lt.paid:
        # Ledger-authoritative (Phase 2): entitlement arrives as monthly
        # grants from the accrual engine, never seeded upfront. Opening
        # balances are HR adjustments through the ledger.
        entitled = 0.0
    elif lt and lt.kind == "leave" and lt.paid:
        user = db.query(User).filter(User.id == user_id).first()
        entitled = _prorated_entitlement(annual, user.hire_date if user else None, year)
    else:
        entitled = annual
    bal = LeaveBalance(
        user_id=user_id,
        leave_type_id=leave_type_id,
        year=year,
        entitled=entitled,
    )
    db.add(bal)
    db.commit()
    db.refresh(bal)
    return bal


def available_days(bal: LeaveBalance) -> float:
    return float(bal.entitled or 0) + float(bal.carried_forward or 0) - float(bal.used or 0) - float(bal.pending or 0)


def resolve_approver(db: Session, applicant: User) -> Optional[str]:
    """Single-step approvals (Zoho-style L1/L2 engine removed 2026-08-30):
    the approver is the applicant's manager; HR-profile users and admins can
    always decide regardless (Q4)."""
    return applicant.manager_id


def _first_user_on_profile(db: Session, profile_name: Optional[str]) -> Optional[str]:
    """Look up any active user whose profile matches the given profile name."""
    from app.models.permission import Profile
    if not profile_name:
        return None
    pid = db.query(Profile.id).filter(Profile.name == profile_name).scalar()
    if not pid:
        return None
    user = db.query(User).filter(User.profile_id == pid, User.active == True).first()  # noqa: E712
    return user.id if user else None


def count_leave_days(
    db: Session,
    user_id: str,
    start: date,
    end: date,
    half_day: bool = False,
    exclude_request_id: Optional[str] = None,
) -> dict:
    """Sandwich-aware day count (Phase 2, market-standard bracket).

    base = working days in the range (the old behaviour). sandwich = every
    maximal weekend/holiday stretch whose bracketing working days are BOTH
    leave days — across the person's whole approved calendar, never a single
    request, so split Friday/Monday applications cannot dodge it. The charge
    lands here only when this request completes the bracket; a bracket two
    older requests already formed was charged when its second side was
    approved. Half-days never bracket (Q3)."""
    base = working_days(db, start, end, half_day)
    if half_day:
        return {"base": base, "sandwich": 0.0, "total": base, "breakdown": []}

    w_start, w_end = start - timedelta(days=10), end + timedelta(days=10)
    hol = {
        h.date for h in db.query(Holiday).filter(
            Holiday.date >= w_start, Holiday.date <= w_end,
            Holiday.optional == False,  # noqa: E712
        ).all()
    }

    def is_off(d: date) -> bool:
        return d.weekday() >= 5 or d in hol

    # The person's existing approved full-day leave days (WFH is a present
    # day and half-days never bracket — both excluded).
    others = (
        db.query(LeaveRequest)
        .join(LeaveType, LeaveRequest.leave_type_id == LeaveType.id)
        .filter(
            LeaveRequest.user_id == user_id,
            LeaveRequest.status == "approved",
            LeaveRequest.deleted_at.is_(None),
            LeaveRequest.half_day == False,  # noqa: E712
            LeaveType.kind != "wfh",
            LeaveRequest.start_date <= w_end,
            LeaveRequest.end_date >= w_start,
        )
        .all()
    )
    existing: dict = {}
    for r in others:
        if exclude_request_id and r.id == exclude_request_id:
            continue
        d = max(r.start_date, w_start)
        while d <= min(r.end_date, w_end):
            if not is_off(d):
                existing[d] = r.id
            d += timedelta(days=1)

    new_days = set()
    d = start
    while d <= end:
        if not is_off(d):
            new_days.add(d)
        d += timedelta(days=1)

    covered = set(existing) | new_days
    sandwich = 0.0
    breakdown: list = []
    d = w_start
    while d <= w_end:
        if not is_off(d):
            d += timedelta(days=1)
            continue
        run = [d]
        while run[-1] + timedelta(days=1) <= w_end and is_off(run[-1] + timedelta(days=1)):
            run.append(run[-1] + timedelta(days=1))
        a, b = run[0] - timedelta(days=1), run[-1] + timedelta(days=1)
        if a >= w_start and a in covered and b in covered:
            completes = (a in new_days) or (b in new_days)
            if completes:
                sandwich += float(len(run))
                other = None
                if a not in new_days:
                    other = existing.get(a)
                elif b not in new_days:
                    other = existing.get(b)
                breakdown.append({
                    "days": [x.isoformat() for x in run],
                    "with_request": other,
                })
        d = run[-1] + timedelta(days=1)

    return {
        "base": base,
        "sandwich": sandwich,
        "total": base + sandwich,
        "breakdown": breakdown,
    }


def apply_decision(
    db: Session,
    req: LeaveRequest,
    actor_id: str,
    action: str,
    note: Optional[str] = None,
    custom_fields: Optional[dict] = None,
) -> LeaveRequest:
    """Mutate the request based on an approver action and adjust balances."""
    if req.status != "pending":
        raise ValueError(f"Request is already {req.status}")

    step_label = action
    moved_done = False

    if action == "approve":
        if req.current_step != "l1":
            raise ValueError("Nothing to approve")
        req.current_step = "done"
        req.status = "approved"
        req.decided_at = datetime.now(timezone.utc)
        step_label = "l1_approved"
        moved_done = True
    elif action == "reject":
        step_label = f"{req.current_step}_rejected"
        req.status = "rejected"
        req.current_step = "done"
        req.decided_at = datetime.now(timezone.utc)
    elif action == "request_clarification":
        step_label = "clarification_requested"
    elif action == "add_note":
        step_label = "note_added"
    else:
        raise ValueError(f"Unknown action: {action}")

    db.add(LeaveRequestStep(
        request_id=req.id,
        step=step_label,
        actor_id=actor_id,
        note=note,
        custom_fields=custom_fields or {},
    ))

    # Balance reconciliation
    if moved_done and req.status == "approved":
        settle_approved_request(db, req, actor_id)
    elif req.status == "rejected":
        bal = get_or_create_balance(db, req.user_id, req.leave_type_id, req.start_date.year)
        bal.pending = max(0.0, float(bal.pending) - float(req.total_days))

    db.commit()
    db.refresh(req)
    return req


def settle_approved_request(db: Session, req: LeaveRequest, actor_id: Optional[str], release_pending: bool = True) -> None:
    """The moment a request becomes approved: recount sandwich against the
    full calendar (the completing request carries the charge — Q2), split
    covered vs LOP (warn-don't-block: excess is unpaid, never rejected), move
    pending → used for the covered part, and write the ledger consumption."""
    from app.services.leave_ledger import write_entry  # lazy: avoid cycle

    lt = db.query(LeaveType).filter(LeaveType.id == req.leave_type_id).first()
    old_total = float(req.total_days or 0)
    counted = count_leave_days(
        db, req.user_id, req.start_date, req.end_date, req.half_day,
        exclude_request_id=req.id,
    )
    req.total_days = counted["total"]
    req.sandwich_days = counted["sandwich"]
    req.day_breakdown = counted["breakdown"] or None

    if lt and lt.kind == "wfh":
        return  # WFH is a present day — no balance, no ledger (Q6)

    bal = get_or_create_balance(db, req.user_id, req.leave_type_id, req.start_date.year)
    if release_pending:
        bal.pending = max(0.0, float(bal.pending) - old_total)
    total = float(req.total_days)
    if lt and lt.paid and not lt.allow_negative:
        avail = available_days(bal)
        covered = min(total, max(avail, 0.0))
        lop = round(total - covered, 2)
    else:
        covered, lop = total, 0.0
    req.lop_days = lop
    bal.used = float(bal.used) + covered

    note = f"Leave {req.start_date.isoformat()} → {req.end_date.isoformat()}"
    if counted["sandwich"]:
        others = sorted({b.get("with_request") for b in counted["breakdown"] if b.get("with_request")})
        note += f" — incl. {counted['sandwich']:g} sandwiched weekend/holiday day(s)"
        if others:
            note += f" (bracket completed with request {', '.join(o[:8] for o in others)})"
    if lop:
        note += f" · {lop:g} day(s) beyond balance → unpaid (LOP)"
    write_entry(
        db, user_id=req.user_id, leave_type_id=req.leave_type_id,
        year=req.start_date.year, kind="consumption", days=-covered,
        note=note, request_id=req.id, actor_id=actor_id,
        entry_date=req.start_date,
    )



def _unwind_sandwiches_referencing(db: Session, cancelled: LeaveRequest, actor_id: Optional[str]) -> None:
    """Cancelling one side of a sandwich auto-reverses the bracket charge the
    OTHER request carried (Q2). Recompute every approved request whose
    breakdown named the cancelled one; the freed days come back off LOP first
    (unpaid days vanish before balance-consuming ones)."""
    from app.services.leave_ledger import write_entry  # lazy: avoid cycle

    others = (
        db.query(LeaveRequest)
        .filter(
            LeaveRequest.user_id == cancelled.user_id,
            LeaveRequest.status == "approved",
            LeaveRequest.deleted_at.is_(None),
            LeaveRequest.id != cancelled.id,
            LeaveRequest.day_breakdown.isnot(None),
        )
        .all()
    )
    for o in others:
        refs = {b.get("with_request") for b in (o.day_breakdown or [])}
        if cancelled.id not in refs:
            continue
        counted = count_leave_days(
            db, o.user_id, o.start_date, o.end_date, o.half_day,
            exclude_request_id=o.id,
        )
        delta = float(o.total_days) - counted["total"]
        if delta <= 0:
            continue
        old_lop = float(o.lop_days or 0)
        new_lop = max(0.0, old_lop - delta)
        used_back = delta - (old_lop - new_lop)
        o.total_days = counted["total"]
        o.sandwich_days = counted["sandwich"]
        o.day_breakdown = counted["breakdown"] or None
        o.lop_days = new_lop
        if used_back > 0:
            bal2 = get_or_create_balance(db, o.user_id, o.leave_type_id, o.start_date.year)
            bal2.used = max(0.0, float(bal2.used) - used_back)
            write_entry(
                db, user_id=o.user_id, leave_type_id=o.leave_type_id,
                year=o.start_date.year, kind="adjustment", days=used_back,
                note=(f"Sandwich reversed — request {cancelled.id[:8]} cancelled; "
                      f"{delta:g} bracketed day(s) no longer count"),
                request_id=o.id, actor_id=actor_id,
            )


def withdraw_or_cancel(db: Session, req: LeaveRequest, actor_id: str, note: Optional[str] = None) -> LeaveRequest:
    """Applicant withdraws (still pending) or cancels (already approved)."""
    if req.status not in ("pending", "approved"):
        raise ValueError(f"Cannot withdraw a {req.status} request")
    from app.services.leave_ledger import write_entry  # lazy: avoid cycle

    bal = get_or_create_balance(db, req.user_id, req.leave_type_id, req.start_date.year)
    if req.status == "pending":
        new_status = "withdrawn"
        bal.pending = max(0.0, float(bal.pending) - float(req.total_days))
    else:
        new_status = "cancelled"
        covered = max(0.0, float(req.total_days) - float(req.lop_days or 0))
        bal.used = max(0.0, float(bal.used) - covered)
        if covered:
            write_entry(
                db, user_id=req.user_id, leave_type_id=req.leave_type_id,
                year=req.start_date.year, kind="reversal", days=covered,
                note=f"Cancelled leave {req.start_date.isoformat()} → {req.end_date.isoformat()}",
                request_id=req.id, actor_id=actor_id,
            )

    req.status = new_status
    req.current_step = "done"
    if new_status == "cancelled":
        db.flush()  # the recount below must see this request as cancelled
        _unwind_sandwiches_referencing(db, req, actor_id)
    db.add(LeaveRequestStep(
        request_id=req.id, step=new_status, actor_id=actor_id, note=note,
    ))
    db.commit()
    db.refresh(req)
    return req
