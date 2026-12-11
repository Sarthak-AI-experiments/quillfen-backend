"""Sales contact endpoints (M2).

Sales contacts are rows in `company_contacts` with level=NULL (the L1/L2/L3
escalation matrix keeps level set and is managed via the companies router).
Each contact belongs to an account (company). Email is unique per company
(enforced by a partial unique index). Visibility piggybacks on the caller's
`companies` scope.
"""
from datetime import datetime, timezone
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database import get_db
from app.auth.permissions import require, filter_by_scope
from app.models.company import Company, CompanyContact
from app.services.activity import log as log_activity
from app.schemas.company import (
    SalesContactCreate, SalesContactUpdate, SalesContactOut,
)

router = APIRouter(prefix="/contacts", tags=["Contacts"])


def _to_out(c: CompanyContact) -> SalesContactOut:
    return SalesContactOut(
        id=c.id,
        company_id=c.company_id,
        full_name=c.full_name or c.name,
        designation=c.designation or c.title,
        email=c.email,
        phone=c.phone,
        linkedin_url=c.linkedin_url,
        timezone=c.timezone,
        role_in_deal=c.role_in_deal,
        created_at=c.created_at,
        updated_at=c.updated_at,
    )


def _assert_account_visible(db: Session, current: dict, company_id: str, action: str) -> Company:
    q = db.query(Company).filter(Company.id == company_id, Company.deleted_at.is_(None))
    q = filter_by_scope(
        q, db=db, user_id=current["id"],
        module="companies", action=action, owner_column=Company.owner_id,
    )
    company = q.first()
    if not company:
        raise HTTPException(status_code=404, detail="Account not found")
    return company


@router.get("", response_model=List[SalesContactOut])
def list_contacts(
    company_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current: dict = Depends(require("contacts", "view")),
):
    q = db.query(CompanyContact).filter(CompanyContact.level.is_(None))
    if company_id:
        _assert_account_visible(db, current, company_id, "view")
        q = q.filter(CompanyContact.company_id == company_id)
    else:
        # Restrict to accounts the caller can see.
        acc_q = db.query(Company.id).filter(Company.deleted_at.is_(None))
        acc_q = filter_by_scope(
            acc_q, db=db, user_id=current["id"],
            module="companies", action="view", owner_column=Company.owner_id,
        )
        visible = [r[0] for r in acc_q.all()]
        if not visible:
            return []
        q = q.filter(CompanyContact.company_id.in_(visible))
    rows = q.order_by(CompanyContact.created_at.desc()).limit(1000).all()
    return [_to_out(r) for r in rows]


@router.post("", response_model=SalesContactOut)
def create_contact(
    data: SalesContactCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("contacts", "create")),
):
    _assert_account_visible(db, current, data.company_id, "edit")

    # Email unique per account (case-insensitive) — pre-check for a clean 409.
    if data.email:
        exists = (
            db.query(CompanyContact.id)
            .filter(
                CompanyContact.company_id == data.company_id,
                func.lower(CompanyContact.email) == data.email.lower(),
            )
            .first()
        )
        if exists:
            raise HTTPException(
                status_code=409,
                detail="A contact with this email already exists for this account.",
            )

    c = CompanyContact(
        company_id=data.company_id,
        level=None,
        full_name=data.full_name,
        name=data.full_name,  # keep legacy `name` in sync for shared views
        designation=data.designation,
        title=data.designation,
        email=data.email,
        phone=data.phone,
        linkedin_url=data.linkedin_url,
        timezone=data.timezone,
        role_in_deal=data.role_in_deal,
    )
    db.add(c)
    db.commit()
    db.refresh(c)
    log_activity(db, entity_type="company", entity_id=data.company_id,
                 action="contact_added", actor_id=current["id"],
                 payload={"contact_id": c.id, "full_name": c.full_name})
    return _to_out(c)


@router.patch("/{contact_id}", response_model=SalesContactOut)
def update_contact(
    contact_id: str,
    data: SalesContactUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("contacts", "edit")),
):
    c = db.query(CompanyContact).filter(
        CompanyContact.id == contact_id, CompanyContact.level.is_(None)
    ).first()
    if not c:
        raise HTTPException(status_code=404, detail="Contact not found")
    _assert_account_visible(db, current, c.company_id, "edit")

    fields = data.model_dump(exclude_unset=True)
    if "email" in fields and fields["email"]:
        clash = (
            db.query(CompanyContact.id)
            .filter(
                CompanyContact.company_id == c.company_id,
                func.lower(CompanyContact.email) == fields["email"].lower(),
                CompanyContact.id != c.id,
            )
            .first()
        )
        if clash:
            raise HTTPException(
                status_code=409,
                detail="A contact with this email already exists for this account.",
            )
    for k, v in fields.items():
        setattr(c, k, v)
    # Keep legacy mirror columns in sync.
    if "full_name" in fields:
        c.name = c.full_name
    if "designation" in fields:
        c.title = c.designation
    db.commit()
    db.refresh(c)
    return _to_out(c)


@router.delete("/{contact_id}")
def delete_contact(
    contact_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("contacts", "delete", min_scope="team")),
):
    c = db.query(CompanyContact).filter(
        CompanyContact.id == contact_id, CompanyContact.level.is_(None)
    ).first()
    if not c:
        raise HTTPException(status_code=404, detail="Contact not found")
    _assert_account_visible(db, current, c.company_id, "edit")
    db.delete(c)  # hard delete: company_contacts has no soft-delete column
    db.commit()
    return {"ok": True}
