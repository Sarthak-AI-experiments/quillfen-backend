"""Pipeline board + stall detection (M4).

board(): leads and opportunities grouped by state for the Kanban view, scoped to
the caller's visibility. Drag-drop on the FE calls the existing transition
endpoints (/leads/{id}/transition, /conversions/{id}/transition) so the
server-side state-machine validator is the single source of truth — an invalid
drop comes back as 422 and the card snaps back.

Stall detection (AUT-08): PROPOSAL_SENT idle > 5 days OR NEGOTIATION idle > 7
days -> amber flag + top of owner's queue; at 2x the SLA -> escalate to BD_HEAD.
"Idle" = time since the last state transition into the current state.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone, timedelta
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.lead import Lead
from app.services.notification_text import status_label, fmt_date, fmt_date_range, fmt_time_range, days_label, person, excerpt
from app.models.conversion import Opportunity
from app.models.state_transition import StateTransition
from app.models.user import User
from app.models.permission import Profile
from app.services.notifications import notify


log = logging.getLogger(__name__)

LEAD_BOARD_STATES = ["NEW", "QUALIFIED", "CONTACTED", "IN_FOLLOW_UP", "ENGAGED",
                     "MEETING_SCHEDULED", "PARKED", "DISQUALIFIED"]
OPP_BOARD_STATES = ["MEETING_SCHEDULED", "PROPOSAL_SENT", "NEGOTIATION",
                    "CLOSED_WON", "CLOSED_LOST"]

# state -> SLA in days (idle beyond this = stalled/amber).
STALL_SLA_DAYS = {"PROPOSAL_SENT": 5, "NEGOTIATION": 7}

# Profile-pack SLA (hours from the discovery meeting): due-soon at 24h, breach at 48h.
PROFILE_SLA_SOON_HOURS = 24
PROFILE_SLA_BREACH_HOURS = 48

# Opportunity-document status flow: allowed forward transitions.
DOC_FLOW = {
    "draft": {"sent"},
    "sent": {"viewed", "signed", "declined"},
    "viewed": {"signed", "declined"},
    "signed": set(),
    "declined": set(),
}


def profile_pack_sla(*, discovery_meeting_at, feedback_at, now):
    """Compute (hours_elapsed, due_soon, breached) for a profile-pack item.

    Once feedback is received the SLA no longer counts. Pure helper so it's
    unit-testable without the router/FastAPI.
    """
    if not discovery_meeting_at or feedback_at:
        return None, False, False
    hrs = (now - discovery_meeting_at).total_seconds() / 3600.0
    if hrs > PROFILE_SLA_BREACH_HOURS:
        return round(hrs, 1), False, True
    if hrs >= PROFILE_SLA_SOON_HOURS:
        return round(hrs, 1), True, False
    return round(hrs, 1), False, False


def _scoped_lead_ids(db: Session, user_id: str) -> list[str]:
    from app.auth.permissions import filter_by_scope
    q = db.query(Lead.id).filter(Lead.deleted_at.is_(None))
    q = filter_by_scope(q, db=db, user_id=user_id, module="leads",
                        action="view", owner_column=Lead.owner_id)
    return [r[0] for r in q.all()]


def board(db: Session, *, user_id: str) -> dict:
    """Leads + opportunities grouped by state for the Kanban board."""
    from app.auth.permissions import filter_by_scope

    lq = db.query(Lead).filter(Lead.deleted_at.is_(None))
    lq = filter_by_scope(lq, db=db, user_id=user_id, module="leads",
                         action="view", owner_column=Lead.owner_id)
    leads = lq.all()

    visible_lead_ids = {l.id for l in leads}
    opps = (
        db.query(Opportunity)
        .filter(Opportunity.deleted_at.is_(None), Opportunity.lead_id.in_(visible_lead_ids or {""}))
        .all()
    )

    # Idle/stall flags for opportunities.
    stalls = {s["opportunity_id"]: s for s in detect_stalls(db, opp_ids=[o.id for o in opps])}

    lead_cols = {s: [] for s in LEAD_BOARD_STATES}
    for l in leads:
        if l.state in lead_cols:
            lead_cols[l.state].append({
                "id": l.id, "full_name": l.full_name, "state": l.state,
                "lead_score": l.lead_score, "owner_id": l.owner_id,
                "parked_until": l.parked_until.isoformat() if l.parked_until else None,
            })

    opp_cols = {s: [] for s in OPP_BOARD_STATES}
    for o in opps:
        if o.state in opp_cols:
            st = stalls.get(o.id)
            opp_cols[o.state].append({
                "id": o.id, "lead_id": o.lead_id, "state": o.state,
                "estimated_value": float(o.estimated_value) if o.estimated_value is not None else None,
                "currency": o.currency, "probability": o.probability,
                "expected_close_date": o.expected_close_date.isoformat() if o.expected_close_date else None,
                "stalled": bool(st), "amber": bool(st), "escalated": bool(st and st["escalated"]),
                "idle_days": st["idle_days"] if st else None,
            })

    return {
        "leads": {"order": LEAD_BOARD_STATES, "columns": lead_cols},
        "opportunities": {"order": OPP_BOARD_STATES, "columns": opp_cols},
    }


def _entered_state_at(db: Session, *, entity_type: str, entity_id: str, state: str) -> Optional[datetime]:
    """When the entity most recently transitioned INTO its current state."""
    row = (
        db.query(StateTransition.created_at)
        .filter(
            StateTransition.entity_type == entity_type,
            StateTransition.entity_id == entity_id,
            StateTransition.to_state == state,
        )
        .order_by(StateTransition.created_at.desc())
        .first()
    )
    return row[0] if row else None


def detect_stalls(db: Session, *, opp_ids: Optional[list[str]] = None, now: Optional[datetime] = None) -> list[dict]:
    """Return stall findings for opportunities in PROPOSAL_SENT / NEGOTIATION
    that have been idle beyond their SLA. `escalated` marks >= 2x SLA."""
    now = now or datetime.now(timezone.utc)
    q = db.query(Opportunity).filter(
        Opportunity.deleted_at.is_(None),
        Opportunity.state.in_(list(STALL_SLA_DAYS.keys())),
    )
    if opp_ids is not None:
        if not opp_ids:
            return []
        q = q.filter(Opportunity.id.in_(opp_ids))

    findings = []
    for o in q.all():
        sla = STALL_SLA_DAYS[o.state]
        entered = _entered_state_at(db, entity_type="opportunity", entity_id=o.id, state=o.state)
        anchor = entered or o.updated_at or o.created_at
        if anchor is None:
            continue
        idle = now - anchor
        idle_days = idle.total_seconds() / 86400.0
        if idle_days <= sla:
            continue
        findings.append({
            "opportunity_id": o.id,
            "lead_id": o.lead_id,
            "state": o.state,
            "sla_days": sla,
            "idle_days": round(idle_days, 1),
            "escalated": idle_days >= 2 * sla,
        })
    return findings


def _bd_head_user_ids(db: Session) -> list[str]:
    profile = db.query(Profile).filter(Profile.name == "BD_HEAD").first()
    if not profile:
        return []
    return [r[0] for r in db.query(User.id).filter(User.profile_id == profile.id, User.active.is_(True)).all()]


def run_stall_detection(db: Session) -> dict:
    """Celery entry point. Amber-flags stalled deals (owner notification) and
    escalates 2x-SLA breaches to BD_HEAD."""
    findings = detect_stalls(db)
    if not findings:
        return {"stalled": 0, "escalated": 0}

    bd_heads = _bd_head_user_ids(db)
    escalated = 0
    for f in findings:
        opp = db.query(Opportunity).filter(Opportunity.id == f["opportunity_id"]).first()
        owner = db.query(Lead.owner_id, Lead.full_name).filter(Lead.id == f["lead_id"]).first()
        owner_id = owner[0] if owner else None
        deal_name = (owner[1] if owner else None) or "Deal"
        ctx = {"lead_name": deal_name, "actor_name": "", "from_state": "",
               "to_state": status_label(f["state"]), "idle_days": str(f["idle_days"]), "sla_days": str(f["sla_days"])}
        if owner_id:
            notify(db, user_ids=[owner_id], actor_id=None, kind="deal_stalled",
                   title=f"Deal stalled: {deal_name}",
                   body=f"{f['idle_days']} days in {status_label(f['state'])} — SLA is {f['sla_days']}.",
                   entity_type="opportunity", entity_id=f["opportunity_id"],
                   also_email=False,
                   email_link_path=f"/admin/opportunities?id={f['opportunity_id']}",
                   email_context=ctx)
        if f["escalated"] and bd_heads:
            escalated += 1
            notify(db, user_ids=bd_heads, actor_id=None, kind="deal_stall_escalation",
                   title=f"Escalation: {deal_name} stalled {f['idle_days']} days",
                   body=f"{status_label(f['state'])} · more than twice the {f['sla_days']}-day SLA.",
                   entity_type="opportunity", entity_id=f["opportunity_id"],
                   also_email=True,
                   email_link_path=f"/admin/opportunities?id={f['opportunity_id']}",
                   email_context=ctx, bd_copy=False)
    return {"stalled": len(findings), "escalated": escalated}
