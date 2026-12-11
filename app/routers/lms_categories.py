"""LMS categories — hierarchical, unbounded depth via parent_id self-FK."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from typing import List

from app.database import get_db
from app.auth.jwt import get_current_user, require_admin
from app.auth.permissions import require
from app.models.lms import LmsCategory
from app.schemas.lms import CategoryCreate, CategoryUpdate, CategoryOut


router = APIRouter(prefix="/lms/categories", tags=["LMS Categories"])


def _to_out(c: LmsCategory) -> CategoryOut:
    return CategoryOut(
        id=c.id, name=c.name, slug=c.slug, parent_id=c.parent_id,
        description=c.description, icon=c.icon, color=c.color,
        order=c.order, active=c.active, created_at=c.created_at, updated_at=c.updated_at,
    )


@router.get("", response_model=List[CategoryOut])
def list_categories(
    include_inactive: bool = False,
    db: Session = Depends(get_db),
    _: dict = Depends(get_current_user),
):
    q = db.query(LmsCategory)
    if not include_inactive:
        q = q.filter(LmsCategory.active == True)  # noqa: E712
    return [_to_out(c) for c in q.order_by(LmsCategory.order, LmsCategory.name).all()]


@router.post("", response_model=CategoryOut)
def create_category(data: CategoryCreate, db: Session = Depends(get_db), _: dict = Depends(require("settings", "edit"))):
    if db.query(LmsCategory).filter(LmsCategory.slug == data.slug).first():
        raise HTTPException(status_code=400, detail=f"Slug '{data.slug}' already exists")
    if data.parent_id:
        parent = db.query(LmsCategory).filter(LmsCategory.id == data.parent_id).first()
        if not parent:
            raise HTTPException(status_code=400, detail="parent_id not found")
    c = LmsCategory(**data.model_dump())
    db.add(c)
    db.commit()
    db.refresh(c)
    return _to_out(c)


@router.patch("/{category_id}", response_model=CategoryOut)
def update_category(category_id: str, data: CategoryUpdate, db: Session = Depends(get_db), _: dict = Depends(require("settings", "edit"))):
    c = db.query(LmsCategory).filter(LmsCategory.id == category_id).first()
    if not c:
        raise HTTPException(status_code=404, detail="Category not found")
    if data.parent_id is not None:
        if data.parent_id == category_id:
            raise HTTPException(status_code=400, detail="Cannot parent a category to itself")
        # Walk the chain to detect cycles.
        seen = {category_id}
        cur = data.parent_id
        while cur:
            if cur in seen:
                raise HTTPException(status_code=400, detail="Parent assignment would create a cycle")
            seen.add(cur)
            row = db.query(LmsCategory).filter(LmsCategory.id == cur).first()
            cur = row.parent_id if row else None
    for k, v in data.model_dump(exclude_unset=True).items():
        setattr(c, k, v)
    db.commit()
    db.refresh(c)
    return _to_out(c)


@router.delete("/{category_id}")
def delete_category(category_id: str, db: Session = Depends(get_db), _: dict = Depends(require("settings", "edit"))):
    c = db.query(LmsCategory).filter(LmsCategory.id == category_id).first()
    if not c:
        raise HTTPException(status_code=404, detail="Category not found")
    c.active = False
    db.commit()
    return {"ok": True}
