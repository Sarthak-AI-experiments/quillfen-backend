"""Offers (Phase 1: prepare → preview → generate → download), plus the
configuration behind them: legal entities and Zoho-style salary templates.

Three routers, one file:
  /legal-entities        list · get · patch                 (settings, all-scope)
  /salary/components     list · create · patch              (settings, all-scope)
  /salary/templates      list · create · patch · compute    (settings, all-scope)
  /offers                list · create · get · patch · preview.pdf · generate · download · decide · withdraw

Scoping: `offers` module. Any offer creator sees the team's offers (HR is a
small team); `mine` narrows. Financials for the CLIENT (margins) never appear
here — this is the candidate's compensation only.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func as safunc
from sqlalchemy.orm import Session

from app.auth.permissions import require, is_admin_profile
from app.database import get_db
from app.models.candidate import Candidate
from app.models.deployment import Deployment
from app.models.jd import JobDescription
from app.models.offer import LegalEntity, Offer, SalaryComponent, SalaryTemplate, SalaryTemplateComponent
from app.models.letter import Letter
from app.models.user import User
from app.services import s3 as s3svc
from app.services.salary_engine import Row, compute, rows_from_snapshot, rows_from_template, snapshot_rows
from app.services.offer_letter import build_context, render_offer_pdf, bonus_payouts
from app.services.offer_tokens import make_offer_token
from app.services.offer_emails import build_offer_sent_email, build_offer_reminder_email
from app.services.email_outbox import queue_email
from app.services.notifications import notify
from app.config import get_settings
from app.services import approvals

STATUSES = ("draft", "generated", "accepted", "declined", "expired", "withdrawn")
FINAL = ("accepted", "declined", "expired", "withdrawn")

# ── legal entities ──────────────────────────────────────────────────────────
entities_router = APIRouter(prefix="/legal-entities", tags=["Legal entities"])


class EntityPatch(BaseModel):
    legal_name: Optional[str] = None
    short_name: Optional[str] = None
    cin: Optional[str] = None
    pan: Optional[str] = None
    tan: Optional[str] = None
    gstin: Optional[str] = None
    registered_address: Optional[str] = None
    office_label: Optional[str] = None
    office_address: Optional[str] = None
    work_locations: Optional[List[dict]] = None
    city: Optional[str] = None
    state: Optional[str] = None
    brand_color: Optional[str] = None
    signatory_name: Optional[str] = None
    signatory_title: Optional[str] = None
    hr_email: Optional[str] = None
    website: Optional[str] = None
    epf_registered: Optional[bool] = None
    offers_enabled: Optional[bool] = None
    default_probation_months: Optional[int] = Field(None, ge=0, le=24)
    default_notice_probation_days: Optional[int] = Field(None, ge=0, le=365)
    default_notice_days: Optional[int] = Field(None, ge=0, le=365)
    default_validity_days: Optional[int] = Field(None, ge=1, le=90)
    default_clawback_months: Optional[int] = Field(None, ge=0, le=36)
    governing_city: Optional[str] = None
    ref_prefix: Optional[str] = None
    documents_checklist: Optional[List[str]] = None
    active: Optional[bool] = None


def _entity_out(e: LegalEntity) -> dict:
    return {c.name: getattr(e, c.name) for c in LegalEntity.__table__.columns}


@entities_router.get("")
def list_entities(current: dict = Depends(require("offers", "view")), db: Session = Depends(get_db)):
    return [_entity_out(e) for e in db.query(LegalEntity).order_by(LegalEntity.sort, LegalEntity.legal_name).all()]


@entities_router.patch("/{entity_id}")
def patch_entity(entity_id: str, body: EntityPatch,
                 current: dict = Depends(require("settings", "edit", min_scope="all")), db: Session = Depends(get_db)):
    e = db.get(LegalEntity, entity_id)
    if not e:
        raise HTTPException(404, "Entity not found")
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(e, k, v)
    db.commit(); db.refresh(e)
    return _entity_out(e)


# ── salary components + templates ───────────────────────────────────────────
salary_router = APIRouter(prefix="/salary", tags=["Salary templates"])

KINDS = ("earning", "employer_contribution", "deduction", "one_time")
CALCS = ("fixed_annual", "pct_ctc", "pct_basic", "pct_of", "balance", "pf_employer", "pf_employee")


class ComponentIn(BaseModel):
    code: str = Field(min_length=2, max_length=40, pattern=r"^[a-z][a-z0-9_]*$")
    name: str = Field(min_length=1, max_length=120)
    kind: str = "earning"
    calc: str = "fixed_annual"
    value: Optional[float] = None
    ref_code: Optional[str] = None
    part_of_ctc: bool = True
    variable: bool = False
    show_when_zero: bool = False
    description: Optional[str] = None
    default_cadence: Optional[str] = None
    letter_text: Optional[str] = Field(None, max_length=1200)
    sort: int = 0


class ComponentPatch(BaseModel):
    name: Optional[str] = None
    kind: Optional[str] = None
    calc: Optional[str] = None
    value: Optional[float] = None
    ref_code: Optional[str] = None
    part_of_ctc: Optional[bool] = None
    variable: Optional[bool] = None
    show_when_zero: Optional[bool] = None
    description: Optional[str] = None
    default_cadence: Optional[str] = None
    letter_text: Optional[str] = Field(None, max_length=1200)
    sort: Optional[int] = None
    active: Optional[bool] = None


def _comp_out(c: SalaryComponent) -> dict:
    return {k.name: getattr(c, k.name) for k in SalaryComponent.__table__.columns}


def _validate_component(kind: Optional[str], calc: Optional[str], ref_code: Optional[str]):
    if kind and kind not in KINDS:
        raise HTTPException(400, f"kind must be one of {', '.join(KINDS)}")
    if calc and calc not in CALCS:
        raise HTTPException(400, f"calc must be one of {', '.join(CALCS)}")
    if calc == "pct_of" and not ref_code:
        raise HTTPException(400, "pct_of needs ref_code — the component it is a percentage of")


@salary_router.get("/components")
def list_components(include_inactive: bool = False, current: dict = Depends(require("offers", "view")), db: Session = Depends(get_db)):
    q = db.query(SalaryComponent)
    if not include_inactive:
        q = q.filter(SalaryComponent.active.is_(True))
    return [_comp_out(c) for c in q.order_by(SalaryComponent.sort, SalaryComponent.name).all()]


@salary_router.post("/components", status_code=201)
def create_component(body: ComponentIn, current: dict = Depends(require("settings", "edit", min_scope="all")), db: Session = Depends(get_db)):
    _validate_component(body.kind, body.calc, body.ref_code)
    if db.query(SalaryComponent).filter(SalaryComponent.code == body.code).first():
        raise HTTPException(409, "A component with this code already exists")
    c = SalaryComponent(**body.model_dump())
    db.add(c); db.commit(); db.refresh(c)
    return _comp_out(c)


@salary_router.patch("/components/{component_id}")
def patch_component(component_id: str, body: ComponentPatch,
                    current: dict = Depends(require("settings", "edit", min_scope="all")), db: Session = Depends(get_db)):
    c = db.get(SalaryComponent, component_id)
    if not c:
        raise HTTPException(404, "Component not found")
    data = body.model_dump(exclude_unset=True)
    _validate_component(data.get("kind"), data.get("calc"), data.get("ref_code", c.ref_code))
    for k, v in data.items():
        setattr(c, k, v)
    db.commit(); db.refresh(c)
    return _comp_out(c)


class TemplateRowIn(BaseModel):
    component_id: str
    calc_override: Optional[str] = None
    value_override: Optional[float] = None
    sort: int = 0


class TemplateIn(BaseModel):
    entity_id: str
    name: str = Field(min_length=1, max_length=120)
    is_default: bool = False
    notes: Optional[str] = None
    rows: List[TemplateRowIn]


class TemplatePatch(BaseModel):
    name: Optional[str] = None
    is_default: Optional[bool] = None
    notes: Optional[str] = None
    active: Optional[bool] = None
    rows: Optional[List[TemplateRowIn]] = None


def _tpl_out(t: SalaryTemplate) -> dict:
    return {
        "id": t.id, "entity_id": t.entity_id, "name": t.name, "version": t.version, "is_default": t.is_default,
        "active": t.active, "notes": t.notes, "created_at": t.created_at, "updated_at": t.updated_at,
        "rows": [{"id": r.id, "component_id": r.component_id, "code": r.component.code, "name": r.component.name,
                  "kind": r.component.kind, "calc": r.calc_override or r.component.calc,
                  "value": r.value_override if r.value_override is not None else r.component.value,
                  "calc_override": r.calc_override, "value_override": r.value_override,
                  "part_of_ctc": r.component.part_of_ctc, "variable": r.component.variable, "sort": r.sort}
                 for r in sorted(t.rows, key=lambda x: x.sort)],
    }


def _validate_rows(db: Session, rows: List[TemplateRowIn]):
    ids = [r.component_id for r in rows]
    if len(set(ids)) != len(ids):
        raise HTTPException(400, "A component can appear only once in a template")
    comps = {c.id: c for c in db.query(SalaryComponent).filter(SalaryComponent.id.in_(ids)).all()} if ids else {}
    missing = [i for i in ids if i not in comps]
    if missing:
        raise HTTPException(400, "Unknown component in template rows")
    balances = [r for r in rows if (r.calc_override or comps[r.component_id].calc) == "balance"]
    if len(balances) != 1:
        raise HTTPException(400, "A template needs exactly one balance component (usually Special Allowance) so the table sums to the CTC")
    for r in rows:
        if r.calc_override and r.calc_override not in CALCS:
            raise HTTPException(400, f"calc_override must be one of {', '.join(CALCS)}")


@salary_router.get("/templates")
def list_templates(entity_id: Optional[str] = None, include_inactive: bool = False,
                   current: dict = Depends(require("offers", "view")), db: Session = Depends(get_db)):
    q = db.query(SalaryTemplate)
    if entity_id:
        q = q.filter(SalaryTemplate.entity_id == entity_id)
    if not include_inactive:
        q = q.filter(SalaryTemplate.active.is_(True))
    return [_tpl_out(t) for t in q.order_by(SalaryTemplate.entity_id, SalaryTemplate.is_default.desc(), SalaryTemplate.name).all()]


@salary_router.post("/templates", status_code=201)
def create_template(body: TemplateIn, current: dict = Depends(require("settings", "edit", min_scope="all")), db: Session = Depends(get_db)):
    if not db.get(LegalEntity, body.entity_id):
        raise HTTPException(404, "Entity not found")
    _validate_rows(db, body.rows)
    if body.is_default:
        db.query(SalaryTemplate).filter(SalaryTemplate.entity_id == body.entity_id).update({"is_default": False})
    t = SalaryTemplate(entity_id=body.entity_id, name=body.name, is_default=body.is_default, notes=body.notes)
    t.rows = [SalaryTemplateComponent(component_id=r.component_id, calc_override=r.calc_override,
                                      value_override=r.value_override, sort=r.sort or (i + 1) * 10) for i, r in enumerate(body.rows)]
    db.add(t); db.commit(); db.refresh(t)
    return _tpl_out(t)


@salary_router.patch("/templates/{template_id}")
def patch_template(template_id: str, body: TemplatePatch,
                   current: dict = Depends(require("settings", "edit", min_scope="all")), db: Session = Depends(get_db)):
    t = db.get(SalaryTemplate, template_id)
    if not t:
        raise HTTPException(404, "Template not found")
    data = body.model_dump(exclude_unset=True)
    rows = data.pop("rows", None)
    if data.get("is_default"):
        db.query(SalaryTemplate).filter(SalaryTemplate.entity_id == t.entity_id, SalaryTemplate.id != t.id).update({"is_default": False})
    for k, v in data.items():
        setattr(t, k, v)
    if rows is not None:
        parsed = [TemplateRowIn(**r) if isinstance(r, dict) else r for r in rows]
        _validate_rows(db, parsed)
        # Issued offers keep their own snapshot, so editing rows in place is safe.
        t.rows = [SalaryTemplateComponent(component_id=r.component_id, calc_override=r.calc_override,
                                          value_override=r.value_override, sort=r.sort or (i + 1) * 10) for i, r in enumerate(parsed)]
        t.version = (t.version or 1) + 1
    db.commit(); db.refresh(t)
    return _tpl_out(t)


class DraftComputeIn(BaseModel):
    rows: List[TemplateRowIn]
    ctc: int = Field(ge=1)
    epf: bool = True


@salary_router.post("/templates/compute-draft")
def compute_draft(body: DraftComputeIn, current: dict = Depends(require("offers", "view")), db: Session = Depends(get_db)):
    """Annexure for an UNSAVED template — the editor's live sample while rows are being arranged."""
    ids = [r.component_id for r in body.rows]
    comps = {c.id: c for c in db.query(SalaryComponent).filter(SalaryComponent.id.in_(ids)).all()} if ids else {}
    rows: list[Row] = []
    for i, r in enumerate(sorted(body.rows, key=lambda x: x.sort)):
        c = comps.get(r.component_id)
        if not c:
            continue
        rows.append(Row(code=c.code, name=c.name, kind=c.kind, calc=r.calc_override or c.calc,
                        value=r.value_override if r.value_override is not None else c.value,
                        ref_code=c.ref_code, part_of_ctc=c.part_of_ctc, variable=c.variable,
                        show_when_zero=c.show_when_zero, sort=r.sort or (i + 1) * 10))
    return compute(rows, body.ctc, epf=body.epf)


