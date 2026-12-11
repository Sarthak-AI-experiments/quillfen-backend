from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.database import get_db
from app.auth.jwt import get_current_user, require_admin, require_non_candidate
from app.models.saved_view import SavedView
from app.schemas.saved_view import SavedViewCreate, SavedViewUpdate, SavedViewOut

router = APIRouter(prefix="/saved-views", tags=["Saved Views"])


def _to_out(v: SavedView) -> SavedViewOut:
    return SavedViewOut(
        id=v.id,
        user_id=v.user_id,
        entity_type=v.entity_type,
        name=v.name,
        config=v.config or {},
        is_default=v.is_default,
        is_shared=v.is_shared,
        created_at=v.created_at,
        updated_at=v.updated_at,
    )


@router.get("", response_model=List[SavedViewOut])
def list_views(
    entity_type: str = Query(...),
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    rows = (
        db.query(SavedView)
        .filter(SavedView.entity_type == entity_type)
        .filter(or_(SavedView.user_id == current["id"], SavedView.is_shared == True))  # noqa: E712
        .order_by(SavedView.is_default.desc(), SavedView.name.asc())
        .all()
    )
    return [_to_out(r) for r in rows]


@router.post("", response_model=SavedViewOut)
def create_view(
    data: SavedViewCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    if data.is_shared and current["profile_name"] not in ("Administrator", "Manager"):
        raise HTTPException(status_code=403, detail="Only admin/manager can share views")
    if data.is_default:
        # Clear other defaults for this user+entity
        db.query(SavedView).filter(
            SavedView.user_id == current["id"],
            SavedView.entity_type == data.entity_type,
            SavedView.is_default == True,  # noqa: E712
        ).update({"is_default": False})
    v = SavedView(
        user_id=current["id"],
        entity_type=data.entity_type,
        name=data.name,
        config=data.config,
        is_default=data.is_default,
        is_shared=data.is_shared,
    )
    db.add(v)
    db.commit()
    db.refresh(v)
    return _to_out(v)


@router.patch("/{view_id}", response_model=SavedViewOut)
def update_view(
    view_id: str,
    data: SavedViewUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    v = db.query(SavedView).filter(SavedView.id == view_id).first()
    if not v:
        raise HTTPException(status_code=404, detail="View not found")
    if v.user_id != current["id"] and not current["is_admin"]:
        raise HTTPException(status_code=403, detail="Cannot modify another user's view")

    if data.name is not None:
        v.name = data.name
    if data.config is not None:
        v.config = data.config
    if data.is_shared is not None:
        if data.is_shared and current["profile_name"] not in ("Administrator", "Manager"):
            raise HTTPException(status_code=403, detail="Only admin/manager can share views")
        v.is_shared = data.is_shared
    if data.is_default is not None:
        if data.is_default:
            db.query(SavedView).filter(
                SavedView.user_id == v.user_id,
                SavedView.entity_type == v.entity_type,
                SavedView.is_default == True,  # noqa: E712
                SavedView.id != v.id,
            ).update({"is_default": False})
        v.is_default = data.is_default

    db.commit()
    db.refresh(v)
    return _to_out(v)


@router.delete("/{view_id}")
def delete_view(
    view_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    v = db.query(SavedView).filter(SavedView.id == view_id).first()
    if not v:
        raise HTTPException(status_code=404, detail="View not found")
    if v.user_id != current["id"] and not current["is_admin"]:
        raise HTTPException(status_code=403, detail="Cannot delete another user's view")
    db.delete(v)
    db.commit()
    return {"ok": True}
