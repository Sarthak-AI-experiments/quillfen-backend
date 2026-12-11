"""Timesheet review escalations + Monday manager digests (Rails phase 3).

- Escalation: a submission pending > 48h re-nudges its approver(s), at most
  once per 24h (gated by timesheets.last_review_nudge_at).
- Digest: Monday morning, one email per manager combining what's waiting for
  their review with which reports never submitted last week.
"""
import logging
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models.timesheet import Timesheet
from app.models.user import User
from app.services.notification_settings import get_effective
from app.services.notifications import notify
from app.services.timesheet import monday_of
from app.services.timesheet_emails import hours_details, week_label


log = logging.getLogger(__name__)

ESCALATE_AFTER_HOURS = 48
RENUDGE_EVERY_HOURS = 24


def _escalation_action_links(timesheet_id: str, actor_ids: list) -> dict:
    from app.config import get_settings
    from app.services.timesheet_action_tokens import make_action_token
    base = get_settings().api_public_url.rstrip("/")
    return {
        uid: ("Approve or return directly from this email",
              f"{base}/api/timesheets/email-action?token={make_action_token(timesheet_id, uid)}")
        for uid in actor_ids if uid
    }


def send_timesheet_review_escalations(db: Session) -> dict:
    now = datetime.now(timezone.utc)
    # Thresholds are admin-tunable in Settings; registry defaults otherwise.
    eff = get_effective(db, "timesheet_review_overdue")
    stale_cutoff = now - timedelta(hours=eff["escalate_after_hours"] or ESCALATE_AFTER_HOURS)
    nudge_cutoff = now - timedelta(hours=eff["renudge_hours"] or RENUDGE_EVERY_HOURS)
    rows = (
        db.query(Timesheet)
        .filter(
            Timesheet.status == "submitted",
            Timesheet.deleted_at.is_(None),
            Timesheet.submitted_at <= stale_cutoff,
            or_(
                Timesheet.last_review_nudge_at.is_(None),
                Timesheet.last_review_nudge_at <= nudge_cutoff,
            ),
        )
        .all()
    )
    nudged = 0
    for ts in rows:
        employee = db.query(User).filter(User.id == ts.user_id).first()
        approvers = {ts.approver_id}
        if employee:
            approvers |= {employee.manager_id, employee.secondary_manager_id}
        targets = [a for a in approvers if a]
        if not targets:
            continue
        days = max(1, (now - ts.submitted_at).days) if ts.submitted_at else ESCALATE_AFTER_HOURS // 24
        name = employee.name if employee else "An employee"
        notify(
            db, user_ids=targets, actor_id=None,
            kind="timesheet_review_overdue",
            title=f"Still waiting — {name}'s timesheet, {week_label(ts.period_start)}",
            body=f"Submitted {days} day(s) ago and not yet decided.",
            entity_type="timesheet", entity_id=ts.id,
            payload={"period_start": ts.period_start.isoformat()},
            also_email=True,
            party_targets={
                "approver": [ts.approver_id],
                "line_manager": [employee.manager_id] if employee else [],
                "secondary_manager": [employee.secondary_manager_id] if employee else [],
            },
            email_context={
                "employee_name": name, "week": week_label(ts.period_start),
                "total_hours": f"{ts.total_hours:g}", "waiting_days": str(days),
            },
            email_details=[("Employee", name)] + hours_details(ts) + [("Waiting", f"{days} day(s)")],
            email_link_path=f"/admin/timesheets/team?open={ts.id}",
            email_action_links=_escalation_action_links(ts.id, targets),
            email_dedupe_key=f"ts-overdue:{ts.id}:{date.today().isoformat()}",
            bd_copy=False,
        )
        ts.last_review_nudge_at = now
        nudged += 1
    if nudged:
        db.commit()
    return {"nudged": nudged, "scanned": len(rows)}


def send_timesheet_manager_digests(db: Session) -> dict:
    """Monday: one notification per manager — last week's pending reviews plus
    reports who never submitted. Skips managers whose team is fully clean."""
    prev_monday = monday_of(date.today()) - timedelta(days=7)

    reports = db.query(User).filter(
        User.active.is_(True),
        or_(User.manager_id.isnot(None), User.secondary_manager_id.isnot(None)),
    ).all()
    by_manager: dict[str, list[User]] = {}
    for u in reports:
        for mid in (u.manager_id, u.secondary_manager_id):
            if mid:
                by_manager.setdefault(mid, []).append(u)

    sent = 0
    for mgr_id, team in by_manager.items():
        team_ids = [u.id for u in team]
        ts_by_user = {
            t.user_id: t
            for t in db.query(Timesheet).filter(
                Timesheet.user_id.in_(team_ids),
                Timesheet.period_start == prev_monday,
                Timesheet.deleted_at.is_(None),
            ).all()
        }
        pending = [u for u in team if ts_by_user.get(u.id) is not None and ts_by_user[u.id].status == "submitted"]
        missing = [
            u for u in team
            if ts_by_user.get(u.id) is None or ts_by_user[u.id].status in ("draft", "returned", "rejected")
        ]
        # Phase 3 (+1 line, spec): unresolved derived absences among the
        # manager's reports — nudged people who still haven't fixed or applied.
        from app.models.attendance import AttendanceDay
        absent_rows = db.query(AttendanceDay).filter(
            AttendanceDay.user_id.in_(team_ids),
            AttendanceDay.status == "absent",
            AttendanceDay.provisional.is_(True),
            AttendanceDay.finalized.is_(False),
            AttendanceDay.day >= prev_monday,
            AttendanceDay.day < prev_monday + timedelta(days=7),
        ).all()
        absent_by_user: dict[str, int] = {}
        for r in absent_rows:
            absent_by_user[r.user_id] = absent_by_user.get(r.user_id, 0) + 1
        name_by_id = {u.id: u.name for u in team}
        absences = [f"{name_by_id.get(uid, uid[:8])} ({n}d)" for uid, n in sorted(absent_by_user.items())]
        if not pending and not missing and not absences:
            continue
        details: list[tuple[str, str]] = []
        if pending:
            details.append(("Waiting for review", ", ".join(u.name for u in pending)))
        if missing:
            details.append(("Not submitted", ", ".join(u.name for u in missing)))
        if absences:
            details.append(("Unresolved absences", ", ".join(absences)))
        notify(
            db, user_ids=[mgr_id], actor_id=None,
            kind="timesheet_manager_digest",
            title=f"Your team's timesheets — {week_label(prev_monday)}",
            body=f"{len(pending)} waiting for review · {len(missing)} not submitted"
                 + (f" · {len(absences)} with unresolved absences" if absences else "") + ".",
            payload={"period_start": prev_monday.isoformat()},
            also_email=True,
            party_targets={"managers": [mgr_id]},
            email_context={
                "week": week_label(prev_monday),
                "pending_count": str(len(pending)),
                "missing_names": ", ".join(u.name for u in missing) or "everyone submitted",
            },
            email_details=details,
            email_link_path="/admin/timesheets/team",
            email_dedupe_key=f"ts-digest:{prev_monday.isoformat()}",
            bd_copy=False,
        )
        sent += 1
    return {"digests": sent, "managers": len(by_manager)}
