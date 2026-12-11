"""Performance reviews (Ops > Performance).

Weekly *pulse* and monthly *formal* reviews per consultant, with KRA progress,
score, goals, strengths and focus areas. One review per (user, cycle, period);
POST upserts. Scope: admins see everyone; managers see their direct + secondary
reports plus themselves.
"""
from datetime import datetime
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.database import get_db
from app.auth.jwt import get_current_user
from app.models.performance import PerfReview
from app.models.user import User

router = APIRouter(prefix="/performance", tags=["Performance"])


class PerfReviewOut(BaseModel):
    id: str
    user_id: str
    user_name: Optional[str] = None
    cycle: str
    period: str
    score: float
    goals_met: int
    goals_total: int
    note: Optional[str] = None
    kras: Optional[list] = None
    strengths: Optional[list] = None
    focus_areas: Optional[list] = None
    reviewer_id: Optional[str] = None
    reviewer_name: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class PerfReviewUpsert(BaseModel):
    user_id: str
    cycle: str
    period: str = "monthly"
    score: float = Field(ge=0, le=5)
    goals_met: int = 0
    goals_total: int = 0
    note: Optional[str] = None
    kras: Optional[list] = None
    strengths: Optional[list] = None
    focus_areas: Optional[list] = None


def _report_ids(db: Session, uid: str) -> set[str]:
    rows = db.query(User.id).filter(or_(User.manager_id == uid, User.secondary_manager_id == uid)).all()
    return {r[0] for r in rows}


def _out(r: PerfReview, names: dict[str, str]) -> PerfReviewOut:
    return PerfReviewOut(
        id=r.id, user_id=r.user_id, user_name=names.get(r.user_id),
        cycle=r.cycle, period=r.period, score=r.score,
        goals_met=r.goals_met, goals_total=r.goals_total, note=r.note,
        kras=r.kras, strengths=r.strengths, focus_areas=r.focus_areas,
        reviewer_id=r.reviewer_id, reviewer_name=names.get(r.reviewer_id) if r.reviewer_id else None,
        created_at=r.created_at, updated_at=r.updated_at,
    )


@router.get("", response_model=List[PerfReviewOut])
def list_reviews(
    period: Optional[str] = Query(None, description="weekly | monthly"),
    user_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    me = current["id"]
    is_admin = bool(current.get("is_admin"))
    q = db.query(PerfReview)
    if period:
        q = q.filter(PerfReview.period == period)
    if user_id:
        if not is_admin and user_id != me and user_id not in _report_ids(db, me):
            raise HTTPException(status_code=403, detail="Not allowed to view this user's reviews")
        q = q.filter(PerfReview.user_id == user_id)
    elif not is_admin:
        q = q.filter(PerfReview.user_id.in_(_report_ids(db, me) | {me}))
    rows = q.order_by(PerfReview.created_at.asc()).all()
    ids = {r.user_id for r in rows} | {r.reviewer_id for r in rows if r.reviewer_id}
    names = {u.id: u.name for u in db.query(User).filter(User.id.in_(ids)).all()} if ids else {}
    return [_out(r, names) for r in rows]


@router.post("", response_model=PerfReviewOut)
def upsert_review(data: PerfReviewUpsert, db: Session = Depends(get_db), current: dict = Depends(get_current_user)):
    me = current["id"]
    is_admin = bool(current.get("is_admin"))
    if not is_admin and data.user_id != me and data.user_id not in _report_ids(db, me):
        raise HTTPException(status_code=403, detail="Not allowed to review this user")
    r = (
        db.query(PerfReview)
        .filter(PerfReview.user_id == data.user_id, PerfReview.cycle == data.cycle, PerfReview.period == data.period)
        .first()
    )
    if r:
        for f in ("score", "goals_met", "goals_total", "note", "kras", "strengths", "focus_areas"):
            setattr(r, f, getattr(data, f))
        r.reviewer_id = me
    else:
        r = PerfReview(**data.model_dump(), reviewer_id=me)
        db.add(r)
    db.commit()
    db.refresh(r)
    names = {}
    for uid in (r.user_id, r.reviewer_id):
        if uid:
            u = db.query(User).filter(User.id == uid).first()
            if u:
                names[uid] = u.name
    return _out(r, names)