@salary_router.get("/templates/{template_id}/compute")
def compute_template(template_id: str, ctc: int = Query(..., ge=1), epf: bool = True,
                     current: dict = Depends(require("offers", "view")), db: Session = Depends(get_db)):
    """Live annexure for the offer form: the table HR will see, before saving anything."""
    t = db.get(SalaryTemplate, template_id)
    if not t:
        raise HTTPException(404, "Template not found")
    return compute(rows_from_template(t), ctc, epf=epf)


# ── offers ──────────────────────────────────────────────────────────────────
router = APIRouter(prefix="/offers", tags=["Offers"])


class VariableIn(BaseModel):
    code: Optional[str] = None
    name: str
    amount: int = Field(ge=0)
    cadence: Optional[str] = None      # monthly | quarterly | half_yearly | annually | on_completion
    basis: Optional[str] = None
    retention_months: Optional[int] = Field(None, ge=1, le=36)   # retention-type components: 15 | 18


class BonusIn(BaseModel):
    amount: int = Field(ge=0)
    schedule: str = "first_payroll"    # first_payroll | split | on_joining | custom
    installments: Optional[int] = Field(None, ge=1, le=6)
    payouts: Optional[List[dict]] = None
    clawback_months: Optional[int] = Field(None, ge=0, le=36)


