"""Daily reminder for pending leave requests.

Beat schedule runs this hourly. For each pending request where the elapsed time
since the last nudge (or `created_at` if never nudged) is >= 24h, send a
reminder email + in-app notification to the approver chain (L1, L2, secondary
manager, admins) and stamp `last_reminder_at = now`.

The "daily until decided" cadence is achieved by the 24h gate plus the column
update — so even though Beat runs hourly, each request gets at most one
reminder per 24h window.
"""
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.models.leave import LeaveRequest, LeaveType
from app.services.notification_text import status_label, fmt_date, fmt_date_range, fmt_time_range, days_label, person, excerpt
from app.models.user import User
from app.services.leave import pending_notification_targets
from app.services.notifications import notify


log = logging.getLogger(__name__)

REMINDER_INTERVAL_HOURS = 24


def _reminder_action_links(request_id: str, step: str, actor_ids: list) -> dict:
    """Signed one-click approve links, per recipient (see routers/leave_email_actions)."""
    from app.config import get_settings
    from app.services.leave_action_tokens import make_action_token

    base = get_settings().api_public_url.rstrip("/")
    return {
        uid: ("Approve directly from this email",
              f"{base}/api/leaves/email-action?token={make_action_token(request_id, uid, step)}")
        for uid in actor_ids if uid
    }


def send_pending_leave_reminders(db: Session) -> dict:
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=REMINDER_INTERVAL_HOURS)

    pending = (
        db.query(LeaveRequest)
        .filter(
            LeaveRequest.status == "pending",
            LeaveRequest.deleted_at.is_(None),
        )
        .all()
    )

    reminded = 0
    for req in pending:
        # One reminder per request, to the approver only, once it is 24 h old (Satish 2026-09-19).
        # The initial "leave pending" mail already reached HR and the secondary manager.
        if req.last_reminder_at or not req.created_at or req.created_at > cutoff:
            continue
        targets = [req.l1_approver_id] if req.l1_approver_id else []
        if not targets:
            continue

        applicant = db.query(User).filter(User.id == req.user_id).first()
        lt = db.query(LeaveType).filter(LeaveType.id == req.leave_type_id).first()
        applicant_name = applicant.name if applicant else "An employee"
        type_name = lt.name if lt else "Leave"

        # `actor_id=None` so `notify` doesn't filter anyone out as the actor.
        notify(
            db,
            user_ids=targets,
            actor_id=None,
            kind="leave_pending",
            title=f"Still waiting — {applicant_name}'s leave, {fmt_date_range(req.start_date, req.end_date)}",
            body=(
                f"{type_name} · {days_label(req.total_days)} · applied "
                f"{(now - req.created_at).days} day(s) ago."
            ),
            email_context={
                "employee_name": applicant_name, "leave_type": type_name,
                "days": days_label(req.total_days),
                "dates": fmt_date_range(req.start_date, req.end_date),
                "actor_name": applicant_name, "note": "", "step": "approver",
                "waiting_days": str((now - req.created_at).days),
            },
            entity_type="leave_request",
            entity_id=req.id,
            also_email=True,
            email_link_path="/admin/attendance/team",
            # The highest-friction case: a manager sitting on a request gets
            # nudged every day, and every day the fix is one click they have to
            # go find. The applicant is excluded — never an approve button on
            # your own request.
            email_action_links=_reminder_action_links(
                req.id, req.current_step, [t for t in targets if t != req.user_id],
            ),
            bd_copy=False,  # daily nudge — monitoring noise, not an action
        )

        req.last_reminder_at = now
        reminded += 1

    if reminded:
        db.commit()

    return {"reminded": reminded, "scanned": len(pending)}
