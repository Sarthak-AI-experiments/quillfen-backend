"""Admin: manage resume templates (jinja2 docx)."""
from datetime import datetime, timezone
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.auth.jwt import get_current_user, require_admin, require_non_candidate
from app.auth.permissions import require
from app.models.resume import ResumeTemplate
from app.schemas.resume import ResumeTemplateCreate, ResumeTemplateUpdate, ResumeTemplateOut


router = APIRouter(prefix="/resume-templates", tags=["Resume Templates"])


def _to_out(t: ResumeTemplate) -> ResumeTemplateOut:
    return ResumeTemplateOut(
        id=t.id, code=t.code, name=t.name, description=t.description, category=t.category,
        s3_key=t.s3_key, filename=t.filename, uploaded_by_id=t.uploaded_by_id,
        active=t.active, created_at=t.created_at, updated_at=t.updated_at,
    )


@router.get("", response_model=List[ResumeTemplateOut])
def list_templates(
    include_inactive: bool = False,
    db: Session = Depends(get_db),
    _: dict = Depends(require("resume_analyzer", "view")),
):
    q = db.query(ResumeTemplate).filter(ResumeTemplate.deleted_at.is_(None))
    if not include_inactive:
        q = q.filter(ResumeTemplate.active == True)  # noqa: E712
    return [_to_out(t) for t in q.order_by(ResumeTemplate.name).all()]


@router.post("", response_model=ResumeTemplateOut)
def create_template(
    data: ResumeTemplateCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("settings", "edit")),
):
    if db.query(ResumeTemplate).filter(ResumeTemplate.code == data.code, ResumeTemplate.deleted_at.is_(None)).first():
        raise HTTPException(status_code=400, detail=f"Template code '{data.code}' already exists")
    t = ResumeTemplate(**data.model_dump(), uploaded_by_id=current["id"])
    db.add(t)
    db.commit()
    db.refresh(t)
    return _to_out(t)


@router.patch("/{template_id}", response_model=ResumeTemplateOut)
def update_template(
    template_id: str, data: ResumeTemplateUpdate,
    db: Session = Depends(get_db),
    _: dict = Depends(require("settings", "edit")),
):
    t = db.query(ResumeTemplate).filter(ResumeTemplate.id == template_id, ResumeTemplate.deleted_at.is_(None)).first()
    if not t:
        raise HTTPException(status_code=404, detail="Template not found")
    for k, v in data.model_dump(exclude_unset=True).items():
        setattr(t, k, v)
    db.commit()
    db.refresh(t)
    return _to_out(t)


@router.delete("/{template_id}")
def delete_template(template_id: str, db: Session = Depends(get_db), _: dict = Depends(require("settings", "edit"))):
    t = db.query(ResumeTemplate).filter(ResumeTemplate.id == template_id, ResumeTemplate.deleted_at.is_(None)).first()
    if not t:
        raise HTTPException(status_code=404, detail="Template not found")
    t.deleted_at = datetime.now(timezone.utc)
    t.active = False
    db.commit()
    return {"ok": True}
