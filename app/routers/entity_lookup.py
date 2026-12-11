"""Resolve (entity_type, entity_id) pairs to display names. Used by the frontend
to show linked-entity labels on tasks (and to flag deleted/stale links).
"""
from typing import Dict, List
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.auth.jwt import get_current_user, require_non_candidate
from app.models.lead import Lead
from app.models.company import Company
from app.models.candidate import Candidate

router = APIRouter(prefix="/entity-lookup", tags=["Entity Lookup"])


class LookupItem(BaseModel):
    entity_type: str
    entity_id: str


class LookupRequest(BaseModel):
    items: List[LookupItem]


class LookupHit(BaseModel):
    entity_type: str
    entity_id: str
    name: str
    deleted: bool


@router.post("", response_model=List[LookupHit])
def lookup(
    body: LookupRequest,
    db: Session = Depends(get_db),
    _: dict = Depends(require_non_candidate),
):
    by_type: Dict[str, List[str]] = {}
    for it in body.items:
        by_type.setdefault(it.entity_type, []).append(it.entity_id)

    name_by_id: Dict[tuple, tuple[str, bool]] = {}

    if "lead" in by_type:
        for r in db.query(Lead.id, Lead.full_name, Lead.deleted_at).filter(Lead.id.in_(by_type["lead"])).all():
            name_by_id[("lead", r[0])] = (r[1], r[2] is not None)
    if "company" in by_type:
        for r in db.query(Company.id, Company.name, Company.deleted_at).filter(Company.id.in_(by_type["company"])).all():
            name_by_id[("company", r[0])] = (r[1], r[2] is not None)
    if "candidate" in by_type:
        for r in db.query(Candidate.id, Candidate.full_name, Candidate.deleted_at).filter(Candidate.id.in_(by_type["candidate"])).all():
            name_by_id[("candidate", r[0])] = (r[1], r[2] is not None)

    out: List[LookupHit] = []
    for it in body.items:
        hit = name_by_id.get((it.entity_type, it.entity_id))
        if hit is None:
            out.append(LookupHit(entity_type=it.entity_type, entity_id=it.entity_id,
                                 name="(deleted)", deleted=True))
        else:
            name, deleted = hit
            out.append(LookupHit(entity_type=it.entity_type, entity_id=it.entity_id,
                                 name=name, deleted=deleted))
    return out