class NewCandidateIn(BaseModel):
    """External candidate typed straight into the offer form (same find-or-create-by-email rule as the AI Screener)."""
    full_name: str = Field(min_length=1, max_length=200)
    email: str = Field(min_length=3, max_length=200)
    phone: Optional[str] = Field(None, max_length=40)


class AgreementIn(BaseModel):
    """Particulars printed in the Employment Agreement (Annexure A). All optional — blanks print as rules to fill by hand."""
    father_name: Optional[str] = Field(None, max_length=200)
    date_of_birth: Optional[date] = None
    address: Optional[str] = Field(None, max_length=500)
    phone: Optional[str] = Field(None, max_length=40)
    onboarding_months: Optional[int] = Field(None, ge=0, le=24)
    lock_in_months: Optional[int] = Field(None, ge=0, le=60)


class OfferIn(BaseModel):
    candidate_id: Optional[str] = None       # existing candidate, or …
    new_candidate: Optional[NewCandidateIn] = None   # … name + email for an external one
    entity_id: str
    template_id: Optional[str] = None
    jd_id: Optional[str] = None
    deployment_id: Optional[str] = None
    designation: str = Field(min_length=1, max_length=120)
    department: Optional[str] = None
    reporting_manager: Optional[str] = None
    place_of_posting: Optional[str] = None
    work_location: Optional[dict] = None     # {label, address, kind: office|client|remote}
    employment_type: str = "permanent"
    fixed_term_end: Optional[date] = None
    joining_date: date
    validity_date: Optional[date] = None
    probation_months: Optional[int] = Field(None, ge=0, le=24)
    notice_probation_days: Optional[int] = Field(None, ge=0, le=365)
    notice_days: Optional[int] = Field(None, ge=0, le=365)
    deputation: bool = True
    ctc_annual: int = Field(ge=1)
    epf: Optional[bool] = None
    variable_components: List[VariableIn] = []
    joining_bonus: Optional[BonusIn] = None
    letter_note: Optional[str] = Field(None, max_length=600)
    agreement: Optional[AgreementIn] = None


