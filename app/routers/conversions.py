"""Opportunity (deal) endpoints.

The `conversions` table is now the Opportunity entity. Endpoints stay under
/conversions for back-compat but operate on opportunities; the canonical
/opportunities alias is registered in main.py. State changes go through the
state machine (POST /{id}/transition) and return 422 on illegal transitions.
"""
from datetime import datetime, timezone
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.services.notification_text import status_label, fmt_date, fmt_date_range, fmt_time_range, days_label, person, excerpt
from app.auth.permissions import require, filter_by_scope
from app.models.conversion import Opportunity
from app.models.lead import Lead
from app.services.entity_settings import load_definitions
from app.services.conversions import create_opportunity
from app.services import state_machine
from app.services.notifications import notify
from app.schemas.custom_fields import validate_custom_fields_payload
from app.schemas.conversion import (
    OpportunityCreate, OpportunityUpdate, OpportunityOut, OpportunityTransitionRequest,
)

router = APIRouter(prefix="/conversions", tags=["Opportunities"])

ENTITY = "conversion"  # entity_type key for custom-field definitions (unchanged)


def _to_out(o: Opportunity) -> OpportunityOut:
    return OpportunityOut(
        id=o.id,
        lead_id=o.lead_id,
        account_id=o.account_id,
        state=o.state,
        requirement_summary=o.requirement_summary,
        roles_required=o.roles_required,
        engagement_model=o.engagement_model,
        estimated_value=o.estimated_value,
        currency=o.currency,
        probability=o.probability,
        expected_close_date=o.expected_close_date,
        loss_reason=o.loss_reason,
        notes=o.notes,
        cadence_enrollment_id=o.cadence_enrollment_id,
        converted_by=o.converted_by,
        custom_fields=o.custom_fields or {},
        created_at=o.created_at,
        updated_at=o.updated_at,
    )


def _visible_lead_ids(db: Session, current: dict, action: str) -> list[str]:
    q = db.query(Lead.id).filter(Lead.deleted_at.is_(None))
    q = filter_by_scope(
        q, db=db, user_id=current["id"],
        module="leads", action="view", owner_column=Lead.owner_id,
    )
    return [r[0] for r in q.all()]


@router.get("", response_model=List[OpportunityOut])
def list_(
    lead_id: Optional[str] = Query(None),
    state: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current: dict = Depends(require("opportunities", "view")),
):
    visible = _visible_lead_ids(db, current, "view")
    if not visible:
        return []
    q = db.query(Opportunity).filter(
        Opportunity.deleted_at.is_(None),
        Opportunity.lead_id.in_(visible),
    )
    if lead_id:
        if lead_id not in visible:
            return []
        q = q.filter(Opportunity.lead_id == lead_id)
    if state:
        q = q.filter(Opportunity.state == state)
    rows = q.order_by(Opportunity.created_at.desc()).limit(500).all()
    return [_to_out(r) for r in rows]


@router.post("", response_model=OpportunityOut)
def create(
    body: OpportunityCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("opportunities", "create")),
):
    lead_q = db.query(Lead).filter(Lead.id == body.lead_id, Lead.deleted_at.is_(None))
    lead_q = filter_by_scope(
        lead_q, db=db, user_id=current["id"],
        module="leads", action="edit", owner_column=Lead.owner_id,
    )
    if not lead_q.first():
        raise HTTPException(status_code=404, detail="Lead not found")

    defs = load_definitions(db, ENTITY)
    try:
        cf = validate_custom_fields_payload(defs, body.custom_fields, enforce_required=True)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    opp = create_opportunity(
        db,
        lead_id=body.lead_id,
        actor_id=current["id"],
        account_id=body.account_id,
        requirement_summary=body.requirement_summary,
        roles_required=body.roles_required,
        engagement_model=body.engagement_model,
        estimated_value=body.estimated_value,
        currency=body.currency,
        expected_close_date=body.expected_close_date,
        notes=body.notes,
        cadence_enrollment_id=body.cadence_enrollment_id,
        custom_fields=cf,
    )
    return _to_out(opp)


