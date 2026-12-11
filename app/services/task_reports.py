"""Daily task emails: nudges to assignees with open work, and a delegated-tasks
summary for each originator. Both run on Celery Beat. SES failures for one
recipient are logged but don't abort the batch.

Sender opt-out: respects users.notification_prefs[<kind>]["email"] (False to
skip). Defaults to opted-in. Kinds used here are `task_pending_nudge` and
`task_daily_report`.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from html import escape

from sqlalchemy import and_, or_

from app.services.email_outbox import queue_email
from app.services.email_templates import render_notification
from app.services.notification_settings import effective_subject
from app.services.report_emails import severity_tone
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.task import Task
from app.models.user import User


log = logging.getLogger(__name__)

OPEN_STATUSES = ("todo", "in_progress", "blocked")


def _user_opted_in(prefs: dict | None, kind: str) -> bool:
    """Mirror notifications._user_pref behaviour for email channel."""
    if not isinstance(prefs, dict):
        return True
    k = prefs.get(kind)
    if not isinstance(k, dict):
        return True
    v = k.get("email")
    return True if not isinstance(v, bool) else v


def _fmt_due(due_at) -> str:
    if not due_at:
        return "no due date"
    now = datetime.now(timezone.utc)
    if due_at < now:
        days = (now - due_at).days
        if days == 0:
            return "overdue (today)"
        return f"overdue by {days}d"
    return due_at.strftime("%b %d")


def _task_link(task_id: str) -> str:
    fe = get_settings().frontend_url.rstrip("/")
    return f"{fe}/admin/my-tasks?task={task_id}"


def _report_link(assignee_id: str | None = None) -> str:
    fe = get_settings().frontend_url.rstrip("/")
    if assignee_id:
        return f"{fe}/admin/task-reports?assignee={assignee_id}"
    return f"{fe}/admin/task-reports"


def _open_tasks_query(db: Session):
    return (
        db.query(Task)
        .filter(Task.deleted_at.is_(None))
        .filter(Task.status.in_(OPEN_STATUSES))
    )


def send_pending_task_nudges(db: Session) -> dict:
    """One email per assignee summarising their open tasks. We nudge daily but
    only for tasks that are either overdue OR at least 24h old, so a task
    created this morning doesn't get nudged this morning."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    now = datetime.now(timezone.utc)

    rows = (
        _open_tasks_query(db)
        .filter(Task.assignee_id.isnot(None))
        .filter(
            or_(
                and_(Task.due_at.isnot(None), Task.due_at < now),
                Task.created_at < cutoff,
            )
        )
        .all()
    )

    by_assignee: dict[str, list[Task]] = {}
    for t in rows:
        by_assignee.setdefault(t.assignee_id, []).append(t)

    if not by_assignee:
        return {"recipients": 0, "tasks": 0}

    users = {
        u.id: u
        for u in db.query(User)
        .filter(User.id.in_(by_assignee.keys()), User.active.is_(True))
        .all()
    }

    sent = 0
    total_tasks = 0
    for assignee_id, tasks in by_assignee.items():
        user = users.get(assignee_id)
        if not user or not user.email:
            continue
        if not _user_opted_in(user.notification_prefs, "task_pending_nudge"):
            continue

        tasks.sort(key=lambda t: (t.due_at is None, t.due_at or now))
        overdue_count = sum(1 for t in tasks if t.due_at and t.due_at < now)

        subject = (
            f"{overdue_count} overdue · {len(tasks)} open task{'s' if len(tasks) != 1 else ''}"
            if overdue_count
            else f"{len(tasks)} open task{'s' if len(tasks) != 1 else ''} on your plate"
        )

        rows_html = []
        rows_text = []
        for t in tasks:
            link = _task_link(t.id)
            rows_html.append(
                f'<li style="margin:6px 0;">'
                f'<a href="{escape(link)}">{escape(t.title)}</a> '
                f'<span style="color:#666;">— {escape(_fmt_due(t.due_at))} · {escape(t.priority)}</span>'
                f'</li>'
            )
            rows_text.append(f"- {t.title} ({_fmt_due(t.due_at)}, {t.priority}) {link}")

        # Overdue is what makes this urgent, so it drives the tone.
        html, text = render_notification(
            audience="internal",
            kind="task_pending_nudge", db=db,
            template_context={"count": len(tasks), "overdue": overdue_count},
            heading=subject,
            recipient_name=(user.name or "").strip().split(" ")[0] or None,
            lead=(
                f"You have {len(tasks)} open task{'s' if len(tasks) != 1 else ''}"
                f"{f', {overdue_count} of them overdue' if overdue_count else ''}."
            ),
            details=[(t.title, f"{_fmt_due(t.due_at)} · {t.priority}") for t in tasks[:20]],
            stat=(str(overdue_count or len(tasks)), "overdue" if overdue_count else "open tasks"),
            tone=severity_tone(overdue_count, warn_at=1, danger_at=5),
            badge="☑️",
            preheader=f"{len(tasks)} open{f' · {overdue_count} overdue' if overdue_count else ''}",
            cta_url=_report_link(),
            cta_label="Open my tasks",
        )

        queue_email(
            db, kind="task_pending_nudge", to_email=user.email, subject=effective_subject(db, "task_pending_nudge", {"count": len(tasks), "overdue": overdue_count}, subject),
            html=html, text=text, user_id=user.id,
            dedupe_key=f"task-nudge:{datetime.now(timezone.utc).date().isoformat()}:{user.id}",
        )
        db.commit()
        sent += 1
        total_tasks += len(tasks)

    return {"recipients": sent, "tasks": total_tasks}


