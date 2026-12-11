"""Outreach Hub endpoints (M3): call logging, LinkedIn quick-log, email touches,
send-window check, and the weekly compliance (override) report.

All touches are scoped via the lead's `leads` permission. Outbound email/call
touches enforce the send window and require an override_reason when outside it.
"""
from datetime import datetime, timedelta, timezone
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.auth.permissions import require, filter_by_scope
from app.models.lead import Lead
from app.models.sequence import SendWindowOverride
from app.services import outreach as outreach_svc
from app.schemas.outreach import (
    TouchOut, CallLogRequest, LinkedInLogRequest, EmailTouchRequest,
    SendWindowCheckResponse, ComplianceReportResponse, ComplianceOverrideRow,
)

router = APIRouter(prefix="/outreach", tags=["Outreach"])


def _assert_lead_editable(db: Session, current: dict, lead_id: str) -> Lead:
    q = db.query(Lead).filter(Lead.id == lead_id, Lead.deleted_at.is_(None))
    q = filter_by_scope(q, db=db, user_id=current["id"],
                        module="leads", action="edit", owner_column=Lead.owner_id)
    lead = q.first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    return lead


def _touch_out(a) -> TouchOut:
    return TouchOut(
        id=a.id, entity_type=a.entity_type, entity_id=a.entity_id,
        touch_type=a.touch_type, direction=a.direction, outcome=a.outcome,
        contact_id=a.contact_id, template_id=a.template_id,
        occurred_at=a.occurred_at, next_action_date=a.next_action_date,
        created_at=a.created_at,
    )


@router.get("/send-window/check", response_model=SendWindowCheckResponse)
def check_send_window(
    contact_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "view")),
):
    return SendWindowCheckResponse(**outreach_svc.check_send_window(db, contact_id=contact_id))


@router.post("/call", response_model=TouchOut)
def log_call(
    data: CallLogRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit")),
):
    _assert_lead_editable(db, current, data.lead_id)
    try:
        act = outreach_svc.log_touch(
            db, lead_id=data.lead_id, actor_id=current["id"],
            touch_type="call", direction="outbound", outcome=data.outcome,
            contact_id=data.contact_id, occurred_at=data.occurred_at,
            next_action_date=data.next_action_date,
            override_reason=data.override_reason, enforce_window=True,
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return _touch_out(act)


@router.post("/linkedin", response_model=TouchOut)
def log_linkedin(
    data: LinkedInLogRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit")),
):
    _assert_lead_editable(db, current, data.lead_id)
    # LinkedIn quick-logs are manual records; no send-window enforcement.
    act = outreach_svc.log_touch(
        db, lead_id=data.lead_id, actor_id=current["id"],
        touch_type="linkedin_touch",
        direction="inbound" if data.action == "accepted" else "outbound",
        outcome=None, contact_id=data.contact_id,
        next_action_date=data.next_action_date, enforce_window=False,
    )
    # Record the specific LinkedIn action in the payload for analytics.
    act.payload = {**(act.payload or {}), "linkedin_action": data.action}
    db.commit()
    db.refresh(act)
    return _touch_out(act)


@router.post("/email", response_model=TouchOut)
def log_email_touch(
    data: EmailTouchRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leads", "edit")),
):
    _assert_lead_editable(db, current, data.lead_id)
    touch = "email_out" if data.direction == "outbound" else "email_in"
    try:
        act = outreach_svc.log_touch(
            db, lead_id=data.lead_id, actor_id=current["id"],
            touch_type=touch, direction=data.direction, outcome=data.outcome,
            contact_id=data.contact_id, template_id=data.template_id,
            occurred_at=data.occurred_at, next_action_date=data.next_action_date,
            override_reason=data.override_reason, enforce_window=True,
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return _touch_out(act)


@router.get("/compliance-report", response_model=ComplianceReportResponse)
def compliance_report(
    days: int = Query(7, ge=1, le=90),
    db: Session = Depends(get_db),
    # Bulk-export-grade visibility: BD_HEAD / ADMIN.
    current: dict = Depends(require("reports", "view", min_scope="all")),
):
    since = datetime.now(timezone.utc) - timedelta(days=days)
    rows = (
        db.query(SendWindowOverride)
        .filter(SendWindowOverride.attempted_at >= since)
        .order_by(SendWindowOverride.attempted_at.desc())
        .limit(1000)
        .all()
    )
    return ComplianceReportResponse(
        total=len(rows),
        rows=[
            ComplianceOverrideRow(
                id=r.id, user_id=r.user_id, lead_id=r.lead_id, channel=r.channel,
                override_reason=r.override_reason, attempted_at=r.attempted_at,
                contact_timezone=r.contact_timezone,
            ) for r in rows
        ],
    )
