"""Pipeline + opportunity-documents endpoints (M4/M6).

- GET /pipeline/board — Kanban data grouped by state.
- GET /pipeline/stalls — current stall findings (amber/escalated).
- Handover checklist: GET/PATCH on the won-deal record.
- Profile-pack tracker: CRUD + computed 24–48h SLA state.
- Opportunity documents: register with doc_type + status workflow
  (draft->sent->viewed->signed/declined) with timestamps + versioning.

Drag-drop transitions are NOT here — the FE calls /leads/{id}/transition and
/conversions/{id}/transition (the state-machine validator), so an invalid drop
returns 422 and the card snaps back.
"""
from datetime import datetime, timezone
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database import get_db
from app.auth.jwt import get_current_user
from app.auth.permissions import require, filter_by_scope
from app.models.lead import Lead
from app.models.conversion import Opportunity
from app.models.document import Document
from app.models.handover import HandoverChecklist, ProfilePackItem
from app.services import pipeline as pipeline_svc
from app.services import s3
from app.services.activity import log as log_activity
from app.schemas.pipeline import (
    BoardResponse, StallFinding,
    HandoverUpdate, HandoverOut,
    ProfilePackCreate, ProfilePackUpdate, ProfilePackOut,
    OppDocRegister, OppDocStatusUpdate, OppDocOut,
)

from app.services.pipeline import (
    DOC_FLOW, PROFILE_SLA_SOON_HOURS, PROFILE_SLA_BREACH_HOURS, profile_pack_sla,
)

router = APIRouter(prefix="/pipeline", tags=["Pipeline"])


# ── Board + stalls ──────────────────────────────────────────────────────────

@router.get("/board", response_model=BoardResponse)
def get_board(
    db: Session = Depends(get_db),
    current: dict = Depends(require("pipeline", "view")),
):
    return BoardResponse(**pipeline_svc.board(db, user_id=current["id"]))


@router.get("/stalls", response_model=List[StallFinding])
def get_stalls(
    db: Session = Depends(get_db),
    current: dict = Depends(require("pipeline", "view")),
):
    return [StallFinding(**f) for f in pipeline_svc.detect_stalls(db)]


# ── Opportunity visibility helper (via owning lead's scope) ─────────────────

def _visible_opp(db: Session, current: dict, opp_id: str) -> Opportunity:
    opp = db.query(Opportunity).filter(
        Opportunity.id == opp_id, Opportunity.deleted_at.is_(None)
    ).first()
    if not opp:
        raise HTTPException(status_code=404, detail="Opportunity not found")
    q = db.query(Lead.id).filter(Lead.id == opp.lead_id, Lead.deleted_at.is_(None))
    q = filter_by_scope(q, db=db, user_id=current["id"], module="leads",
                        action="view", owner_column=Lead.owner_id)
    if not q.first():
        raise HTTPException(status_code=404, detail="Opportunity not found")
    return opp


# ── Handover checklist ──────────────────────────────────────────────────────

def _handover_out(h: HandoverChecklist) -> HandoverOut:
    return HandoverOut(
        id=h.id, opportunity_id=h.opportunity_id,
        requirement_summary=h.requirement_summary, agreed_terms=h.agreed_terms,
        onboarding_date=h.onboarding_date, status=h.status, notes=h.notes,
        created_by=h.created_by, created_at=h.created_at, updated_at=h.updated_at,
    )


@router.get("/opportunities/{opp_id}/handover", response_model=HandoverOut)
def get_handover(
    opp_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("opportunities", "view")),
):
    _visible_opp(db, current, opp_id)
    h = db.query(HandoverChecklist).filter(HandoverChecklist.opportunity_id == opp_id).first()
    if not h:
        raise HTTPException(status_code=404, detail="No handover checklist (deal not won yet?)")
    return _handover_out(h)


@router.patch("/opportunities/{opp_id}/handover", response_model=HandoverOut)
def update_handover(
    opp_id: str,
    data: HandoverUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("opportunities", "edit")),
):
    _visible_opp(db, current, opp_id)
    h = db.query(HandoverChecklist).filter(HandoverChecklist.opportunity_id == opp_id).first()
    if not h:
        raise HTTPException(status_code=404, detail="No handover checklist")
    for k, v in data.model_dump(exclude_unset=True).items():
        setattr(h, k, v)
    db.commit()
    db.refresh(h)
    return _handover_out(h)


# ── Profile-pack tracker ────────────────────────────────────────────────────

def _pack_out(p: ProfilePackItem, *, now: datetime) -> ProfilePackOut:
    elapsed, soon, breached = profile_pack_sla(
        discovery_meeting_at=p.discovery_meeting_at, feedback_at=p.feedback_at, now=now,
    )
    return ProfilePackOut(
        id=p.id, opportunity_id=p.opportunity_id, candidate_id=p.candidate_id,
        candidate_name=p.candidate_name, status=p.status, sent_at=p.sent_at,
        discovery_meeting_at=p.discovery_meeting_at, client_feedback=p.client_feedback,
        feedback_at=p.feedback_at, sla_hours_elapsed=elapsed,
        sla_due_soon=soon, sla_breached=breached,
        created_at=p.created_at, updated_at=p.updated_at,
    )


@router.get("/opportunities/{opp_id}/profile-pack", response_model=List[ProfilePackOut])
def list_profile_pack(
    opp_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("opportunities", "view")),
):
    _visible_opp(db, current, opp_id)
    now = datetime.now(timezone.utc)
    rows = (
        db.query(ProfilePackItem)
        .filter(ProfilePackItem.opportunity_id == opp_id)
        .order_by(ProfilePackItem.created_at.desc())
        .all()
    )
    return [_pack_out(r, now=now) for r in rows]


