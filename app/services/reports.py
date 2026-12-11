"""Read-only report queries. All compute on demand from the existing tables."""
from datetime import datetime, timedelta, timezone
from typing import Optional
from sqlalchemy import func, and_, or_
from sqlalchemy.orm import Session

from app.models.lead import Lead
from app.models.conversion import Conversion
from app.models.cadence import Cadence, CadenceEnrollment, CadenceStepRun
from app.models.message import Message
from app.models.meeting import Meeting
from app.models.task import Task
from app.models.user import User


# Lead states tracked in the funnel (the 12-state machine; deal-only states are
# rolled up under the opportunity reports).
LEAD_STATES = [
    "NEW", "QUALIFIED", "CONTACTED", "IN_FOLLOW_UP", "ENGAGED",
    "MEETING_SCHEDULED", "PROPOSAL_SENT", "NEGOTIATION", "PARKED",
    "CLOSED_WON", "CLOSED_LOST", "DISQUALIFIED",
]
# Stages that count as "advanced past NEW" for funnel rate math.
_ADVANCED = {"QUALIFIED", "CONTACTED", "IN_FOLLOW_UP", "ENGAGED", "MEETING_SCHEDULED",
             "PROPOSAL_SENT", "NEGOTIATION", "CLOSED_WON"}


def _range(from_: Optional[datetime], to: Optional[datetime]) -> tuple[datetime, datetime]:
    end = to or datetime.now(timezone.utc)
    start = from_ or (end - timedelta(days=30))
    return start, end


def funnel(db: Session, *, from_: Optional[datetime], to: Optional[datetime], owner_id: Optional[str]) -> dict:
    start, end = _range(from_, to)
    q = db.query(Lead.state, func.count(Lead.id)).filter(
        Lead.deleted_at.is_(None),
        Lead.created_at >= start,
        Lead.created_at <= end,
    )
    if owner_id:
        q = q.filter(Lead.owner_id == owner_id)
    counts = {s: 0 for s in LEAD_STATES}
    for state, n in q.group_by(Lead.state).all():
        counts[state] = n
    total = sum(counts.values())
    advanced = sum(counts[s] for s in _ADVANCED if s in counts)
    qualified_plus = sum(counts[s] for s in _ADVANCED - {"QUALIFIED"} if s in counts) + counts["QUALIFIED"]
    rates = {}
    if counts["NEW"]:
        rates["new_to_qualified"] = advanced / counts["NEW"] if counts["NEW"] else 0
    if total:
        rates["overall_win_rate"] = counts["CLOSED_WON"] / total
        rates["disqualify_rate"] = counts["DISQUALIFIED"] / total
    return {
        "from": start.isoformat(),
        "to": end.isoformat(),
        "counts": counts,
        "total": total,
        "rates": rates,
    }


def conversions_over_time(
    db: Session, *, from_: Optional[datetime], to: Optional[datetime],
    bucket: str = "day", owner_id: Optional[str] = None,
) -> dict:
    start, end = _range(from_, to)
    trunc = "day" if bucket not in ("day", "week", "month") else bucket
    # Bucketed by creation date; grouped by deal state (the replacement for the
    # old conversion_type dimension).
    bucket_col = func.date_trunc(trunc, Conversion.created_at).label("bucket")

    q = db.query(
        bucket_col,
        Conversion.state,
        Conversion.currency,
        func.count(Conversion.id),
        func.coalesce(func.sum(Conversion.estimated_value), 0),
    ).filter(
        Conversion.deleted_at.is_(None),
        Conversion.created_at >= start,
        Conversion.created_at <= end,
    )
    if owner_id:
        q = q.join(Lead, Lead.id == Conversion.lead_id).filter(Lead.owner_id == owner_id)
    q = q.group_by(bucket_col, Conversion.state, Conversion.currency)
    q = q.order_by(bucket_col.asc())

    rows = []
    for b, state, currency, n, total in q.all():
        rows.append({
            "bucket": b.isoformat() if b else None,
            "state": state,
            "currency": currency,
            "count": int(n),
            "total_value": float(total) if total is not None else 0.0,
        })
    return {"from": start.isoformat(), "to": end.isoformat(), "bucket": trunc, "rows": rows}


def cadence_performance(
    db: Session, *, from_: Optional[datetime], to: Optional[datetime],
) -> dict:
    start, end = _range(from_, to)

    cadences = db.query(Cadence).filter(Cadence.deleted_at.is_(None)).all()
    out = []
    for c in cadences:
        enrollments = db.query(CadenceEnrollment).filter(
            CadenceEnrollment.cadence_id == c.id,
            CadenceEnrollment.started_at >= start,
            CadenceEnrollment.started_at <= end,
        ).all()
        enrollment_ids = [e.id for e in enrollments]

        sent_count = 0
        if enrollment_ids:
            sent_count = db.query(func.count(CadenceStepRun.id)).filter(
                CadenceStepRun.enrollment_id.in_(enrollment_ids),
                CadenceStepRun.status == "sent",
            ).scalar() or 0

        replied_count = sum(1 for e in enrollments if e.paused_reason == "reply")

        won_count = 0
        win_value_by_currency: dict[str, float] = {}
        if enrollment_ids:
            won_count = int(db.query(func.count(Conversion.id)).filter(
                Conversion.cadence_enrollment_id.in_(enrollment_ids),
                Conversion.state == "CLOSED_WON",
                Conversion.deleted_at.is_(None),
            ).scalar() or 0)
            for currency, total in db.query(
                Conversion.currency, func.coalesce(func.sum(Conversion.estimated_value), 0),
            ).filter(
                Conversion.cadence_enrollment_id.in_(enrollment_ids),
                Conversion.state == "CLOSED_WON",
                Conversion.estimated_value.isnot(None),
                Conversion.deleted_at.is_(None),
            ).group_by(Conversion.currency).all():
                if currency:
                    win_value_by_currency[currency] = float(total or 0)

        n_enroll = len(enrollments)
        out.append({
            "cadence_id": c.id,
            "name": c.name,
            "status": c.status,
            "enrollments": n_enroll,
            "emails_sent": int(sent_count),
            "replies": replied_count,
            "reply_rate": (replied_count / n_enroll) if n_enroll else 0,
            "wins": won_count,
            "win_value_by_currency": win_value_by_currency,
            "win_rate": (won_count / n_enroll) if n_enroll else 0,
        })
    out.sort(key=lambda r: r["enrollments"], reverse=True)
    return {"from": start.isoformat(), "to": end.isoformat(), "rows": out}