def send_daily_task_report(db: Session) -> dict:
    """One summary email per originator who has delegated open tasks. Groups
    tasks by assignee and links to the per-person drill-down."""
    now = datetime.now(timezone.utc)
    rows = (
        _open_tasks_query(db)
        .filter(Task.originator_id.isnot(None))
        .filter(Task.assignee_id.isnot(None))
        .filter(Task.originator_id != Task.assignee_id)
        .all()
    )

    by_originator: dict[str, list[Task]] = {}
    for t in rows:
        by_originator.setdefault(t.originator_id, []).append(t)

    if not by_originator:
        return {"recipients": 0, "tasks": 0}

    user_ids = set(by_originator.keys())
    for tasks in by_originator.values():
        for t in tasks:
            user_ids.add(t.assignee_id)
    users = {u.id: u for u in db.query(User).filter(User.id.in_(user_ids)).all()}

    sent = 0
    total_tasks = 0
    for originator_id, tasks in by_originator.items():
        originator = users.get(originator_id)
        if not originator or not originator.active or not originator.email:
            continue
        if not _user_opted_in(originator.notification_prefs, "task_daily_report"):
            continue

        by_assignee: dict[str, list[Task]] = {}
        for t in tasks:
            by_assignee.setdefault(t.assignee_id, []).append(t)

        overdue_total = sum(1 for t in tasks if t.due_at and t.due_at < now)
        subject = (
            f"Daily report: {len(tasks)} open delegated task{'s' if len(tasks) != 1 else ''}"
            f"{f' · {overdue_total} overdue' if overdue_total else ''}"
        )

        sections_html: list[str] = []
        sections_text: list[str] = []
        for aid, alist in by_assignee.items():
            assignee = users.get(aid)
            aname = (assignee.name if assignee else None) or "Unassigned"
            link = _report_link(aid)
            overdue = sum(1 for t in alist if t.due_at and t.due_at < now)
            head = (
                f"{escape(aname)} — {len(alist)} open"
                f"{f', {overdue} overdue' if overdue else ''}"
            )
            alist.sort(key=lambda t: (t.due_at is None, t.due_at or now))
            items_html = "".join(
                f'<li style="margin:4px 0;">'
                f'<a href="{escape(_task_link(t.id))}">{escape(t.title)}</a> '
                f'<span style="color:#666;">— {escape(_fmt_due(t.due_at))} · {escape(t.status)}</span>'
                f'</li>'
                for t in alist
            )
            sections_html.append(
                f'<h3 style="margin:18px 0 4px;">'
                f'<a href="{escape(link)}">{head}</a></h3>'
                f'<ul style="margin:0 0 8px 16px;">{items_html}</ul>'
            )
            sections_text.append(
                f"{aname} — {len(alist)} open"
                + (f", {overdue} overdue" if overdue else "")
                + f" ({link})\n"
                + "\n".join(
                    f"  - {t.title} ({_fmt_due(t.due_at)}, {t.status})"
                    for t in alist
                )
            )

        # One row per person — who is carrying what, which is the question
        # this report exists to answer.
        html, text = render_notification(
            audience="internal",
            heading="Your delegated tasks",
            recipient_name=(originator.name or "").strip().split(" ")[0] or None,
            lead=(
                f"{len(tasks)} open across {len(by_assignee)} "
                f"{'person' if len(by_assignee) == 1 else 'people'}"
                f"{f', {overdue_total} overdue' if overdue_total else ''}."
            ),
            details=[
                # keys are assignee ids — resolve to names or the row reads as UUIDs
                ((users.get(aid).name if users.get(aid) else None) or "Unassigned",
                 f"{len(alist)} open"
                 + (f", {sum(1 for t in alist if t.due_at and t.due_at < now)} overdue"
                    if any(t.due_at and t.due_at < now for t in alist) else ""))
                for aid, alist in list(by_assignee.items())[:20]
            ],
            stat=(str(overdue_total or len(tasks)), "overdue" if overdue_total else "open tasks"),
            tone=severity_tone(overdue_total, warn_at=1, danger_at=5),
            badge="📋",
            preheader=f"{len(tasks)} open{f' · {overdue_total} overdue' if overdue_total else ''}",
            cta_url=_report_link(),
            cta_label="Open full report",
        )

        queue_email(
            db, kind="task_daily_report", to_email=originator.email, subject=subject,
            html=html, text=text, user_id=originator.id,
            dedupe_key=f"task-daily:{datetime.now(timezone.utc).date().isoformat()}:{originator.id}",
        )
        db.commit()
        sent += 1
        total_tasks += len(tasks)

    return {"recipients": sent, "tasks": total_tasks}
