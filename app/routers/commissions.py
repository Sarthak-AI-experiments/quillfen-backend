"""Commissions owed to recruitment vendors.

A row appears the moment a recruitment vendor's candidate is selected — that is
when the money becomes owed. Everything after is bookkeeping: agree the amount,
record the invoice, mark it paid.

The amount is often not knowable at selection. A percentage commission needs
the annual CTC, which the app does not hold, so `amount` stays null until
someone supplies the salary or types the figure. That gap is deliberately
visible rather than guessed at.
"""
import logging
from datetime import date, timedelta
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.auth.permissions import require
from app.database import get_db
from app.models.candidate import Candidate
from app.models.company import Company
from app.models.jd import JobDescription
from app.models.placement_commission import PlacementCommission, COMMISSION_STATUSES
from app.schemas.vendor_share import CommissionOut, CommissionUpdate
from app.services.activity import log as log_activity

router = APIRouter(prefix="/commissions", tags=["Commissions"])
log = logging.getLogger(__name__)


def _out(db: Session, c: PlacementCommission) -> CommissionOut:
    vendor = db.query(Company.name).filter(Company.id == c.vendor_company_id).scalar()
    cand = db.query(Candidate.full_name).filter(Candidate.id == c.candidate_id).scalar()
    jd_code = (
        db.query(JobDescription.code).filter(JobDescription.id == c.jd_id).scalar()
        if c.jd_id else None
    )
    # Only meaningful while it is still owed — a paid commission has no
    # countdown.
    days = (
        (c.due_on - date.today()).days
        if c.due_on and c.status in ("due", "invoiced") else None
    )
    return CommissionOut(
        id=c.id, vendor_company_id=c.vendor_company_id, vendor_name=vendor,
        candidate_id=c.candidate_id, contractor_name=cand,
        jd_id=c.jd_id, jd_code=jd_code,
        status=c.status, rate_value=c.rate_value, rate_unit=c.rate_unit,
        annual_ctc=c.annual_ctc, amount=c.amount, currency=c.currency,
        invoice_ref=c.invoice_ref, invoiced_on=c.invoiced_on,
        paid_on=c.paid_on, due_on=c.due_on, notes=c.notes,
        days_to_due=days, created_at=c.created_at,
    )


@router.get("", response_model=List[CommissionOut])
def list_commissions(
    vendor_id: Optional[str] = None,
    status: Optional[str] = None,
    outstanding: bool = False,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "view")),
):
    """Commissions, filterable by vendor or status.

    `outstanding` is the useful default view: everything not yet settled.
    """
    q = db.query(PlacementCommission).filter(PlacementCommission.deleted_at.is_(None))
    if vendor_id:
        q = q.filter(PlacementCommission.vendor_company_id == vendor_id)
    if status:
        q = q.filter(PlacementCommission.status == status)
    if outstanding:
        q = q.filter(PlacementCommission.status.in_(("due", "invoiced")))
    rows = q.order_by(PlacementCommission.created_at.desc()).limit(500).all()
    return [_out(db, r) for r in rows]


@router.patch("/{commission_id}", response_model=CommissionOut)
def update_commission(
    commission_id: str,
    body: CommissionUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "edit")),
):
    """Agree the amount, record an invoice, or mark it paid."""
    c = (
        db.query(PlacementCommission)
        .filter(
            PlacementCommission.id == commission_id,
            PlacementCommission.deleted_at.is_(None),
        )
        .first()
    )
    if not c:
        raise HTTPException(status_code=404, detail="Commission not found")

    fields = body.model_dump(exclude_unset=True)
    if "status" in fields and fields["status"] not in COMMISSION_STATUSES:
        raise HTTPException(status_code=400, detail=f"Unknown status: {fields['status']}")

    old_status = c.status
    for k, v in fields.items():
        setattr(c, k, v)

    # A percentage of a known CTC is arithmetic — do it rather than making
    # someone reach for a calculator. An explicitly-set amount always wins.
    if (
        "amount" not in fields
        and c.rate_unit == "percent"
        and c.rate_value is not None
        and c.annual_ctc
    ):
        c.amount = round(c.annual_ctc * c.rate_value / 100, 2)

    # Payment is expected invoice date + the vendor's terms. Derived rather
    # than typed, because the terms are already on the vendor record.
    if c.invoiced_on:
        vendor = db.query(Company).filter(Company.id == c.vendor_company_id).first()
        c.due_on = c.invoiced_on + timedelta(days=(vendor.payment_terms_days if vendor else 45) or 45)

    # Marking it paid without a date is the common shorthand for "paid today".
    if c.status == "paid" and not c.paid_on:
        c.paid_on = date.today()

    if c.status != old_status:
        log_activity(
            db, entity_type="company", entity_id=c.vendor_company_id,
            action=f"commission_{c.status}", actor_id=current["id"],
            payload={"commission_id": c.id, "amount": c.amount},
        )
    db.commit()
    db.refresh(c)
    return _out(db, c)