@router.post("/profile-pack", response_model=ProfilePackOut)
def add_profile_pack_item(
    data: ProfilePackCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("opportunities", "edit")),
):
    _visible_opp(db, current, data.opportunity_id)
    p = ProfilePackItem(
        opportunity_id=data.opportunity_id,
        candidate_id=data.candidate_id,
        candidate_name=data.candidate_name,
        status="sent",
        sent_at=datetime.now(timezone.utc),
        discovery_meeting_at=data.discovery_meeting_at,
        created_by=current["id"],
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    log_activity(db, entity_type="opportunity", entity_id=data.opportunity_id,
                 action="profile_sent", actor_id=current["id"],
                 payload={"profile_pack_id": p.id, "candidate": p.candidate_name})
    return _pack_out(p, now=datetime.now(timezone.utc))


@router.patch("/profile-pack/{item_id}", response_model=ProfilePackOut)
def update_profile_pack_item(
    item_id: str,
    data: ProfilePackUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("opportunities", "edit")),
):
    p = db.query(ProfilePackItem).filter(ProfilePackItem.id == item_id).first()
    if not p:
        raise HTTPException(status_code=404, detail="Profile-pack item not found")
    _visible_opp(db, current, p.opportunity_id)
    fields = data.model_dump(exclude_unset=True)
    if "client_feedback" in fields and fields["client_feedback"]:
        p.feedback_at = datetime.now(timezone.utc)
    for k, v in fields.items():
        setattr(p, k, v)
    db.commit()
    db.refresh(p)
    return _pack_out(p, now=datetime.now(timezone.utc))


# ── Opportunity documents (doc_type + status workflow) ──────────────────────

def _doc_out(d: Document) -> OppDocOut:
    return OppDocOut(
        id=d.id, opportunity_id=d.entity_id, name=d.name, doc_type=d.doc_type,
        version=d.version, status=d.status, sent_at=d.sent_at, signed_at=d.signed_at,
        content_type=d.content_type, size_bytes=d.size_bytes,
        uploaded_by=d.uploaded_by, created_at=d.created_at,
    )


@router.get("/opportunities/{opp_id}/documents", response_model=List[OppDocOut])
def list_opp_documents(
    opp_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("documents", "view")),
):
    _visible_opp(db, current, opp_id)
    rows = (
        db.query(Document)
        .filter(
            Document.deleted_at.is_(None),
            Document.entity_type == "opportunity",
            Document.entity_id == opp_id,
            Document.doc_type.isnot(None),
        )
        .order_by(Document.created_at.desc())
        .all()
    )
    return [_doc_out(r) for r in rows]


@router.post("/documents", response_model=OppDocOut)
def register_opp_document(
    data: OppDocRegister,
    db: Session = Depends(get_db),
    current: dict = Depends(require("documents", "create")),
):
    """Register an uploaded opportunity document. Auto-versions per (opportunity,
    doc_type): each new upload of the same type bumps the version."""
    _visible_opp(db, current, data.opportunity_id)
    head = s3.head_object(data.s3_key)
    if head is None:
        raise HTTPException(status_code=400, detail="File not found in storage; upload it first")

    max_v = (
        db.query(func.max(Document.version))
        .filter(
            Document.entity_type == "opportunity",
            Document.entity_id == data.opportunity_id,
            Document.doc_type == data.doc_type,
            Document.deleted_at.is_(None),
        )
        .scalar()
    ) or 0

    d = Document(
        entity_type="opportunity", entity_id=data.opportunity_id,
        name=data.name, s3_key=data.s3_key,
        content_type=data.content_type or head.get("ContentType"),
        size_bytes=data.size_bytes or head.get("ContentLength"),
        doc_type=data.doc_type, version=max_v + 1, status="draft",
        uploaded_by=current["id"],
    )
    db.add(d)
    db.commit()
    db.refresh(d)
    log_activity(db, entity_type="opportunity", entity_id=data.opportunity_id,
                 action="document_uploaded", actor_id=current["id"],
                 payload={"document_id": d.id, "doc_type": d.doc_type, "version": d.version})
    return _doc_out(d)


@router.patch("/documents/{doc_id}/status", response_model=OppDocOut)
def update_doc_status(
    doc_id: str,
    data: OppDocStatusUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("documents", "edit")),
):
    """Advance a document through draft->sent->viewed->signed/declined. Illegal
    transitions return 422."""
    d = db.query(Document).filter(
        Document.id == doc_id, Document.deleted_at.is_(None),
        Document.entity_type == "opportunity",
    ).first()
    if not d:
        raise HTTPException(status_code=404, detail="Document not found")
    _visible_opp(db, current, d.entity_id)

    cur = d.status or "draft"
    if data.status != cur and data.status not in DOC_FLOW.get(cur, set()):
        allowed = ", ".join(sorted(DOC_FLOW.get(cur, set()))) or "none (terminal)"
        raise HTTPException(
            status_code=422,
            detail=f"Illegal document status {cur} → {data.status}. Allowed: {allowed}.",
        )
    d.status = data.status
    now = datetime.now(timezone.utc)
    if data.status == "sent" and d.sent_at is None:
        d.sent_at = now
    if data.status == "signed":
        d.signed_at = now
    db.commit()
    db.refresh(d)
    log_activity(db, entity_type="opportunity", entity_id=d.entity_id,
                 action="document_status_changed", actor_id=current["id"],
                 payload={"document_id": d.id, "status": d.status})
    return _doc_out(d)