class OfferPatch(OfferIn):
    candidate_id: Optional[str] = None       # type: ignore[assignment]
    entity_id: Optional[str] = None          # type: ignore[assignment]
    designation: Optional[str] = None        # type: ignore[assignment]
    joining_date: Optional[date] = None      # type: ignore[assignment]
    ctc_annual: Optional[int] = None         # type: ignore[assignment]
    variable_components: Optional[List[VariableIn]] = None  # type: ignore[assignment]


class DecisionIn(BaseModel):
    decision: str                    # accepted | declined | withdrawn
    note: Optional[str] = None


def _template_for(db: Session, offer_or_body, entity: LegalEntity) -> Optional[SalaryTemplate]:
    tid = getattr(offer_or_body, "template_id", None)
    if tid:
        t = db.get(SalaryTemplate, tid)
        if not t or t.entity_id != entity.id:
            raise HTTPException(400, "Template does not belong to this entity")
        return t
    return (db.query(SalaryTemplate).filter(SalaryTemplate.entity_id == entity.id, SalaryTemplate.active.is_(True))
            .order_by(SalaryTemplate.is_default.desc(), SalaryTemplate.created_at).first())


def _annexure_for(o: Offer, tpl: Optional[SalaryTemplate]) -> dict:
    rows = rows_from_snapshot(o.template_snapshot) if o.template_snapshot else (rows_from_template(tpl) if tpl else [])
    return compute(rows, o.ctc_annual, epf=o.epf)


def _out(db: Session, o: Offer, *, names: dict[str, str] | None = None) -> dict:
    cand = db.get(Candidate, o.candidate_id)
    ent = db.get(LegalEntity, o.entity_id)
    jd = db.get(JobDescription, o.jd_id) if o.jd_id else None
    d = {c.name: getattr(o, c.name) for c in Offer.__table__.columns
         if c.name not in ("template_snapshot", "accept_token_hash", "otp_hash", "otp_expires_at", "otp_attempts")}
    d.update({
        "candidate_name": cand.full_name if cand else None, "candidate_email": cand.primary_email if cand else None,
        "entity_code": ent.code if ent else None, "entity_name": ent.short_name if ent else None,
        "jd_code": jd.code if jd else None, "jd_title": jd.title if jd else None,
        "created_by_name": (names or {}).get(o.created_by_id) if o.created_by_id else None,
        "summary": _summary(o), "variable_annual": sum(int(v.get("amount") or 0) for v in (o.variable_components or []) if v.get("code") != "retention_bonus"), "total_ctc_annual": o.ctc_annual + _variable_total(o),
        "appointment_letter": _appointment_of(db, o),
        "approved_by_name": (db.get(User, o.approved_by_id).name if o.approved_by_id and db.get(User, o.approved_by_id) else None),
        "days_to_expiry": (o.validity_date - date.today()).days if o.status in ("draft", "generated") else None,
    })
    return d


def _appointment_of(db: Session, o: Offer) -> Optional[dict]:
    l = (db.query(Letter).filter(Letter.offer_id == o.id, Letter.kind == "appointment", Letter.deleted_at.is_(None))
         .order_by(Letter.status.desc(), Letter.created_at.desc()).first())
    return {"id": l.id, "ref_no": l.ref_no, "status": l.status} if l else None


def _variable_total(o: Offer) -> int:
    return sum(int(v.get("amount") or 0) for v in (o.variable_components or []))


def _summary(o: Offer) -> str:
    """'11.5 L CTC (1.0 L variable) + 60 k joining bonus · EPF' — the one-line structure on the list.
    Total CTC = fixed + variable, as the letter states it; the joining bonus is one-time and outside."""
    def lakh(n: int) -> str:
        return f"{n/100000:.1f} L" if n >= 100000 else f"{n//1000} k"
    var = _variable_total(o)
    inc = sum(int(v.get("amount") or 0) for v in (o.variable_components or []) if v.get("code") != "retention_bonus")   # retention reads as fixed pay
    parts = [f"{lakh(o.ctc_annual + var)} CTC" + (f" ({lakh(inc)} variable)" if inc else "")]
    if o.joining_bonus and int(o.joining_bonus.get("amount") or 0):
        parts.append(f"{lakh(int(o.joining_bonus['amount']))} joining bonus")
    return " + ".join(parts) + (" · EPF" if o.epf else " · no EPF")


@router.get("")
def list_offers(status: Optional[str] = None, entity_id: Optional[str] = None, candidate_id: Optional[str] = None,
                jd_id: Optional[str] = None, mine: bool = False, q: Optional[str] = None,
                current: dict = Depends(require("offers", "view")), db: Session = Depends(get_db)):
    query = db.query(Offer).filter(Offer.deleted_at.is_(None))
    if status:
        query = query.filter(Offer.status == status)
    if entity_id:
        query = query.filter(Offer.entity_id == entity_id)
    if candidate_id:
        query = query.filter(Offer.candidate_id == candidate_id)
    if jd_id:
        query = query.filter(Offer.jd_id == jd_id)
    if mine:
        query = query.filter(Offer.created_by_id == current["id"])
    rows = query.order_by(Offer.created_at.desc()).limit(500).all()
    names = {u.id: u.name for u in db.query(User.id, User.name).filter(User.id.in_({r.created_by_id for r in rows if r.created_by_id})).all()} if rows else {}
    out = [_out(db, o, names=names) for o in rows]
    if q:
        n = q.strip().lower()
        out = [o for o in out if n in f"{o['candidate_name']} {o['designation']} {o['jd_title']} {o['ref_no']}".lower()]
    return out


