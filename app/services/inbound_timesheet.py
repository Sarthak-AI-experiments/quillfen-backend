"""Replying to the evening nudge writes your daily update.

The nudge asks a prose question — "What did you work on today?" — and the reply
body is the whole answer. That is why this is the first reply-driven action: no
classifier, no approve/reject axis, nothing to misparse. The text goes in
verbatim, exactly as if it had been typed into the grid.

Deliberately narrow. This writes ONE note on ONE day and never touches hours,
never submits, never deletes. `save_entries` (services/timesheet.py) is
replace-semantics for a whole week — using it here would let a stray reply wipe
the rest of someone's week, so this does its own targeted upsert while
honouring the same rules the grid enforces: draft-or-returned only, not locked,
project active, user still a member.

Which project: `TimesheetEntry.project_id` is NOT NULL, so a reply has to pick
one. On prod 16 of 18 people are on exactly one active project, so for almost
everyone this is unambiguous. The rest fall back to the project they logged
against most recently, and the in-app confirmation names the project it chose,
so a wrong guess is visible and correctable in one click.
"""
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.models.project import Project, ProjectMember
from app.models.timesheet import Timesheet, TimesheetEntry
from app.models.user import User
from app.services.inbound_router import register
from app.services.notifications import notify
from app.services.inbound_tokens import context_of
from app.services.timesheet import get_or_create_timesheet

log = logging.getLogger(__name__)


def _week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _pick_project(db: Session, user_id: str) -> Optional[Project]:
    """The project a reply should file against.

    One active project → no ambiguity. Several → the one they logged against
    most recently, which is the best available guess and is stated back to them
    in the confirmation.
    """
    projects = (
        db.query(Project)
        .join(ProjectMember, ProjectMember.project_id == Project.id)
        .filter(
            ProjectMember.user_id == user_id,
            Project.status == "active",
            Project.deleted_at.is_(None),
        )
        .all()
    )
    if not projects:
        return None
    if len(projects) == 1:
        return projects[0]

    by_id = {p.id: p for p in projects}
    recent = (
        db.query(TimesheetEntry.project_id)
        .join(Timesheet, Timesheet.id == TimesheetEntry.timesheet_id)
        .filter(
            Timesheet.user_id == user_id,
            Timesheet.deleted_at.is_(None),
            TimesheetEntry.project_id.in_(list(by_id)),
        )
        .order_by(TimesheetEntry.date.desc())
        .first()
    )
    if recent and recent[0] in by_id:
        return by_id[recent[0]]
    return projects[0]


@register("timesheet_note")
def handle_timesheet_note(db: Session, row, body: str, msg) -> dict:
    """Write the reply as the day's note.

    `row.actor_id` is who the token was minted for — never the sender address,
    which is forgeable and, on a forwarded thread, simply wrong.
    """
    user = db.query(User).filter(User.id == row.actor_id, User.active.is_(True)).first()
    if not user:
        # Deactivated since the nudge went out. Nothing to write, and nobody to
        # tell — a bounce to a departed employee helps no one.
        log.info("timesheet reply from inactive/unknown actor %s", row.actor_id)
        return {"status": "skipped", "reason": "inactive_actor"}

    ctx = context_of(row)
    try:
        day = date.fromisoformat(ctx["day"]) if ctx.get("day") else None
    except ValueError:
        day = None
    if day is None:
        log.warning("timesheet reply token %s has no usable day", row.id)
        return {"status": "skipped", "reason": "no_day"}

    project = _pick_project(db, user.id)
    if not project:
        return {"status": "skipped", "reason": "no_active_project"}

    ts = get_or_create_timesheet(db, user.id, _week_start(day))
    # The same gates the grid enforces. A reply must not be a way around a
    # submitted or locked week.
    if ts.status not in ("draft", "returned"):
        log.info("timesheet reply ignored: week is %s", ts.status)
        return {"status": "skipped", "reason": f"week_{ts.status}"}
    if ts.locked:
        return {"status": "skipped", "reason": "week_locked"}

    entry = (
        db.query(TimesheetEntry)
        .filter(
            TimesheetEntry.timesheet_id == ts.id,
            TimesheetEntry.project_id == project.id,
            TimesheetEntry.date == day,
        )
        .first()
    )
    appended = False
    if entry:
        existing = (entry.note or "").strip()
        if existing:
            # Never overwrite what they already wrote — a second reply is a
            # correction or an addition, not a replacement.
            entry.note = f"{existing}\n{body}"
            appended = True
        else:
            entry.note = body
    else:
        # hours stay 0: the daily-first policy is that the note IS the update
        # and hours are optional. Nothing here should invent a number.
        entry = TimesheetEntry(
            timesheet_id=ts.id,
            project_id=project.id,
            date=day,
            hours=0,
            note=body,
            billable=project.billable,
            custom_fields={},
        )
        db.add(entry)

    ts.updated_at = datetime.now(timezone.utc)
    db.flush()

    # Confirm in-app (never by email — a second evening email would undo the
    # point). This is also how a multi-project person sees WHICH project the
    # note landed on, so a wrong guess is one click from being corrected.
    notify(
        db, user_ids=[user.id], actor_id=None,
        kind="timesheet_note_by_email",
        title=f"Update saved for {day.strftime('%a, %b %-d')}",
        body=f"Filed against {project.code}. Open it if you need to change the project or add hours.",
        entity_type="timesheet", entity_id=ts.id,
        email_link_path=f"/admin/timesheets?date={day.isoformat()}",
        party_targets={"employee": [user.id]},
        email_context={"day": day.isoformat(), "project": project.code},
        in_app_dedupe_window_hours=0,
        bd_copy=False,
    )
    log.info(
        "timesheet note written by email: user=%s day=%s project=%s appended=%s",
        user.id, day.isoformat(), project.code, appended,
    )
    return {
        "status": "filed",
        "purpose": "timesheet_note",
        "user_id": user.id,
        "day": day.isoformat(),
        "project": project.code,
        "appended": appended,
    }
