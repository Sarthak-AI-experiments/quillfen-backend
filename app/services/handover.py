"""Handover checklist generation (M6 / AUT-10).

When an opportunity reaches CLOSED_WON, generate a one-per-opportunity handover
checklist record (requirement summary, agreed terms, onboarding date) for
delivery. Idempotent — re-running won't create duplicates.
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session

from app.models.conversion import Opportunity
from app.models.handover import HandoverChecklist
from app.services.activity import log as log_activity


def ensure_handover_for_won(db: Session, *, opportunity_id: str, actor_id: Optional[str]) -> Optional[HandoverChecklist]:
    """Create the handover checklist for a won opportunity if absent."""
    opp = db.query(Opportunity).filter(Opportunity.id == opportunity_id).first()
    if not opp or opp.state != "CLOSED_WON":
        return None

    existing = (
        db.query(HandoverChecklist)
        .filter(HandoverChecklist.opportunity_id == opportunity_id)
        .first()
    )
    if existing:
        return existing

    hc = HandoverChecklist(
        opportunity_id=opportunity_id,
        requirement_summary=opp.requirement_summary,
        agreed_terms=None,
        onboarding_date=None,
        status="open",
        created_by=actor_id,
    )
    db.add(hc)
    db.commit()
    db.refresh(hc)
    log_activity(db, entity_type="opportunity", entity_id=opportunity_id,
                 action="handover_generated", actor_id=actor_id,
                 payload={"handover_id": hc.id})
    return hc