def _resolve_candidate(db: Session, body: OfferIn, current: dict) -> Candidate:
    """Existing candidate by id, or find-or-create by email for an external one (same rule as the AI Screener)."""
    if body.candidate_id:
        cand = db.get(Candidate, body.candidate_id)
        if not cand or cand.deleted_at:
            raise HTTPException(404, "Candidate not found")
        return cand
    if not body.new_candidate:
        raise HTTPException(400, "Pick a candidate or enter a name and email")
    email = body.new_candidate.email.strip().lower()
    if "@" not in email or "." not in email.split("@")[-1]:
        raise HTTPException(400, "That email address does not look complete")
    cand = db.query(Candidate).filter(Candidate.primary_email == email, Candidate.deleted_at.is_(None)).first()
    if cand:
        if body.new_candidate.phone and not cand.primary_phone:
            cand.primary_phone = body.new_candidate.phone.strip()
        return cand
    cand = Candidate(full_name=body.new_candidate.full_name.strip(), primary_email=email,
                     primary_phone=(body.new_candidate.phone or "").strip() or None,
                     source="offer", created_by=current["id"])
    db.add(cand); db.flush()
    return cand


@router.post("", status_code=201)
def create_offer(body: OfferIn, current: dict = Depends(require("offers", "create")), db: Session = Depends(get_db)):
    cand = _resolve_candidate(db, body, current)
    ent = db.get(LegalEntity, body.entity_id)
    if not ent or not ent.active:
        raise HTTPException(404, "Entity not found")
    if not ent.offers_enabled:
        raise HTTPException(400, f"Offers are not enabled for {ent.short_name} yet")
    live = db.query(Offer).filter(Offer.candidate_id == cand.id, Offer.deleted_at.is_(None),
                                  Offer.status.in_(("draft", "generated"))).first()
    if live:
        raise HTTPException(409, detail={"message": f"{cand.full_name} already has a {live.status} offer ({live.ref_no or 'draft'}). Withdraw or revise it first.", "offer_id": live.id})
    tpl = _template_for(db, body, ent)
    if not tpl:
        raise HTTPException(400, f"{ent.short_name} has no salary template — add one under Settings → Salary templates")
    if body.employment_type not in ("permanent", "fixed_term"):
        raise HTTPException(400, "employment_type must be permanent or fixed_term")
    if body.employment_type == "fixed_term" and not body.fixed_term_end:
        raise HTTPException(400, "A fixed-term offer needs an end date")
    o = Offer(
        candidate_id=cand.id, entity_id=ent.id, template_id=tpl.id, template_snapshot=snapshot_rows(rows_from_template(tpl)),
        jd_id=body.jd_id, deployment_id=body.deployment_id,
        designation=body.designation.strip(), department=body.department, reporting_manager=body.reporting_manager,
        place_of_posting=body.place_of_posting or ent.city, work_location=body.work_location,
        employment_type=body.employment_type, fixed_term_end=body.fixed_term_end,
        joining_date=body.joining_date,
        validity_date=body.validity_date or (date.today() + timedelta(days=ent.default_validity_days or 7)),
        probation_months=body.probation_months if body.probation_months is not None else ent.default_probation_months,
        notice_probation_days=body.notice_probation_days if body.notice_probation_days is not None else ent.default_notice_probation_days,
        notice_days=body.notice_days if body.notice_days is not None else ent.default_notice_days,
        deputation=body.deputation, ctc_annual=body.ctc_annual,
        epf=body.epf if body.epf is not None else ent.epf_registered,
        variable_components=[v.model_dump() for v in body.variable_components],
        joining_bonus=body.joining_bonus.model_dump() if body.joining_bonus else None,
        letter_note=body.letter_note, created_by_id=current["id"],
        agreement=body.agreement.model_dump(mode="json") if body.agreement else None,
    )
    o.annexure = _annexure_for(o, tpl)
    db.add(o); db.commit(); db.refresh(o)
    return _out(db, o)


def _load(db: Session, offer_id: str) -> Offer:
    o = db.get(Offer, offer_id)
    if not o or o.deleted_at:
        raise HTTPException(404, "Offer not found")
    return o


# declared before /{offer_id}, or 'approvals' would be read as an offer id
@router.get("/approvals")
def approval_settings(current: dict = Depends(require("offers", "view")), db: Session = Depends(get_db)):
    """Whether Generate needs an approval, who approves, and whether the caller is one of them."""
    return {**approvals.summary(db), "is_approver": approvals.is_approver(current)}


@router.get("/{offer_id}")
def get_offer(offer_id: str, current: dict = Depends(require("offers", "view")), db: Session = Depends(get_db)):
    o = _load(db, offer_id)
    d = _out(db, o)
    d["annexure"] = o.annexure or _annexure_for(o, None)
    d["bonus_payouts"] = bonus_payouts(o.joining_date, o.joining_bonus) if o.joining_bonus else []
    d["entity"] = _entity_out(db.get(LegalEntity, o.entity_id))
    return d


