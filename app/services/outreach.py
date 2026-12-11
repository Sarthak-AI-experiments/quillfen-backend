"""Outreach touches: calls, LinkedIn quick-logs, email sends, send-window guard.

A "touch" is an Activity row with touch_type set. Side effects per the spec:
  - first outbound touch on a QUALIFIED lead -> CONTACTED + start the sequence.
  - voicemail call outcome -> auto-create a same-day email task (AUT-05).
  - inbound reply touch -> CONTACTED->ENGAGED + stop the sequence.
  - sends outside the approved window require an override_reason, logged for the
    weekly compliance report (AUT-12).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.models.lead import Lead
from app.models.company import CompanyContact
from app.models.task import Task
from app.models.activity import Activity
from app.models.sequence import SendWindowOverride
from app.services import state_machine, send_window, sequence_engine
from app.services.activity import log as log_activity


CALL_OUTCOMES = ("connected", "voicemail", "no_answer")
LINKEDIN_ACTIONS = ("request_sent", "accepted", "message_sent")


def _contact_tz(db: Session, contact_id: Optional[str]) -> Optional[str]:
    if not contact_id:
        return None
    c = db.query(CompanyContact.timezone).filter(CompanyContact.id == contact_id).first()
    return c[0] if c else None


def check_send_window(db: Session, *, contact_id: Optional[str], when: Optional[datetime] = None) -> dict:
    """Is `when` (default now) inside the approved window for the contact's tz?

    Returns {allowed, in_window, contact_timezone}. allowed mirrors in_window —
    the caller blocks unless an override_reason is supplied.
    """
    when = when or datetime.now(timezone.utc)
    tz = _contact_tz(db, contact_id)
    ok = send_window.is_in_window(when, tz)
    return {"in_window": ok, "allowed": ok, "contact_timezone": tz}


def _record_override(db: Session, *, user_id, lead_id, contact_id, channel, reason, tz) -> None:
    db.add(SendWindowOverride(
        user_id=user_id, lead_id=lead_id, contact_id=contact_id,
        channel=channel, override_reason=reason, contact_timezone=tz,
    ))


def log_touch(
    db: Session,
    *,
    lead_id: str,
    actor_id: str,
    touch_type: str,            # email_out|email_in|call|linkedin_touch|meeting|note
    direction: Optional[str] = None,
    outcome: Optional[str] = None,
    contact_id: Optional[str] = None,
    template_id: Optional[str] = None,
    occurred_at: Optional[datetime] = None,
    next_action_date=None,
    override_reason: Optional[str] = None,
    enforce_window: bool = False,
) -> Activity:
    """Create a sales-touch Activity and apply state/sequence side effects.

    When enforce_window=True and the touch falls outside the approved window,
    an override_reason is REQUIRED (raises ValueError otherwise) and the
    override is logged for the compliance report.
    """
    lead = db.query(Lead).filter(Lead.id == lead_id, Lead.deleted_at.is_(None)).first()
    if not lead:
        raise ValueError("Lead not found")
    contact_id = contact_id or lead.contact_id
    occurred_at = occurred_at or datetime.now(timezone.utc)
    tz = _contact_tz(db, contact_id)

    # Send-window guard for outbound channels.
    if enforce_window and direction == "outbound":
        if not send_window.is_in_window(occurred_at, tz):
            if not (override_reason or "").strip():
                raise ValueError(
                    "Outside approved send window (Tue–Thu 09:30–11:00 / "
                    "14:00–15:30 in the contact's timezone). An override_reason "
                    "is required to proceed."
                )
            _record_override(db, user_id=actor_id, lead_id=lead_id, contact_id=contact_id,
                             channel=touch_type, reason=override_reason, tz=tz)

    act = Activity(
        entity_type="lead", entity_id=lead_id,
        action="touch", actor_id=actor_id,
        touch_type=touch_type, direction=direction, outcome=outcome,
        contact_id=contact_id, template_id=template_id,
        occurred_at=occurred_at, next_action_date=next_action_date,
        payload={"override_reason": override_reason} if override_reason else None,
    )
    db.add(act)
    db.flush()

    # --- state + sequence side effects ---
    # First outbound touch on a QUALIFIED lead -> CONTACTED + start sequence.
    if direction == "outbound" and lead.state == "QUALIFIED":
        try:
            state_machine.transition(db, kind="lead", entity=lead,
                                     to_state="CONTACTED", user_id=actor_id,
                                     reason="first outreach")
        except state_machine.TransitionError:
            pass
        sequence_engine.start_sequence(db, lead_id=lead_id, owner_id=lead.owner_id,
                                       contact_id=contact_id)

    # Inbound reply -> ENGAGED + stop the sequence.
    if direction == "inbound" and outcome == "replied":
        sequence_engine.stop_sequence_on_reply(db, lead_id=lead_id)
        if lead.state in ("CONTACTED", "IN_FOLLOW_UP"):
            try:
                state_machine.transition(db, kind="lead", entity=lead,
                                         to_state="ENGAGED", user_id=actor_id,
                                         reason="inbound reply")
            except state_machine.TransitionError:
                pass

    # Voicemail -> same-day email task (AUT-05).
    if touch_type == "call" and outcome == "voicemail":
        db.add(Task(
            entity_type="lead", entity_id=lead_id,
            title=f"Email after voicemail: {lead.full_name}",
            description="Auto-created after a voicemail outcome.",
            status="todo", priority="high",
            due_at=occurred_at,
            assignee_id=lead.owner_id or actor_id, originator_id=actor_id,
        ))

    db.commit()
    db.refresh(act)
    return act
