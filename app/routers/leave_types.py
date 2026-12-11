from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from typing import List

from app.database import get_db
from app.auth.jwt import get_current_user, require_admin
from app.auth.permissions import require
from app.models.leave import LeaveType
from app.schemas.leave import LeaveTypeCreate, LeaveTypeUpdate, LeaveTypeOut


router = APIRouter(prefix="/leave-types", tags=["Leave Types"])


def _to_out(t: LeaveType) -> LeaveTypeOut:
    return LeaveTypeOut(
        id=t.id, code=t.code, name=t.name, color=t.color, paid=t.paid, kind=t.kind,
        default_annual_quota=t.default_annual_quota, accrual=t.accrual,
        carry_forward_cap=t.carry_forward_cap, encashable=t.encashable,
        allow_half_day=t.allow_half_day, allow_negative=t.allow_negative,
        requires_attachment_after_days=t.requires_attachment_after_days,
        min_days=t.min_days, max_days=t.max_days, notice_days=t.notice_days,
        gender_restriction=t.gender_restriction, profile_restriction=t.profile_restriction,
        active=t.active, created_at=t.created_at, updated_at=t.updated_at,
    )


@router.get("", response_model=List[LeaveTypeOut])
def list_types(
    include_inactive: bool = False,
    db: Session = Depends(get_db),
    _: dict = Depends(get_current_user),
):
    q = db.query(LeaveType).filter(LeaveType.deleted_at.is_(None))
    if not include_inactive:
        q = q.filter(LeaveType.active == True)  # noqa: E712
    return [_to_out(t) for t in q.order_by(LeaveType.name).all()]


@router.post("", response_model=LeaveTypeOut)
def create_type(data: LeaveTypeCreate, db: Session = Depends(get_db), _: dict = Depends(require("settings", "edit"))):
    if db.query(LeaveType).filter(LeaveType.code == data.code, LeaveType.deleted_at.is_(None)).first():
        raise HTTPException(status_code=400, detail=f"Leave type with code '{data.code}' already exists")
    t = LeaveType(**data.model_dump())
    db.add(t)
    db.commit()
    db.refresh(t)
    return _to_out(t)


@router.patch("/{type_id}", response_model=LeaveTypeOut)
def update_type(type_id: str, data: LeaveTypeUpdate, db: Session = Depends(get_db), _: dict = Depends(require("settings", "edit"))):
    t = db.query(LeaveType).filter(LeaveType.id == type_id, LeaveType.deleted_at.is_(None)).first()
    if not t:
        raise HTTPException(status_code=404, detail="Leave type not found")
    for k, v in data.model_dump(exclude_unset=True).items():
        setattr(t, k, v)
    db.commit()
    db.refresh(t)
    return _to_out(t)


@router.delete("/{type_id}")
def delete_type(type_id: str, db: Session = Depends(get_db), _: dict = Depends(require("settings", "edit"))):
    t = db.query(LeaveType).filter(LeaveType.id == type_id, LeaveType.deleted_at.is_(None)).first()
    if not t:
        raise HTTPException(status_code=404, detail="Leave type not found")
    t.deleted_at = datetime.now(timezone.utc)
    t.active = False
    db.commit()
    return {"ok": True}
