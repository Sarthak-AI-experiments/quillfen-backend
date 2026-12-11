"""Parked-lead re-surfacing (M1 / AUT-04).

Daily job: every PARKED lead whose parked_until has been reached transitions
back to CONTACTED via the state machine, tagged "re-engage", and the owner is
notified that it's back in the outreach queue.
"""
from __future__ import annotations

import logging
from datetime import date

from sqlalchemy.orm import Session

from app.models.lead import Lead
from app.services.notification_text import status_label, fmt_date, fmt_date_range, fmt_time_range, days_label, person, excerpt
from app.services import state_machine
from app.services.notifications import notify


log = logging.getLogger(__name__)


def resurface_parked_leads(db: Session, *, today: date | None = None) -> dict:
    """Re-surface due parked leads. Returns {checked, resurfaced}."""
    today = today or date.today()
    due = (
        db.query(Lead)
        .filter(
            Lead.deleted_at.is_(None),
            Lead.state == "PARKED",
            Lead.parked_until.isnot(None),
            Lead.parked_until <= today,
        )
        .all()
    )

    resurfaced = 0
    for lead in due:
        try:
            state_machine.transition(
                db, kind="lead", entity=lead, to_state="CONTACTED",
                user_id=None, reason="re-engage",
                ctx={"today": today},
            )
        except state_machine.TransitionError as e:
            # Should not happen (PARKED->CONTACTED with the date guard met), but
            # never let one bad row abort the batch.
            log.warning("parked re-surface skipped lead=%s err=%s", lead.id, e)
            continue
        resurfaced += 1
        if lead.owner_id:
            notify(
                db, user_ids=[lead.owner_id], actor_id=None,
                kind="lead_resurfaced",
                title=f"Back in your queue: {lead.full_name}",
                body="Its park period is over — time to re-engage.",
                email_context={"lead_name": lead.full_name, "actor_name": "", "from_state": "Parked", "to_state": "Contacted"},
                entity_type="lead", entity_id=lead.id,
                also_email=False,
                email_link_path=f"/admin/leads?id={lead.id}",
            )

    return {"checked": len(due), "resurfaced": resurfaced}
