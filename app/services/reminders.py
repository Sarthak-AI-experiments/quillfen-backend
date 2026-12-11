"""Sales reminders (M5): due-task reminders, meeting T-1 prep, post-meeting
2-hour summary nudge.

Run hourly. Each reminder uses a distinct notification kind and a tight time
window so an hourly cadence fires each one roughly once:
  - due_task_reminder: open tasks due within the next hour.
  - meeting_prep (T-1): meetings starting ~24h from now (within the next hour's
    24h-ahead band).
  - meeting_summary_nudge: meetings that ended ~2h ago (within the last hour's
    2h-ago band) — prompt the organizer to log a summary (AUT-07 lite).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.models.task import Task
from sqlalchemy import or_
from app.services.notification_text import status_label, fmt_date, fmt_date_range, fmt_time_range, days_label, person, excerpt
from app.models.meeting import Meeting
from app.services.notifications import notify


log = logging.getLogger(__name__)


def send_due_task_reminders(db: Session, *, now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    horizon = now + timedelta(hours=1)
    tasks = (
        db.query(Task)
        .filter(
            Task.deleted_at.is_(None),
            Task.status.in_(("todo", "in_progress")),
            Task.assignee_id.isnot(None),
            Task.due_at.isnot(None),
            Task.due_at > now,
            Task.due_at <= horizon,
        )
        .all()
    )
    for t in tasks:
        notify(db, user_ids=[t.assignee_id], actor_id=None,
               kind="task_due_reminder", title=f"Due soon: {t.title}",
               body=f"Due {fmt_time_range(t.due_at, None)}.",
               entity_type="task", entity_id=t.id, also_email=False,
               email_link_path=f"/admin/my-tasks?task={t.id}",
               email_context={"task_title": t.title, "actor_name": "", "due": fmt_time_range(t.due_at, None), "description": t.description or ""})
    return len(tasks)


def send_meeting_prep_reminders(db: Session, *, now: datetime | None = None) -> int:
    """T-1: meetings starting in ~24h (within the next hourly band)."""
    now = now or datetime.now(timezone.utc)
    lo = now + timedelta(hours=24)
    hi = now + timedelta(hours=25)
    meetings = (
        db.query(Meeting)
        .filter(
            Meeting.deleted_at.is_(None),
            Meeting.status == "scheduled",
            Meeting.start_at >= lo,
            Meeting.start_at < hi,
        )
        .all()
    )
    for m in meetings:
        recipients = [m.organizer_id] + list(m.attendee_user_ids or [])
        recipients = [r for r in dict.fromkeys(recipients) if r]
        when = fmt_time_range(m.start_at, m.end_at)
        notify(db, user_ids=recipients, actor_id=None,
               kind="meeting_prep", title=f"Tomorrow: {m.title}",
               body=f"{when}{' · ' + m.location if m.location else ''}",
               entity_type="meeting", entity_id=m.id, also_email=True,
               email_link_path=f"/admin/meetings?id={m.id}",
               email_context={"meeting_title": m.title, "when": when, "organizer_name": "", "location": m.location or ""},
               bd_copy=False)
    return len(meetings)


def send_meeting_summary_nudges(db: Session, *, now: datetime | None = None) -> int:
    """Meetings that ended ~2h ago — nudge the organizer to log a summary."""
    now = now or datetime.now(timezone.utc)
    lo = now - timedelta(hours=3)
    hi = now - timedelta(hours=2)
    meetings = (
        db.query(Meeting)
        .filter(
            Meeting.deleted_at.is_(None),
            Meeting.status.in_(("scheduled", "completed")),
            Meeting.end_at >= lo,
            Meeting.end_at < hi,
            # Already summarised → nothing to nudge about.
            or_(Meeting.notes.is_(None), Meeting.notes == ""),
        )
        .all()
    )
    for m in meetings:
        if not m.organizer_id:
            continue
        notify(db, user_ids=[m.organizer_id], actor_id=None,
               kind="meeting_summary_nudge", title=f"Log summary: {m.title}",
               body="It ended a couple of hours ago — capture the summary and next steps while they're fresh.",
               entity_type="meeting", entity_id=m.id, also_email=False,
               email_link_path=f"/admin/meetings?id={m.id}",
               email_context={"meeting_title": m.title, "when": fmt_time_range(m.start_at, m.end_at), "organizer_name": "", "location": m.location or ""})
    return len(meetings)


def run_hourly_reminders(db: Session) -> dict:
    """Celery entry point — runs all three reminder checks."""
    return {
        "due_tasks": send_due_task_reminders(db),
        "meeting_prep": send_meeting_prep_reminders(db),
        "meeting_summary": send_meeting_summary_nudges(db),
    }
