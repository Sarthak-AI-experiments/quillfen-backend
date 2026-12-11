"""Opportunity (deal) helpers.

The `conversions` table was reshaped from an append-only conversion event log
into the stateful Opportunity deal entity. Opportunities are created by
converting a lead on MEETING_SCHEDULED (1:1, lead_id required). Cadence
attribution survives via cadence_enrollment_id.

State changes go through app.services.state_machine, NOT through ad-hoc updates
here — there is intentionally no `maybe_auto_convert_on_status` anymore (the
old auto-emit-event model is gone).
"""
from typing import Optional

from sqlalchemy.orm import Session

from app.models.conversion import Opportunity
from app.models.user import User
from app.services.notification_text import status_label, fmt_date, fmt_date_range, fmt_time_range, days_label, person, excerpt
from app.models.cadence import CadenceEnrollment
from app.models.lead import Lead
from app.models.state_transition import StateTransition
from app.services.activity import log as log_activity
from app.services.notifications import notify


def _active_enrollment_for(db: Session, lead_id: str) -> Optional[str]:
    e = (
        db.query(CadenceEnrollment)
        .filter(
            CadenceEnrollment.lead_id == lead_id,
            CadenceEnrollment.status.in_(("active", "paused", "completed")),
        )
        .order_by(CadenceEnrollment.started_at.desc())
        .first()
    )
    return e.id if e else None


def create_opportunity(
    db: Session,
    *,
    lead_id: str,
    actor_id: Optional[str],
    account_id: Optional[str] = None,
    requirement_summary: Optional[str] = None,
    roles_required=None,
    engagement_model: Optional[str] = None,
    estimated_value=None,
    currency: Optional[str] = None,
    expected_close_date=None,
    notes: Optional[str] = None,
    cadence_enrollment_id: Optional[str] = None,
    custom_fields: Optional[dict] = None,
) -> Opportunity:
    """Convert a lead into an opportunity (starts at MEETING_SCHEDULED)."""
    enr = cadence_enrollment_id or _active_enrollment_for(db, lead_id)

    # Default the account from the lead's contact if not supplied.
    if account_id is None:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if lead is not None and lead.contact_id:
            from app.models.company import CompanyContact
            contact = db.query(CompanyContact).filter(CompanyContact.id == lead.contact_id).first()
            if contact is not None:
                account_id = contact.company_id

    opp = Opportunity(
        lead_id=lead_id,
        account_id=account_id,
        state="MEETING_SCHEDULED",
        probability=30,
        requirement_summary=requirement_summary,
        roles_required=roles_required,
        engagement_model=engagement_model,
        estimated_value=estimated_value,
        currency=(currency.upper() if currency else None),
        expected_close_date=expected_close_date,
        notes=notes,
        cadence_enrollment_id=enr,
        converted_by=actor_id,
        custom_fields=custom_fields or {},
    )
    db.add(opp)
    db.commit()
    db.refresh(opp)

    # Seed the immutable state log with the creation row.
    db.add(StateTransition(
        entity_type="opportunity", entity_id=opp.id,
        from_state=None, to_state="MEETING_SCHEDULED",
        user_id=actor_id, reason="converted from lead",
    ))
    db.commit()

    log_activity(
        db, entity_type="opportunity", entity_id=opp.id,
        action="created", actor_id=actor_id,
        payload={"lead_id": lead_id, "state": opp.state},
    )

    # Notify the lead owner that a deal was created.
    owner = db.query(Lead.owner_id, Lead.full_name).filter(Lead.id == lead_id).first()
    if owner and owner[0]:
        actor_name = db.query(User.name).filter(User.id == actor_id).scalar() if actor_id else None
        notify(
            db, user_ids=[owner[0]], actor_id=actor_id,
            kind="opportunity_created", title=f"Deal created: {owner[1]}",
            body=f"{person(actor_name)} converted the lead into a deal.",
            email_context={"lead_name": owner[1] or "Deal", "actor_name": person(actor_name), "from_state": "", "to_state": status_label(opp.state)},
            entity_type="opportunity", entity_id=opp.id,
            also_email=True, email_link_path=f"/admin/opportunities?id={opp.id}",
        )
    return opp