def _get_visible_opp(db: Session, current: dict, opp_id: str, action: str) -> Opportunity:
    opp = db.query(Opportunity).filter(
        Opportunity.id == opp_id, Opportunity.deleted_at.is_(None)
    ).first()
    if not opp:
        raise HTTPException(status_code=404, detail="Opportunity not found")
    lead_q = db.query(Lead.id).filter(Lead.id == opp.lead_id, Lead.deleted_at.is_(None))
    lead_q = filter_by_scope(
        lead_q, db=db, user_id=current["id"],
        module="leads", action="view", owner_column=Lead.owner_id,
    )
    if not lead_q.first():
        raise HTTPException(status_code=404, detail="Opportunity not found")
    return opp


@router.get("/{opp_id}", response_model=OpportunityOut)
def get_one(
    opp_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("opportunities", "view")),
):
    return _to_out(_get_visible_opp(db, current, opp_id, "view"))


@router.patch("/{opp_id}", response_model=OpportunityOut)
def update_opportunity(
    opp_id: str,
    data: OpportunityUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("opportunities", "edit")),
):
    """Edit opportunity fields. Commercial fields are LOCKED once CLOSED_WON
    (AUT-10) — any edit to a won deal is rejected with 422."""
    opp = _get_visible_opp(db, current, opp_id, "edit")
    if opp.state == "CLOSED_WON":
        raise HTTPException(
            status_code=422,
            detail="Opportunity is CLOSED_WON; commercial fields are locked.",
        )
    fields = data.model_dump(exclude_unset=True)
    for k, v in fields.items():
        if k == "currency" and v:
            v = v.upper()
        setattr(opp, k, v)
    db.commit()
    db.refresh(opp)
    return _to_out(opp)


@router.post("/{opp_id}/transition", response_model=OpportunityOut)
def transition_opp(
    opp_id: str,
    body: OpportunityTransitionRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("opportunities", "edit")),
):
    opp = _get_visible_opp(db, current, opp_id, "edit")
    from_state = opp.state
    try:
        state_machine.transition(
            db, kind="opportunity", entity=opp, to_state=body.to_state,
            user_id=current["id"], reason=body.reason,
            ctx={
                "loss_reason": body.loss_reason,
                "requirement_summary": body.requirement_summary,
            },
        )
    except state_machine.TransitionError as e:
        raise HTTPException(status_code=422, detail=e.message)

    # CLOSED_WON -> generate the handover checklist (commercial fields are now
    # effectively locked: the opportunity is terminal, so further transitions
    # are rejected by the state machine).
    if opp.state == "CLOSED_WON":
        from app.services.handover import ensure_handover_for_won
        ensure_handover_for_won(db, opportunity_id=opp.id, actor_id=current["id"])

    # CLOSED_LOST -> 60-day re-engage task carrying the loss context (AUT-09).
    if opp.state == "CLOSED_LOST":
        from datetime import timedelta
        from app.models.task import Task
        lead_row = db.query(Lead).filter(Lead.id == opp.lead_id).first()
        due = datetime.now(timezone.utc) + timedelta(days=60)
        db.add(Task(
            entity_type="opportunity", entity_id=opp.id,
            title=f"Re-engage lost deal: {lead_row.full_name if lead_row else opp.lead_id}",
            description=f"Lost reason: {opp.loss_reason or 'n/a'}. Revisit after 60 days.",
            status="todo", priority="normal", due_at=due,
            assignee_id=(lead_row.owner_id if lead_row else None) or current["id"],
            originator_id=current["id"],
        ))
        db.commit()

    owner = db.query(Lead.owner_id, Lead.full_name).filter(Lead.id == opp.lead_id).first()
    if owner and owner[0]:
        notify(
            db, user_ids=[owner[0]], actor_id=current["id"],
            kind="opportunity_state_changed",
            title=f"{owner[1]} → {status_label(opp.state)}",
            body=f"Moved from {status_label(from_state)} to {status_label(opp.state)} by {person(current.get('name'))}.",
            email_context={"lead_name": owner[1] or "Deal", "actor_name": person(current.get("name")), "from_state": status_label(from_state), "to_state": status_label(opp.state)},
            entity_type="opportunity", entity_id=opp.id,
            payload={"from": from_state, "to": opp.state},
            also_email=True, email_link_path=f"/admin/opportunities?id={opp.id}",
        )
    return _to_out(opp)


@router.delete("/{opp_id}")
def soft_delete(
    opp_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("opportunities", "delete", min_scope="team")),
):
    opp = _get_visible_opp(db, current, opp_id, "delete")
    opp.deleted_at = datetime.now(timezone.utc)
    db.commit()
    return {"ok": True}
