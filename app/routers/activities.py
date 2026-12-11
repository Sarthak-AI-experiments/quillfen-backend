from typing import List
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.auth.jwt import get_current_user, require_non_candidate
from app.models.activity import Activity
from app.schemas.activity import ActivityOut

router = APIRouter(prefix="/activities", tags=["Activities"])


@router.get("", response_model=List[ActivityOut])
def list_(
    entity_type: str = Query(...),
    entity_id: str = Query(...),
    limit: int = Query(50, ge=1, le=500),
    db: Session = Depends(get_db),
    _: dict = Depends(require_non_candidate),
):
    rows = (
        db.query(Activity)
        .filter(Activity.entity_type == entity_type, Activity.entity_id == entity_id)
        .order_by(Activity.created_at.desc())
        .limit(limit)
        .all()
    )
    return [
        ActivityOut(
            id=r.id, entity_type=r.entity_type, entity_id=r.entity_id,
            action=r.action, actor_id=r.actor_id, payload=r.payload,
            created_at=r.created_at,
        )
        for r in rows
    ]