def _apply_patch(db: Session, o: Offer, body: OfferPatch) -> None:
    """Overlay the form's fields onto the offer (no commit) — shared by PATCH and the body-based preview."""
    data = body.model_dump(exclude_unset=True)
    ent = db.get(LegalEntity, data.get("entity_id") or o.entity_id)
    if "entity_id" in data and data["entity_id"] != o.entity_id:
        if not ent or not ent.offers_enabled:
            raise HTTPException(400, "Offers are not enabled for that entity")
        o.entity_id = ent.id
        o.template_id = None; o.template_snapshot = None
    if "template_id" in data:
        tpl = _template_for(db, body, ent)
        o.template_id = tpl.id if tpl else None
        o.template_snapshot = snapshot_rows(rows_from_template(tpl)) if tpl else None
    if not o.template_snapshot:
        tpl = _template_for(db, o, ent)
        if tpl:
            o.template_id = tpl.id; o.template_snapshot = snapshot_rows(rows_from_template(tpl))
    for k in ("designation", "department", "reporting_manager", "place_of_posting", "employment_type", "fixed_term_end",
              "joining_date", "validity_date", "probation_months", "notice_probation_days", "notice_days", "deputation",
              "ctc_annual", "epf", "letter_note", "jd_id", "deployment_id", "work_location"):
        if k in data and data[k] is not None or (k in data and k in ("department", "reporting_manager", "letter_note", "fixed_term_end", "jd_id", "deployment_id", "work_location")):
            setattr(o, k, data[k])
    if "variable_components" in data and data["variable_components"] is not None:
        o.variable_components = data["variable_components"]
    if "joining_bonus" in data:
        o.joining_bonus = data["joining_bonus"]
    if "agreement" in data:
        o.agreement = body.agreement.model_dump(mode="json") if body.agreement else None
    o.annexure = _annexure_for(o, None)


@router.patch("/{offer_id}")
def patch_offer(offer_id: str, body: OfferPatch, current: dict = Depends(require("offers", "edit")), db: Session = Depends(get_db)):
    o = _load(db, offer_id)
    if o.status in FINAL:
        raise HTTPException(409, f"This offer is {o.status}; create a revision instead")
    _apply_patch(db, o, body)
    approvals.reset_on_edit(o, current)
    if o.status == "generated":
        # the letter no longer matches — back to draft until regenerated
        o.status = "draft"; o.pdf_s3_key = None; o.generated_at = None
    db.commit(); db.refresh(o)
    return get_offer(o.id, current, db)


def _components_by_code(db: Session) -> dict:
    """code → component, plus name → component so older offers (no code on the row) still get the component's sentence."""
    comps = db.query(SalaryComponent).all()
    out = {c.code: c for c in comps}
    out.update({c.name.strip().lower(): c for c in comps})
    return out


def _pdf_for(db: Session, o: Offer) -> bytes:
    cand = db.get(Candidate, o.candidate_id)
    ent = db.get(LegalEntity, o.entity_id)
    ctx = build_context(offer=o, entity=ent, candidate_name=cand.full_name if cand else "Candidate", candidate_email=cand.primary_email if cand else None,
                        candidate_phone=cand.primary_phone if cand else None,
                        annexure=o.annexure or _annexure_for(o, None), components=_components_by_code(db))
    return render_offer_pdf(**ctx)


@router.get("/{offer_id}/preview.pdf")
def preview_pdf(offer_id: str, current: dict = Depends(require("offers", "view")), db: Session = Depends(get_db)):
    """The letter as it stands, without issuing it (no ref no, no storage)."""
    o = _load(db, offer_id)
    o.annexure = _annexure_for(o, None)
    return Response(content=_pdf_for(db, o), media_type="application/pdf",
                    headers={"Content-Disposition": 'inline; filename="offer-preview.pdf"'})


@router.post("/{offer_id}/preview.pdf")
def preview_pdf_with_changes(offer_id: str, body: OfferPatch, current: dict = Depends(require("offers", "view")), db: Session = Depends(get_db)):
    """Preview the letter with the form's unsaved changes overlaid — nothing is stored and the
    status does not move (so an issued letter can be previewed without going back to draft).
    A final offer previews as it was issued."""
    o = _load(db, offer_id)
    if o.status in FINAL and o.pdf_s3_key:
        return Response(content=s3svc.get_object_bytes(o.pdf_s3_key), media_type="application/pdf",
                        headers={"Content-Disposition": 'inline; filename="offer-issued.pdf"'})
    if o.status not in FINAL:
        _apply_patch(db, o, body)
    try:
        pdf = _pdf_for(db, o)
    finally:
        db.rollback()
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": 'inline; filename="offer-preview.pdf"'})


def _next_ref(db: Session, ent: LegalEntity) -> str:
    year = date.today().year
    prefix = f"OFR/{ent.ref_prefix or ent.code}/{year}/"
    n = db.query(safunc.count(Offer.id)).filter(Offer.entity_id == ent.id, Offer.ref_no.like(prefix + "%")).scalar() or 0
    return f"{prefix}{n + 1:03d}"


@router.post("/{offer_id}/generate")
def generate_offer(offer_id: str, current: dict = Depends(require("offers", "edit")), db: Session = Depends(get_db)):
    """Issue the letter: allocate the reference number, freeze the annexure,
    render and store the PDF. Phase 1 stops here — HR downloads and emails it."""
    o = _load(db, offer_id)
    if o.status in FINAL:
        raise HTTPException(409, f"This offer is {o.status}")
    approvals.gate_generate(db, o, current)
    ent = db.get(LegalEntity, o.entity_id)
    o.annexure = _annexure_for(o, None)
    if o.annexure.get("warnings"):
        raise HTTPException(400, "; ".join(o.annexure["warnings"]))
    if not o.ref_no:
        o.ref_no = _next_ref(db, ent)
    o.generated_at = datetime.now(timezone.utc)
    pdf = _pdf_for(db, o)
    key = f"offers/{o.entity_id}/{o.id}/v{o.version}-{o.ref_no.replace('/', '-')}.pdf"
    s3svc.put_object_bytes(key, pdf, "application/pdf")
    o.pdf_s3_key = key; o.status = "generated"
    db.commit(); db.refresh(o)
    return get_offer(o.id, current, db)


