"""My Day queue endpoint (M5)."""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database import get_db
from app.auth.jwt import get_current_user
from app.services.my_day import my_day as build_my_day

router = APIRouter(prefix="/my-day", tags=["My Day"])


@router.get("")
def get_my_day(
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    """The caller's queue: overdue -> today -> upcoming -> unscheduled, plus
    new assignments (created in the last 24h)."""
    return build_my_day(db, user_id=current["id"])