def owner_leaderboard(
    db: Session, *, from_: Optional[datetime], to: Optional[datetime],
) -> dict:
    """Per-owner: leads, wins, win value rolled up per currency.

    Mixed currencies are kept separate (no FX). The response shape is:
        {
          rows: [
            { user_id, name, email, leads, wins,
              win_value_by_currency: { INR: 1234.0, USD: 567.0 } }
          ]
        }
    """
    start, end = _range(from_, to)

    # Leads owned (created in range)
    leads = dict(
        db.query(Lead.owner_id, func.count(Lead.id))
        .filter(Lead.deleted_at.is_(None), Lead.created_at >= start, Lead.created_at <= end)
        .group_by(Lead.owner_id).all()
    )

    # Wins per owner (count)
    conv_count = dict(
        db.query(Lead.owner_id, func.count(Conversion.id))
        .join(Lead, Lead.id == Conversion.lead_id)
        .filter(
            Conversion.deleted_at.is_(None),
            Conversion.state == "CLOSED_WON",
            Conversion.created_at >= start,
            Conversion.created_at <= end,
        ).group_by(Lead.owner_id).all()
    )

    # Wins per (owner, currency) — value summed; rows with NULL currency or NULL value skipped.
    value_rows = (
        db.query(
            Lead.owner_id,
            Conversion.currency,
            func.coalesce(func.sum(Conversion.estimated_value), 0),
        )
        .join(Lead, Lead.id == Conversion.lead_id)
        .filter(
            Conversion.deleted_at.is_(None),
            Conversion.state == "CLOSED_WON",
            Conversion.estimated_value.isnot(None),
            Conversion.created_at >= start,
            Conversion.created_at <= end,
        )
        .group_by(Lead.owner_id, Conversion.currency)
        .all()
    )
    by_owner_currency: dict[str, dict[str, float]] = {}
    for owner_id, currency, total in value_rows:
        if not owner_id or not currency:
            continue
        by_owner_currency.setdefault(owner_id, {})[currency] = float(total or 0)

    user_ids = set(leads) | set(conv_count) | set(by_owner_currency.keys())
    user_ids.discard(None)
    users = {u.id: u for u in db.query(User).filter(User.id.in_(user_ids)).all()} if user_ids else {}

    out = []
    for uid in user_ids:
        u = users.get(uid)
        out.append({
            "user_id": uid,
            "name": u.name if u else uid,
            "email": u.email if u else None,
            "leads": int(leads.get(uid, 0)),
            "wins": int(conv_count.get(uid, 0)),
            "win_value_by_currency": by_owner_currency.get(uid, {}),
        })
    out.sort(
        key=lambda r: (r["wins"], sum(r["win_value_by_currency"].values())),
        reverse=True,
    )
    return {"from": start.isoformat(), "to": end.isoformat(), "rows": out}


def activity_volume(
    db: Session, *, from_: Optional[datetime], to: Optional[datetime],
) -> dict:
    start, end = _range(from_, to)

    sent = db.query(func.count(Message.id)).filter(
        Message.direction == "outbound",
        or_(Message.sent_at.between(start, end), Message.created_at.between(start, end)),
    ).scalar() or 0
    received = db.query(func.count(Message.id)).filter(
        Message.direction == "inbound",
        or_(Message.received_at.between(start, end), Message.created_at.between(start, end)),
    ).scalar() or 0
    meetings = db.query(func.count(Meeting.id)).filter(
        Meeting.deleted_at.is_(None),
        Meeting.start_at >= start, Meeting.start_at <= end,
    ).scalar() or 0
    tasks_completed = db.query(func.count(Task.id)).filter(
        Task.deleted_at.is_(None),
        Task.status == "done",
        Task.completed_at >= start, Task.completed_at <= end,
    ).scalar() or 0

    return {
        "from": start.isoformat(),
        "to": end.isoformat(),
        "emails_sent": int(sent),
        "emails_received": int(received),
        "meetings": int(meetings),
        "tasks_completed": int(tasks_completed),
    }


def overview(db: Session, *, from_: Optional[datetime], to: Optional[datetime]) -> dict:
    start, end = _range(from_, to)
    return {
        "from": start.isoformat(),
        "to": end.isoformat(),
        "funnel": funnel(db, from_=from_, to=to, owner_id=None),
        "activity": activity_volume(db, from_=from_, to=to),
    }
