"""Lead duplicate detection + merge (M1).

A new lead is a duplicate of an existing one when:
  - same primary_email (case-insensitive), OR
  - same full_name (case-insensitive) AND same account (resolved via the lead's
    contact -> company).

Detection runs at entry (create + CSV import). Merge keeps the surviving lead
and re-points all child records (activities, opportunities, documents,
state_transitions, cadence enrollments) to it, then soft-deletes the loser.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.lead import Lead
from app.models.company import CompanyContact
from app.models.activity import Activity
from app.models.conversion import Opportunity
from app.models.document import Document
from app.models.state_transition import StateTransition
from app.models.cadence import CadenceEnrollment


def _account_for_contact(db: Session, contact_id: Optional[str]) -> Optional[str]:
    if not contact_id:
        return None
    c = db.query(CompanyContact.company_id).filter(CompanyContact.id == contact_id).first()
    return c[0] if c else None


def find_duplicates(
    db: Session,
    *,
    full_name: Optional[str],
    primary_email: Optional[str],
    contact_id: Optional[str] = None,
    exclude_id: Optional[str] = None,
) -> List[Lead]:
    """Return existing (non-deleted) leads that duplicate the given identity.

    Match on email OR (name + same account). Empty/None fields never match.
    """
    matches: dict[str, Lead] = {}

    base = db.query(Lead).filter(Lead.deleted_at.is_(None))
    if exclude_id:
        base = base.filter(Lead.id != exclude_id)

    # Rule 1: same email (case-insensitive).
    if primary_email:
        for row in base.filter(
            func.lower(Lead.primary_email) == primary_email.strip().lower()
        ).all():
            matches[row.id] = row

    # Rule 2: same name + same account.
    if full_name:
        account_id = _account_for_contact(db, contact_id)
        name_matches = base.filter(
            func.lower(Lead.full_name) == full_name.strip().lower()
        ).all()
        for row in name_matches:
            if account_id is None:
                # No account context to compare — name-only is too weak to flag
                # unless email already matched, so skip here.
                continue
            if _account_for_contact(db, row.contact_id) == account_id:
                matches[row.id] = row

    return list(matches.values())


def merge_leads(db: Session, *, survivor_id: str, loser_id: str, actor_id: Optional[str]) -> Lead:
    """Merge `loser` into `survivor`: re-point all child records, then soft-delete
    the loser. Returns the survivor. Activities are preserved (re-pointed)."""
    if survivor_id == loser_id:
        raise ValueError("Cannot merge a lead into itself.")

    survivor = db.query(Lead).filter(Lead.id == survivor_id, Lead.deleted_at.is_(None)).first()
    loser = db.query(Lead).filter(Lead.id == loser_id, Lead.deleted_at.is_(None)).first()
    if not survivor or not loser:
        raise ValueError("Both leads must exist and be active to merge.")

    # Re-point polymorphic children that reference the loser by entity_id.
    db.query(Activity).filter(
        Activity.entity_type == "lead", Activity.entity_id == loser_id
    ).update({Activity.entity_id: survivor_id}, synchronize_session=False)
    db.query(Document).filter(
        Document.entity_type == "lead", Document.entity_id == loser_id
    ).update({Document.entity_id: survivor_id}, synchronize_session=False)
    db.query(StateTransition).filter(
        StateTransition.entity_type == "lead", StateTransition.entity_id == loser_id
    ).update({StateTransition.entity_id: survivor_id}, synchronize_session=False)

    # FK children.
    db.query(Opportunity).filter(Opportunity.lead_id == loser_id).update(
        {Opportunity.lead_id: survivor_id}, synchronize_session=False
    )
    db.query(CadenceEnrollment).filter(CadenceEnrollment.lead_id == loser_id).update(
        {CadenceEnrollment.lead_id: survivor_id}, synchronize_session=False
    )

    # Fill blank survivor fields from the loser (don't overwrite existing data).
    for field in ("primary_email", "primary_phone", "source", "contact_id",
                  "demand_signal", "notes"):
        if getattr(survivor, field) in (None, "") and getattr(loser, field) not in (None, ""):
            setattr(survivor, field, getattr(loser, field))

    loser.deleted_at = datetime.now(timezone.utc)
    db.add(Activity(
        entity_type="lead", entity_id=survivor_id, action="merged",
        actor_id=actor_id, payload={"merged_from": loser_id},
    ))
    db.commit()
    db.refresh(survivor)
    return survivor
