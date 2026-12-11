from typing import List
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.auth.jwt import get_current_user, require_non_candidate
from app.auth.permissions import require, filter_by_scope
from app.models.candidate import Candidate, CandidateEngagement
from app.models.company import Company
from app.services.activity import log as log_activity
from app.schemas.candidate import EngagementCreate, EngagementUpdate, EngagementOut

router = APIRouter(prefix="/candidates/{candidate_id}/engagements", tags=["Candidate Engagements"])


def _assert_candidate_visible(
    db: Session, user_id: str, candidate_id: str, action: str = "view",
) -> None:
    q = db.query(Candidate).filter(Candidate.id == candidate_id, Candidate.deleted_at.is_(None))
    q = filter_by_scope(
        q, db=db, user_id=user_id,
        module="candidates", action=action, owner_column=Candidate.owner_id,
    )
    if not q.first():
        raise HTTPException(status_code=404, detail="Candidate not found")


def _to_out(e: CandidateEngagement) -> EngagementOut:
    return EngagementOut(
        id=e.id,
        candidate_id=e.candidate_id,
        company_id=e.company_id,
        engagement_type=e.engagement_type,
        role_title=e.role_title,
        status=e.status,
        started_at=e.started_at,
        ended_at=e.ended_at,
        notes=e.notes,
        created_at=e.created_at,
        updated_at=e.updated_at,
    )


@router.get("", response_model=List[EngagementOut])
def list_(
    candidate_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("candidates", "view")),
):
    _assert_candidate_visible(db, current["id"], candidate_id, "view")
    rows = (
        db.query(CandidateEngagement)
        .filter(CandidateEngagement.candidate_id == candidate_id)
        .order_by(CandidateEngagement.created_at.desc())
        .all()
    )
    return [_to_out(r) for r in rows]


@router.post("", response_model=EngagementOut)
def create(
    candidate_id: str,
    data: EngagementCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("candidates", "edit")),
):
    _assert_candidate_visible(db, current["id"], candidate_id, "edit")
    # Retired for NEW records (2026-08-29): vendor submissions are tracked on
    # the requirement itself now — a vendor float creates a JDAssignment with
    # the vendor share attached, which carries the rate, the reply and the
    # profiles. A hand-typed engagement row was a second, poorer copy of that.
    # Existing rows keep the value and still render and edit.
    if data.engagement_type == "vendor_submission":
        raise HTTPException(
            status_code=400,
            detail=(
                "Vendor submissions are tracked on the requirement — float it "
                "to the vendor from the Requirements page instead."
            ),
        )
    if not db.query(Company).filter(Company.id == data.company_id).first():
        raise HTTPException(status_code=404, detail="Company not found")
    e = CandidateEngagement(
        candidate_id=candidate_id,
        company_id=data.company_id,
        engagement_type=data.engagement_type,
        role_title=data.role_title,
        status=data.status,
        started_at=data.started_at,
        ended_at=data.ended_at,
        notes=data.notes,
        created_by=current["id"],
    )
    db.add(e)
    db.commit()
    db.refresh(e)

    payload = {"engagement_id": e.id, "company_id": e.company_id, "engagement_type": e.engagement_type, "role_title": e.role_title}
    log_activity(db, entity_type="candidate", entity_id=candidate_id,
                 action="engagement_added", actor_id=current["id"], payload=payload)
    log_activity(db, entity_type="company", entity_id=e.company_id,
                 action="engagement_added", actor_id=current["id"],
                 payload={**payload, "candidate_id": candidate_id})
    return _to_out(e)


@router.patch("/{engagement_id}", response_model=EngagementOut)
def update(
    candidate_id: str,
    engagement_id: str,
    data: EngagementUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("candidates", "edit")),
):
    _assert_candidate_visible(db, current["id"], candidate_id, "edit")
    e = (
        db.query(CandidateEngagement)
        .filter(CandidateEngagement.id == engagement_id, CandidateEngagement.candidate_id == candidate_id)
        .first()
    )
    if not e:
        raise HTTPException(status_code=404, detail="Engagement not found")
    before_status = e.status
    for k, v in data.model_dump(exclude_unset=True).items():
        setattr(e, k, v)
    db.commit()
    db.refresh(e)
    if before_status != e.status:
        payload = {"engagement_id": e.id, "before": before_status, "after": e.status}
        log_activity(db, entity_type="candidate", entity_id=candidate_id,
                     action="engagement_status_changed", actor_id=current["id"], payload=payload)
        log_activity(db, entity_type="company", entity_id=e.company_id,
                     action="engagement_status_changed", actor_id=current["id"],
                     payload={**payload, "candidate_id": candidate_id})
    return _to_out(e)


@router.delete("/{engagement_id}")
def delete(
    candidate_id: str,
    engagement_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("candidates", "edit")),
):
    _assert_candidate_visible(db, current["id"], candidate_id, "edit")
    e = (
        db.query(CandidateEngagement)
        .filter(CandidateEngagement.id == engagement_id, CandidateEngagement.candidate_id == candidate_id)
        .first()
    )
    if not e:
        raise HTTPException(status_code=404, detail="Engagement not found")
    payload = {"engagement_id": e.id, "company_id": e.company_id, "engagement_type": e.engagement_type}
    company_id = e.company_id
    db.delete(e)
    db.commit()
    log_activity(db, entity_type="candidate", entity_id=candidate_id,
                 action="engagement_removed", actor_id=current["id"], payload=payload)
    log_activity(db, entity_type="company", entity_id=company_id,
                 action="engagement_removed", actor_id=current["id"],
                 payload={**payload, "candidate_id": candidate_id})
    return {"ok": True}
