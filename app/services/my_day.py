"""My Day queue + next-action invariant (M5).

Invariant: every OPEN lead/opportunity should have exactly one future
next-action task. `assert_next_action` is called when completing a task — if the
linked entity is non-terminal and the completion leaves it with no future task,
the completion is blocked (raises NextActionRequired) unless the caller supplies
the next action in the same request.

My Day: per-user queue ordered overdue -> today's sequence touches -> new
assignments.
"""
from __future__ import annotations

from datetime import datetime, timezone, date
from typing import Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models.task import Task
from app.models.lead import Lead
from app.models.conversion import Opportunity


TERMINAL_LEAD_STATES = {"CLOSED_WON", "CLOSED_LOST", "DISQUALIFIED"}
TERMINAL_OPP_STATES = {"CLOSED_WON", "CLOSED_LOST", "DISQUALIFIED"}


class NextActionRequired(Exception):
    """Raised when completing a task would leave an open entity with no future
    action. Routers map this to HTTP 422."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _entity_is_terminal(db: Session, entity_type: str, entity_id: str) -> bool:
    if entity_type == "lead":
        lead = db.query(Lead).filter(Lead.id == entity_id).first()
        return lead is None or lead.state in TERMINAL_LEAD_STATES
    if entity_type == "opportunity":
        opp = db.query(Opportunity).filter(Opportunity.id == entity_id).first()
        return opp is None or opp.state in TERMINAL_OPP_STATES
    # Non lead/opp tasks aren't governed by the invariant.
    return True


def has_future_task(db: Session, entity_type: str, entity_id: str, *, exclude_task_id: Optional[str] = None) -> bool:
    now = datetime.now(timezone.utc)
    q = (
        db.query(Task.id)
        .filter(
            Task.deleted_at.is_(None),
            Task.entity_type == entity_type,
            Task.entity_id == entity_id,
            Task.status.in_(("todo", "in_progress")),
            Task.due_at.isnot(None),
            Task.due_at > now,
        )
    )
    if exclude_task_id:
        q = q.filter(Task.id != exclude_task_id)
    return q.first() is not None


def assert_next_action(db: Session, *, completed_task: Task) -> None:
    """Enforce the invariant after a task is marked done. Raises NextActionRequired
    if the linked open entity now has no future task."""
    et, eid = completed_task.entity_type, completed_task.entity_id
    if et not in ("lead", "opportunity") or not eid:
        return
    if _entity_is_terminal(db, et, eid):
        return  # terminal entities are exempt
    if not has_future_task(db, et, eid, exclude_task_id=completed_task.id):
        raise NextActionRequired(
            "This is the only open action on a live "
            f"{et}. Schedule the next action (next_action_date / a follow-up "
            "task) before completing, or move the "
            f"{et} to a terminal state."
        )


def my_day(db: Session, *, user_id: str) -> dict:
    """Return the user's My Day queue, bucketed and ordered."""
    now = datetime.now(timezone.utc)
    today_end = datetime.combine(now.date(), datetime.max.time(), tzinfo=timezone.utc)

    open_tasks = (
        db.query(Task)
        .filter(
            Task.deleted_at.is_(None),
            Task.assignee_id == user_id,
            Task.status.in_(("todo", "in_progress")),
        )
        .order_by(Task.due_at.asc().nullslast())
        .all()
    )

    overdue, today, upcoming, unscheduled = [], [], [], []
    for t in open_tasks:
        if t.due_at is None:
            unscheduled.append(t)
        elif t.due_at < now:
            overdue.append(t)
        elif t.due_at <= today_end:
            today.append(t)
        else:
            upcoming.append(t)

    # New assignments: created in the last 24h and not yet started.
    cutoff = now.replace(microsecond=0)
    new_assignments = [
        t for t in open_tasks
        if t.status == "todo" and t.created_at and (now - t.created_at).total_seconds() < 86400
    ]

    def ser(tasks):
        return [
            {
                "id": t.id, "title": t.title, "status": t.status,
                "priority": t.priority,
                "due_at": t.due_at.isoformat() if t.due_at else None,
                "entity_type": t.entity_type, "entity_id": t.entity_id,
                "sequence_step": (t.custom_fields or {}).get("sequence_step"),
            }
            for t in tasks
        ]

    return {
        "overdue": ser(overdue),
        "today": ser(today),
        "upcoming": ser(upcoming),
        "unscheduled": ser(unscheduled),
        "new_assignments": ser(new_assignments),
        "counts": {
            "overdue": len(overdue), "today": len(today),
            "upcoming": len(upcoming), "unscheduled": len(unscheduled),
        },
    }