@router.get("/{offer_id}/download")
def download_offer(offer_id: str, inline: bool = False, current: dict = Depends(require("offers", "view")), db: Session = Depends(get_db)):
    o = _load(db, offer_id)
    if not o.pdf_s3_key:
        raise HTTPException(400, "Generate the letter first")
    cand = db.get(Candidate, o.candidate_id)
    name = (cand.full_name if cand else "candidate").replace(" ", "-").lower()
    return Response(content=s3svc.get_object_bytes(o.pdf_s3_key), media_type="application/pdf",
                    headers={"Content-Disposition": f'{"inline" if inline else "attachment"}; filename="offer-{name}-{(o.ref_no or o.id[:8]).replace("/", "-")}.pdf"'})


class SendIn(BaseModel):
    kind: str = "offer"          # offer (letter + link; again = resend) | reminder (link only, after it was sent)


def _accept_exp(o: Offer) -> datetime:
    """Link lives until the end of the day after validity (IST is UTC+5:30; one extra day covers it)."""
    return datetime.combine(o.validity_date + timedelta(days=1), datetime.max.time().replace(microsecond=0), tzinfo=timezone.utc)


def _accept_link(o: Offer) -> str:
    """Deterministic re-mint: same offer + same exp = same token, so a resend or reminder carries the original link."""
    exp = o.accept_token_expires_at or _accept_exp(o)
    token, h = make_offer_token(o.id, exp)
    if o.accept_token_hash != h:
        o.accept_token_hash, o.accept_token_expires_at = h, exp
    return f"{get_settings().frontend_url.rstrip('/')}/offer?token={token}"


@router.post("/{offer_id}/send")
def send_offer(offer_id: str, body: SendIn, current: dict = Depends(require("offers", "edit")), db: Session = Depends(get_db)):
    """Email the candidate — always a manual action from the drawer, never scheduled.
    kind=offer: the letter + accept/decline link (again = resend, same link).
    kind=reminder: a short nudge carrying the same link; only after the offer was sent."""
    o = _load(db, offer_id)
    if o.status != "generated" or not o.pdf_s3_key:
        raise HTTPException(409, "Generate the letter first — only an issued offer can be sent")
    if o.validity_date < date.today():
        raise HTTPException(409, "This offer's validity date has passed — extend it and regenerate before sending")
    cand = db.get(Candidate, o.candidate_id)
    ent = db.get(LegalEntity, o.entity_id)
    if not cand or not cand.primary_email:
        raise HTTPException(400, "The candidate has no email address on file")
    if body.kind not in ("offer", "reminder"):
        raise HTTPException(400, "kind must be offer or reminder")
    link = _accept_link(o)
    cc = [ent.hr_email] if ent.hr_email and ent.hr_email.lower() != (current.get("email") or "").lower() else None
    if body.kind == "reminder":
        if not o.sent_at:
            raise HTTPException(409, "Send the offer first — a reminder carries the link the candidate already has")
        subject, html, text = build_offer_reminder_email(entity=ent, candidate_name=cand.full_name, designation=o.designation,
                                                         validity_date=o.validity_date, link=link, sender_email=current.get("email"))
        queue_email(db, kind="offer_reminder", to_email=cand.primary_email, subject=subject, html=html, text=text,
                    entity_type="offer", entity_id=o.id, reply_to=current.get("email"), cc=cc, audience="candidate", from_name=ent.short_name)
        o.last_reminder_at = datetime.now(timezone.utc)
    else:
        from app.services.salary_engine import inr
        subject, html, text = build_offer_sent_email(
            entity=ent, candidate_name=cand.full_name, designation=o.designation, joining_date=o.joining_date,
            validity_date=o.validity_date, total_ctc_fmt=inr(o.ctc_annual + _variable_total(o)), link=link,
            sender_name=current.get("name"), sender_email=current.get("email"), resent=o.sent_at is not None)
        queue_email(db, kind="offer_sent", to_email=cand.primary_email, subject=subject, html=html, text=text,
                    entity_type="offer", entity_id=o.id, reply_to=current.get("email"), cc=cc, audience="candidate", from_name=ent.short_name,
                    attachments=[{"name": f"Offer-{(o.ref_no or 'letter').replace('/', '-')}.pdf", "s3_key": o.pdf_s3_key, "content_type": "application/pdf"}])
        o.sent_at = datetime.now(timezone.utc); o.sent_to = cand.primary_email
    db.commit(); db.refresh(o)
    return _out(db, o)


@router.get("/{offer_id}/accept-link")
def accept_link(offer_id: str, current: dict = Depends(require("offers", "edit")), db: Session = Depends(get_db)):
    """The candidate's link, for HR to copy into another channel. Same token the email carried."""
    o = _load(db, offer_id)
    if o.status != "generated":
        raise HTTPException(409, f"This offer is {o.status}")
    link = _accept_link(o)
    db.commit()
    return {"link": link, "expires_at": o.accept_token_expires_at}


class ApprovalIn(BaseModel):
    decision: str
    note: Optional[str] = Field(None, max_length=600)


