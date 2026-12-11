"""Sequence engine (M3 / AUT-01..03).

On first outreach for a lead, enroll it into the Day-4/8/12 sequence:
  - first outreach (step 0) -> create the Day-4 follow-up task
  - completing the Day-4 task (step 1) -> create the Day-8 task (+ notify BDM
    for a warm LinkedIn touch — AUT-02)
  - completing the Day-8 task (step 2) -> create the Day-12 task
  - Day-12 with no reply (step 3) -> transition the lead to PARKED (AUT-03)

Tasks are scheduled only Tue–Thu within the approved windows, in the CONTACT's
timezone (see services.send_window). An inbound reply stops the sequence
(stop_sequence_on_reply), mirroring the cadence engine's auto-pause.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.models.lead import Lead
from app.services.notification_text import status_label, fmt_date, fmt_date_range, fmt_time_range, days_label, person, excerpt
from app.models.company import CompanyContact
from app.models.task import Task
from app.models.sequence import SequenceEnrollment
from app.services import state_machine, send_window
from app.services.activity import log as log_activity
from app.services.notifications import notify


log = logging.getLogger(__name__)

# (step that just completed) -> (next step number, delay days from now, title)
STEP_PLAN = {
    0: (1, 4, "Follow-up 1 (Day 4)"),
    1: (2, 4, "Follow-up 2 (Day 8)"),     # +4 days from the Day-4 touch
    2: (3, 4, "Follow-up 3 (Day 12)"),    # +4 days from the Day-8 touch
}


def _contact_tz(db: Session, contact_id: str | None) -> str | None:
    if not contact_id:
        return None
    c = db.query(CompanyContact.timezone).filter(CompanyContact.id == contact_id).first()
    return c[0] if c else None


def _create_step_task(
    db: Session, *, lead: Lead, owner_id: str | None, step: int,
    title: str, delay_days: int, tz: str | None,
) -> Task:
    due = send_window.schedule_after_days(datetime.now(timezone.utc), delay_days, tz)
    task = Task(
        entity_type="lead", entity_id=lead.id,
        title=title,
        description=f"Sequenced outreach touch for {lead.full_name}.",
        status="todo", priority="normal",
        due_at=due,
        assignee_id=owner_id, originator_id=owner_id,
        custom_fields={"sequence_step": step},
    )
    db.add(task)
    db.flush()
    return task


def start_sequence(db: Session, *, lead_id: str, owner_id: str | None,
                   contact_id: str | None = None) -> SequenceEnrollment | None:
    """Called on first outreach. Creates the enrollment (step 0) and the Day-4
    task. No-op if the lead already has an active enrollment."""
    lead = db.query(Lead).filter(Lead.id == lead_id, Lead.deleted_at.is_(None)).first()
    if not lead:
        return None

    existing = (
        db.query(SequenceEnrollment)
        .filter(SequenceEnrollment.lead_id == lead_id,
                SequenceEnrollment.status == "active")
        .first()
    )
    if existing:
        return existing

    contact_id = contact_id or lead.contact_id
    tz = _contact_tz(db, contact_id)

    enr = SequenceEnrollment(
        lead_id=lead_id, owner_id=owner_id, contact_id=contact_id,
        status="active", current_step=0, last_step_at=datetime.now(timezone.utc),
    )
    db.add(enr)
    db.flush()

    nxt, delay, title = STEP_PLAN[0]
    task = _create_step_task(db, lead=lead, owner_id=owner_id, step=nxt,
                             title=title, delay_days=delay, tz=tz)
    enr.current_step = nxt
    enr.current_task_id = task.id
    db.commit()
    db.refresh(enr)

    log_activity(db, entity_type="lead", entity_id=lead_id, action="sequence_started",
                 actor_id=owner_id, payload={"enrollment_id": enr.id})
    return enr


def advance_on_task_complete(db: Session, *, task: Task, actor_id: str | None) -> None:
    """Called when a sequence task is completed. Spawns the next step's task, or
    parks the lead after Day-12 (AUT-03). Idempotent per task."""
    enr = (
        db.query(SequenceEnrollment)
        .filter(SequenceEnrollment.current_task_id == task.id,
                SequenceEnrollment.status == "active")
        .first()
    )
    if not enr:
        return
    lead = db.query(Lead).filter(Lead.id == enr.lead_id, Lead.deleted_at.is_(None)).first()
    if not lead:
        enr.status = "stopped"
        db.commit()
        return

    tz = _contact_tz(db, enr.contact_id)
    completed_step = enr.current_step
    enr.last_step_at = datetime.now(timezone.utc)

    if completed_step in STEP_PLAN:
        nxt, delay, title = STEP_PLAN[completed_step]
        new_task = _create_step_task(db, lead=lead, owner_id=enr.owner_id, step=nxt,
                                     title=title, delay_days=delay, tz=tz)
        enr.current_step = nxt
        enr.current_task_id = new_task.id
        db.commit()

        # AUT-02: after FU1 (Day-4) completes, nudge the BDM for a warm LinkedIn touch.
        if completed_step == 1 and enr.owner_id:
            notify(db, user_ids=[enr.owner_id], actor_id=actor_id,
                   kind="sequence_linkedin_nudge",
                   title=f"Warm LinkedIn touch: {lead.full_name}",
                   body="Day-4 follow-up is done — a LinkedIn touch before Day-8 keeps the thread warm.",
                   entity_type="lead", entity_id=lead.id, also_email=False,
                   email_link_path=f"/admin/leads?id={lead.id}",
                   email_context={"lead_name": lead.full_name, "actor_name": "", "from_state": "", "to_state": ""})
        return

    # completed_step == 3 (Day-12) with no reply -> PARKED (AUT-03).
    _park(db, enr=enr, lead=lead, actor_id=actor_id)


def _park(db: Session, *, enr: SequenceEnrollment, lead: Lead, actor_id: str | None) -> None:
    enr.status = "parked"
    enr.completed_at = datetime.now(timezone.utc)
    db.commit()
    if lead.state in ("CONTACTED", "IN_FOLLOW_UP", "ENGAGED"):
        # The state machine sets parked_until = today + 30.
        try:
            # Ensure we're on a path that permits ->PARKED; CONTACTED must first
            # move to IN_FOLLOW_UP (the Day-timer path) per the spec.
            if lead.state == "CONTACTED":
                state_machine.transition(db, kind="lead", entity=lead,
                                         to_state="IN_FOLLOW_UP", user_id=actor_id,
                                         reason="sequence Day-4 timer")
            state_machine.transition(db, kind="lead", entity=lead,
                                     to_state="PARKED", user_id=actor_id,
                                     reason="sequence exhausted (Day-12 no reply)")
        except state_machine.TransitionError as e:
            log.warning("sequence park transition failed lead=%s err=%s", lead.id, e)


def stop_sequence_on_reply(db: Session, *, lead_id: str) -> int:
    """Inbound reply -> stop the active sequence and cancel its open task."""
    enr = (
        db.query(SequenceEnrollment)
        .filter(SequenceEnrollment.lead_id == lead_id,
                SequenceEnrollment.status == "active")
        .first()
    )
    if not enr:
        return 0
    enr.status = "stopped"
    enr.completed_at = datetime.now(timezone.utc)
    if enr.current_task_id:
        task = db.query(Task).filter(Task.id == enr.current_task_id).first()
        if task and task.status in ("todo", "in_progress"):
            task.status = "cancelled"
    db.commit()
    log_activity(db, entity_type="lead", entity_id=lead_id,
                 action="sequence_stopped_on_reply", actor_id=None, payload={})
    return 1
