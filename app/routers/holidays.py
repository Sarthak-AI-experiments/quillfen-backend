from datetime import date
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from typing import List, Optional

from app.database import get_db
from app.auth.jwt import get_current_user, require_admin, require_non_candidate
from app.auth.permissions import require
from app.models.leave import Holiday
from app.schemas.leave import HolidayCreate, HolidayUpdate, HolidayOut


router = APIRouter(prefix="/holidays", tags=["Holidays"])


def _to_out(h: Holiday) -> HolidayOut:
    return HolidayOut(id=h.id, name=h.name, date=h.date, optional=h.optional, location=h.location, created_at=h.created_at)


@router.get("", response_model=List[HolidayOut])
def list_holidays(
    year: Optional[int] = None,
    db: Session = Depends(get_db),
    _: dict = Depends(require("leaves", "view")),
):
    q = db.query(Holiday)
    if year:
        q = q.filter(Holiday.date >= date(year, 1, 1), Holiday.date <= date(year, 12, 31))
    return [_to_out(h) for h in q.order_by(Holiday.date).all()]


@router.post("", response_model=HolidayOut)
def create_holiday(data: HolidayCreate, db: Session = Depends(get_db), _: dict = Depends(require("settings", "edit"))):
    h = Holiday(**data.model_dump())
    db.add(h)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=400,
            detail=f"A holiday already exists on {data.date.isoformat()}{' for ' + data.location if data.location else ''}.",
        )
    db.refresh(h)
    return _to_out(h)


@router.patch("/{holiday_id}", response_model=HolidayOut)
def update_holiday(holiday_id: str, data: HolidayUpdate, db: Session = Depends(get_db), _: dict = Depends(require("settings", "edit"))):
    h = db.query(Holiday).filter(Holiday.id == holiday_id).first()
    if not h:
        raise HTTPException(status_code=404, detail="Holiday not found")
    for k, v in data.model_dump(exclude_unset=True).items():
        setattr(h, k, v)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=400, detail="Another holiday already occupies that date+location.")
    db.refresh(h)
    return _to_out(h)


@router.delete("/{holiday_id}")
def delete_holiday(holiday_id: str, db: Session = Depends(get_db), _: dict = Depends(require("settings", "edit"))):
    h = db.query(Holiday).filter(Holiday.id == holiday_id).first()
    if not h:
        raise HTTPException(status_code=404, detail="Holiday not found")
    db.delete(h)
    db.commit()
    return {"ok": True}