@router.post("/{offer_id}/request-approval")
def request_offer_approval(offer_id: str, current: dict = Depends(require("offers", "edit")), db: Session = Depends(get_db)):
    o = _load(db, offer_id)
    if o.status != "draft":
        raise HTTPException(409, "Only a draft can be sent for approval")
    cand = db.get(Candidate, o.candidate_id)
    approvals.request(db, o, current, kind="offer", title=f"offer for {cand.full_name if cand else 'candidate'} — {o.designation} ({_summary(o)})", link_path=f"/admin/offers?id={o.id}")
    db.commit(); db.refresh(o)
    return _out(db, o)


@router.post("/{offer_id}/approve")
def approve_offer(offer_id: str, body: ApprovalIn, current: dict = Depends(require("offers", "view")), db: Session = Depends(get_db)):
    o = _load(db, offer_id)
    cand = db.get(Candidate, o.candidate_id)
    approvals.decide(db, o, current, body.decision, body.note, kind="offer", title=f"offer for {cand.full_name if cand else 'candidate'} — {o.designation}", link_path=f"/admin/offers?id={o.id}")
    db.commit(); db.refresh(o)
    return _out(db, o)


@router.post("/{offer_id}/decide")
def decide_offer(offer_id: str, body: DecisionIn, current: dict = Depends(require("offers", "edit")), db: Session = Depends(get_db)):
    """HR records the outcome (Phase 1 has no candidate link yet)."""
    o = _load(db, offer_id)
    if body.decision not in ("accepted", "declined", "withdrawn"):
        raise HTTPException(400, "decision must be accepted, declined or withdrawn")
    if o.status in FINAL:
        raise HTTPException(409, f"This offer is already {o.status}")
    if body.decision == "accepted" and o.status != "generated":
        raise HTTPException(400, "Generate the letter before marking it accepted")
    o.status = body.decision; o.decided_at = datetime.now(timezone.utc); o.decision_note = body.note
    if body.decision in ("accepted", "declined") and o.created_by_id and o.created_by_id != current["id"]:
        cand = db.get(Candidate, o.candidate_id)
        notify(db, user_ids=[o.created_by_id], actor_id=current["id"], kind="offer_response",
               title=f"Offer {body.decision}: {cand.full_name if cand else 'candidate'} — {o.designation}",
               body=f"Recorded by {current.get('name') or 'HR'}" + (f": {body.note}" if body.note else ""),
               entity_type="offer", entity_id=o.id, also_email=True, email_link_path=f"/admin/offers?id={o.id}")
    db.commit(); db.refresh(o)
    return _out(db, o)


@router.post("/{offer_id}/revise", status_code=201)
def revise_offer(offer_id: str, current: dict = Depends(require("offers", "create")), db: Session = Depends(get_db)):
    """Version 2: a draft copy of this offer; the old one is withdrawn and keeps its PDF on file."""
    o = _load(db, offer_id)
    if o.status not in ("generated", "declined", "expired"):
        raise HTTPException(409, "Only an issued offer can be revised")
    if o.status == "generated":
        o.status = "withdrawn"; o.decided_at = datetime.now(timezone.utc); o.decision_note = "Superseded by a revision"
    n = Offer(**{c.name: getattr(o, c.name) for c in Offer.__table__.columns
                 if c.name not in ("id", "ref_no", "status", "pdf_s3_key", "generated_at", "decided_at", "decision_note",
                                   "created_at", "updated_at", "version", "supersedes_id", "created_by_id")})
    n.version = (o.version or 1) + 1; n.supersedes_id = o.id; n.status = "draft"; n.created_by_id = current["id"]
    db.add(n); db.commit(); db.refresh(n)
    return _out(db, n)


@router.delete("/{offer_id}")
def delete_offer(offer_id: str, current: dict = Depends(require("offers", "delete")), db: Session = Depends(get_db)):
    o = _load(db, offer_id)
    if o.status != "draft":
        raise HTTPException(409, "Only drafts can be deleted; withdraw an issued offer instead")
    o.deleted_at = datetime.now(timezone.utc); db.commit()
    return {"ok": True}


@router.get("/candidates/{candidate_id}/context")
def candidate_context(candidate_id: str, current: dict = Depends(require("offers", "view")), db: Session = Depends(get_db)):
    """Prefill for the form: the candidate, their selected requirements and
    deployments, and any earlier offers."""
    cand = db.get(Candidate, candidate_id)
    if not cand or cand.deleted_at:
        raise HTTPException(404, "Candidate not found")
    from app.models.jd import JDAssignment
    assignments = (db.query(JDAssignment, JobDescription).join(JobDescription, JobDescription.id == JDAssignment.jd_id)
                   .filter(JDAssignment.candidate_id == cand.id, JDAssignment.deleted_at.is_(None))
                   .order_by(JDAssignment.decided_at.desc().nullslast(), JDAssignment.submitted_at.desc()).all())
    deployments = db.query(Deployment).filter(Deployment.candidate_id == cand.id).order_by(Deployment.created_at.desc()).limit(5).all() \
        if hasattr(Deployment, "candidate_id") else []
    return {
        "candidate": {"id": cand.id, "name": cand.full_name, "email": cand.primary_email, "phone": cand.primary_phone,
                      "location": cand.location, "years_of_experience": cand.years_of_experience},
        "requirements": [{"jd_id": j.id, "code": j.code, "title": j.title, "status": a.status,
                          "client_company_id": j.client_company_id} for a, j in assignments],
        "deployments": [{"id": d.id, "start_date": getattr(d, "start_date", None), "status": getattr(d, "status", None)} for d in deployments],
        "offers": [_out(db, o) for o in db.query(Offer).filter(Offer.candidate_id == cand.id, Offer.deleted_at.is_(None))
                   .order_by(Offer.created_at.desc()).all()],
    }
