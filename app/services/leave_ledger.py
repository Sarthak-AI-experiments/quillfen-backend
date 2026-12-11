"""Leave ledger — grants, consumption and adjustments as events (Phase 2).

The rules this encodes (Satish, 2026-08-30):
  - 1 PL accrues per month (annual quota ÷ 12), Jan–Dec cycle.
  - Joined on or before the 7th → that month's grant; the 8th or later → next
    month is the first grant.
  - Exit mid-month (exit_date before the month's last day) → that month's
    grant is clawed back with a `reversal` entry, written by the nightly
    reconcile the moment exit_date lands.
  - Unused PLs accumulate all year and encash at December's Close (Phase 3
    writes the `encashment` entries).

For monthly-accrual paid leave types the ledger is AUTHORITATIVE:
LeaveBalance.entitled is recomputed as the ledger's grant-side sum
(accrual + adjustment + reversal + encashment) so every legacy reader keeps
working. HR's upsert/import paths write the delta through here too.
"""
import uuid
from calendar import monthrange
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.models.leave import LeaveBalance, LeaveLedgerEntry, LeaveType
from app.models.user import User
from app.services.notifications import notify

GRANT_SIDE_KINDS = ("accrual", "adjustment", "reversal", "encashment")


def _ist_today() -> date:
    return (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).date()


def _month_end(month_start: date) -> date:
    return date(month_start.year, month_start.month, monthrange(month_start.year, month_start.month)[1])


def write_entry(
    db: Session, *, user_id: str, leave_type_id: str, year: int, kind: str,
    days: float, note: str, request_id: Optional[str] = None,
    actor_id: Optional[str] = None, entry_date: Optional[date] = None,
    dedupe_key: Optional[str] = None,
) -> Optional[LeaveLedgerEntry]:
    """Append one event. A dedupe_key that already exists is a silent no-op —
    that is what makes the jobs re-runnable."""
    if dedupe_key:
        db.flush()
        exists = db.query(LeaveLedgerEntry.id).filter(
            LeaveLedgerEntry.dedupe_key == dedupe_key).first()
        if exists:
            return None
    row = LeaveLedgerEntry(
        user_id=user_id, leave_type_id=leave_type_id, year=year, kind=kind,
        days=float(days), note=note, request_id=request_id, actor_id=actor_id,
        entry_date=entry_date or _ist_today(), dedupe_key=dedupe_key,
    )
    db.add(row)
    return row


def grant_side_sum(db: Session, user_id: str, leave_type_id: str, year: int) -> float:
    db.flush()  # pending write_entry rows must be visible (session is autoflush=False)
    rows = db.query(LeaveLedgerEntry.days).filter(
        LeaveLedgerEntry.user_id == user_id,
        LeaveLedgerEntry.leave_type_id == leave_type_id,
        LeaveLedgerEntry.year == year,
        LeaveLedgerEntry.kind.in_(GRANT_SIDE_KINDS),
    ).all()
    return float(sum(r[0] for r in rows))


def sync_entitled_from_ledger(db: Session, bal: LeaveBalance) -> None:
    """For ledger-authoritative types: entitled := grant-side sum. The cache
    column stays readable by every legacy surface."""
    bal.entitled = grant_side_sum(db, bal.user_id, bal.leave_type_id, bal.year)
    bal.carried_forward = 0.0  # folded into the opening adjustment


def is_ledger_type(lt: LeaveType) -> bool:
    return lt.accrual == "monthly" and lt.kind == "leave" and bool(lt.paid)


def statement(db: Session, user_id: str, year: int,
              leave_type_id: Optional[str] = None) -> dict:
    q = db.query(LeaveLedgerEntry).filter(
        LeaveLedgerEntry.user_id == user_id, LeaveLedgerEntry.year == year)
    if leave_type_id:
        q = q.filter(LeaveLedgerEntry.leave_type_id == leave_type_id)
    rows = q.order_by(LeaveLedgerEntry.entry_date, LeaveLedgerEntry.created_at).all()
    out, running = [], 0.0
    for r in rows:
        running += float(r.days)
        out.append({
            "id": r.id, "date": r.entry_date.isoformat(), "kind": r.kind,
            "days": float(r.days), "balance": round(running, 2),
            "note": r.note or "", "request_id": r.request_id,
            "leave_type_id": r.leave_type_id,
        })
    return {"year": year, "entries": out, "balance": round(running, 2)}


def _eligible_for_grant(u: User, month_start: date) -> bool:
    m_end = _month_end(month_start)
    if u.hire_date:
        if u.hire_date > m_end:
            return False
        if (u.hire_date.year, u.hire_date.month) == (month_start.year, month_start.month) and u.hire_date.day > 7:
            return False  # joined after the 7th — first grant next month
    if u.exit_date and u.exit_date < m_end:
        return False  # exits mid-month — not eligible for this month
    return True


