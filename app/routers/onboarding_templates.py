"""Admin: doc-template CRUD + seed-defaults endpoint + HR letter render."""
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from typing import Any, Dict, List

from app.database import get_db
from app.auth.jwt import get_current_user, require_admin
from app.auth.permissions import require
from app.models.onboarding import OnboardingDocTemplate
from app.schemas.onboarding import DocTemplateCreate, DocTemplateUpdate, DocTemplateOut
from app.services.onboarding_seed import seed_default_templates
from app.services.letter_render import render_letter_pdf


router = APIRouter(prefix="/onboarding/templates", tags=["Onboarding Templates"])


class RenderLetterRequest(BaseModel):
    """Body for /onboarding/templates/{id}/render. `overrides` carries letter-
    specific fields HR enters at generation time (date_of_exit, designation
    if not on profile, etc.). Keys match the template's `merge_vars`."""
    user_id: str = Field(..., description="Target user the letter is being generated for")
    overrides: Dict[str, Any] = Field(default_factory=dict)


def _to_out(t: OnboardingDocTemplate) -> DocTemplateOut:
    # Use model_validate so new template columns (inapp_signable, signing_template_s3_key,
    # any future additions) flow through without a manual constructor update.
    return DocTemplateOut.model_validate(t, from_attributes=True)


@router.get("", response_model=List[DocTemplateOut])
def list_templates(
    include_inactive: bool = False,
    kind: str | None = None,
    db: Session = Depends(get_db),
    _: dict = Depends(get_current_user),
):
    q = db.query(OnboardingDocTemplate)
    if not include_inactive:
        q = q.filter(OnboardingDocTemplate.active == True)  # noqa: E712
    if kind:
        q = q.filter(OnboardingDocTemplate.kind == kind)
    return [_to_out(t) for t in q.order_by(OnboardingDocTemplate.order, OnboardingDocTemplate.name).all()]


@router.post("", response_model=DocTemplateOut)
def create_template(data: DocTemplateCreate, db: Session = Depends(get_db), _: dict = Depends(require("settings", "edit"))):
    if db.query(OnboardingDocTemplate).filter(OnboardingDocTemplate.code == data.code).first():
        raise HTTPException(status_code=400, detail=f"Template code '{data.code}' already exists")
    t = OnboardingDocTemplate(**data.model_dump())
    db.add(t)
    db.commit()
    db.refresh(t)
    return _to_out(t)


@router.patch("/{template_id}", response_model=DocTemplateOut)
def update_template(template_id: str, data: DocTemplateUpdate, db: Session = Depends(get_db), _: dict = Depends(require("settings", "edit"))):
    t = db.query(OnboardingDocTemplate).filter(OnboardingDocTemplate.id == template_id).first()
    if not t:
        raise HTTPException(status_code=404, detail="Template not found")
    for k, v in data.model_dump(exclude_unset=True).items():
        setattr(t, k, v)
    db.commit()
    db.refresh(t)
    return _to_out(t)


@router.delete("/{template_id}")
def delete_template(template_id: str, db: Session = Depends(get_db), _: dict = Depends(require("settings", "edit"))):
    t = db.query(OnboardingDocTemplate).filter(OnboardingDocTemplate.id == template_id).first()
    if not t:
        raise HTTPException(status_code=404, detail="Template not found")
    t.active = False
    db.commit()
    return {"ok": True}


@router.post("/seed-defaults")
def seed_defaults(db: Session = Depends(get_db), _: dict = Depends(require("settings", "edit"))):
    inserted = seed_default_templates(db)
    return {"inserted": inserted}


@router.post("/{template_id}/render")
def render_template_pdf(
    template_id: str,
    data: RenderLetterRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("onboarding", "edit", min_scope="team")),
):
    """Render the template's HTML body as a PDF for the given user. Returns
    `application/pdf` directly so the FE can `<a download>` or open in a new
    tab. Restricted to onboarding-edit (HR/admin) since these are formal HR
    letters."""
    try:
        pdf, filename = render_letter_pdf(
            db,
            template_id=template_id,
            target_user_id=data.user_id,
            overrides=data.overrides,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )
