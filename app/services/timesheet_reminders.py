"""Weekly nudge: users who haven't submitted last week's timesheet.

Beat runs this Monday morning IST. Population = active users who are members
of at least one active project (that's who logs time). Anyone whose previous
week's timesheet is absent, draft, returned, or rejected gets one in-app +
email nudge pointing at that week.
"""
import logging
from datetime import date, timedelta

from sqlalchemy.orm import Session

from app.models.project import Project, ProjectMember
from app.models.timesheet import Timesheet
from app.models.user import User
from app.services.timesheet import monday_of
from app.services.notifications import notify
from app.services.timesheet_emails import week_label, week_link


log = logging.getLogger(__name__)


def send_timesheet_submit_reminders(db: Session) -> dict:
    prev_monday = monday_of(date.today()) - timedelta(days=7)

    member_ids = [
        r[0] for r in (
            db.query(ProjectMember.user_id)
            .join(Project, ProjectMember.project_id == Project.id)
            .filter(Project.status == "active", Project.deleted_at.is_(None))
            .distinct()
            .all()
        )
    ]
    if not member_ids:
        return {"reminded": 0, "scanned": 0}

    users = db.query(User).filter(User.id.in_(member_ids), User.active.is_(True)).all()
    done = {
        t.user_id
        for t in db.query(Timesheet).filter(
            Timesheet.user_id.in_([u.id for u in users]),
            Timesheet.period_start == prev_monday,
            Timesheet.status.in_(["submitted", "approved"]),
            Timesheet.deleted_at.is_(None),
        ).all()
    }
    targets = [u.id for u in users if u.id not in done]

    sent = 0
    if targets:
        sent = notify(
            db,
            user_ids=targets,
            actor_id=None,
            kind="timesheet_submit_reminder",
            title=f"Reminder: submit your timesheet — {week_label(prev_monday)}",
            body="Last week's timesheet hasn't been submitted yet.",
            payload={"period_start": prev_monday.isoformat()},
            also_email=True,
            party_targets={"employee": targets},
            email_context={"week": week_label(prev_monday)},
            email_link_path=week_link(prev_monday),
            # Beat re-runs (or a same-day manual replay) must not double-email.
            email_dedupe_key=f"ts-remind-auto:{prev_monday.isoformat()}:{date.today().isoformat()}",
            in_app_dedupe_window_hours=20,
            bd_copy=False,
        )
    return {"reminded": sent, "scanned": len(users)}