def run_monthly_accrual(db: Session, month_start: Optional[date] = None) -> dict:
    """1st of the month: +quota/12 per eligible user per monthly-accrual paid
    leave type. Idempotent via dedupe keys; safe to re-run."""
    month_start = (month_start or _ist_today()).replace(day=1)
    year = month_start.year
    types = db.query(LeaveType).filter(
        LeaveType.deleted_at.is_(None), LeaveType.active.is_(True),
        LeaveType.accrual == "monthly", LeaveType.kind == "leave",
        LeaveType.paid.is_(True),
    ).all()
    if not types:
        return {"granted": 0, "reason": "no monthly-accrual paid leave types"}

    from app.services.leave import get_or_create_balance  # lazy: avoid cycle

    users = db.query(User).filter(User.active.is_(True)).all()
    granted = 0
    notified: dict = {}
    for lt in types:
        per_month = float(lt.default_annual_quota or 0) / 12.0
        if per_month <= 0:
            continue
        for u in users:
            if not _eligible_for_grant(u, month_start):
                continue
            row = write_entry(
                db, user_id=u.id, leave_type_id=lt.id, year=year,
                kind="accrual", days=per_month,
                note=f"Monthly grant — {month_start.strftime('%B %Y')}",
                entry_date=month_start,
                dedupe_key=f"accrual:{u.id}:{lt.id}:{month_start.strftime('%Y-%m')}",
            )
            if row is None:
                continue  # already granted (re-run)
            bal = get_or_create_balance(db, u.id, lt.id, year)
            sync_entitled_from_ledger(db, bal)
            granted += 1
            avail = float(bal.entitled) - float(bal.used or 0) - float(bal.pending or 0)
            notified.setdefault(u.id, []).append((lt, per_month, avail))
    db.commit()

    sent = 0
    for uid, grants in notified.items():
        lt, days, avail = grants[0]
        sent += notify(
            db, user_ids=[uid], actor_id=None, kind="leave_accrued",
            title=f"+{days:g} {lt.code} — balance {avail:g}",
            body=f"Your {month_start.strftime('%B')} {lt.name} accrued. Unused days accumulate and pay out in January.",
            payload={"month": month_start.strftime("%Y-%m")},
            also_email=True,
            party_targets={"employee": [uid]},
            email_context={"leave_type": lt.name, "days": f"{days:g}",
                           "balance": f"{avail:g}",
                           "month": month_start.strftime("%B %Y")},
            email_link_path="/admin/attendance",
            email_dedupe_key=f"leave-accrued:{uid}:{month_start.strftime('%Y-%m')}",
            in_app_dedupe_window_hours=20,
            email_batch_minutes=30,
            bd_copy=False,
        )
    db.commit()
    return {"granted": granted, "notified": sent, "month": month_start.strftime("%Y-%m")}


def reconcile_exit_reversals(db: Session) -> dict:
    """Nightly: claw back the exit month's grant once exit_date lands, plus
    any grant for months that start after the exit. Idempotent."""
    from app.services.leave import get_or_create_balance  # lazy: avoid cycle

    users = db.query(User).filter(User.exit_date.isnot(None)).all()
    reversed_n = 0
    for u in users:
        grants = db.query(LeaveLedgerEntry).filter(
            LeaveLedgerEntry.user_id == u.id,
            LeaveLedgerEntry.kind == "accrual",
        ).all()
        for g in grants:
            m_start = g.entry_date.replace(day=1)
            m_end = _month_end(m_start)
            claw = (u.exit_date < m_end)  # mid-month exit or post-exit grant
            if not claw:
                continue
            row = write_entry(
                db, user_id=u.id, leave_type_id=g.leave_type_id, year=g.year,
                kind="reversal", days=-float(g.days),
                note=f"Exit {u.exit_date.isoformat()} — {m_start.strftime('%B %Y')} grant reversed",
                entry_date=u.exit_date,
                dedupe_key=f"exit-reversal:{u.id}:{g.leave_type_id}:{m_start.strftime('%Y-%m')}",
            )
            if row is None:
                continue
            bal = get_or_create_balance(db, u.id, g.leave_type_id, g.year)
            sync_entitled_from_ledger(db, bal)
            reversed_n += 1
    if reversed_n:
        db.commit()
    return {"exit_reversals": reversed_n}


def record_admin_adjustment(db: Session, *, user_id: str, leave_type_id: str,
                            year: int, delta: float, actor_id: Optional[str],
                            note: str) -> None:
    """HR set a balance by hand (upsert / CSV import): keep the ledger honest
    with an adjustment for the delta."""
    if abs(delta) < 1e-9:
        return
    write_entry(
        db, user_id=user_id, leave_type_id=leave_type_id, year=year,
        kind="adjustment", days=delta, note=note, actor_id=actor_id,
    )
