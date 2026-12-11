from datetime import datetime, timezone
from decimal import Decimal
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.database import get_db
from app.auth.jwt import get_current_user, require_non_candidate
from app.auth.permissions import require, filter_by_scope, has_permission
from app.services.company_names import find_same_name, same_name_message
from app.models.company import Company, CompanyContact
from app.services.entity_settings import load_definitions
from app.services.grid_query import list_rows, apply_filter_model, apply_quick_search
from app.services.activity import log as log_activity, diff_payload
from app.services.account_360 import build_account_360
from pydantic import BaseModel
from typing import Optional, List, Literal as _L
from app.schemas.lead import FilterModelEntry as _FilterEntry
from app.schemas.custom_fields import (
    validate_custom_fields_payload,
    validate_partial_custom_fields,
)
from app.schemas.company import (
    CompanyCreate,
    CompanyUpdate,
    CompanyOut,
    CompanyContactOut,
    SalesContactOut,
    CompanyListRequest,
    CompanyListResponse,
    CompanyBulkUpdateRequest,
    Account360Response,
    entity_type_for,
)


def _sales_contact_out(c: CompanyContact) -> SalesContactOut:
    return SalesContactOut(
        id=c.id, company_id=c.company_id,
        full_name=c.full_name or c.name, designation=c.designation or c.title,
        email=c.email, phone=c.phone, linkedin_url=c.linkedin_url,
        timezone=c.timezone, role_in_deal=c.role_in_deal,
        created_at=c.created_at, updated_at=c.updated_at,
    )

router = APIRouter(prefix="/companies", tags=["Companies"])


CORE_COLUMNS = {
    "name": Company.name,
    "website": Company.website,
    "primary_email": Company.primary_email,
    "primary_phone": Company.primary_phone,
    "city": Company.city,
    "state": Company.state,
    "country": Company.country,
    "status": Company.status,
    "owner_id": Company.owner_id,
    "created_at": Company.created_at,
    "updated_at": Company.updated_at,
}


def _module_for(company_type: str | None) -> str:
    """Which permission module governs this company type."""
    return "vendors" if company_type == "vendor" else "companies"


def _require_type(db: Session, user_id: str, company_type: str | None, action: str,
                  min_scope: str = "own") -> str:
    """The permission check for a company follows its type.

    This router serves clients, leads and vendors from one table. Vendors are
    governed by the `vendors` module (recruiters' directory, commercially
    sensitive rates — Satish, 2026-08-28); clients and leads by `companies`
    (the sales side). Until 2026-09-16 every route ALSO demanded `companies`,
    so Recruiters had to hold client write grants just to work vendors — and
    HR could edit client records through that door. Now exactly one module
    applies, chosen by type, and the caller gets its name back for scoping.

    Fails CLOSED: 403 unless the user holds `action` on that one module.
    """
    module = _module_for(company_type)
    if not has_permission(db, user_id, module, action, min_scope):
        raise HTTPException(
            status_code=403, detail=f"Missing permission: {action} on {module}"
        )
    return module


def _reject_same_name(db: Session, company_type: str, name: str | None,
                      exclude_id: str | None = None) -> None:
    existing = find_same_name(db, company_type, name, exclude_id=exclude_id)
    if existing:
        raise HTTPException(status_code=409, detail=same_name_message(company_type, existing))


def _to_out(c: Company, contacts: list | None = None) -> CompanyOut:
    return CompanyOut(
        id=c.id,
        company_type=c.company_type,
        name=c.name,
        website=c.website,
        industry=c.industry,
        segment=c.segment,
        hq_location=c.hq_location,
        primary_email=c.primary_email,
        primary_phone=c.primary_phone,
        address=c.address,
        city=c.city,
        state=c.state,
        country=c.country,
        status=c.status,
        notes=c.notes,
        tags=c.tags,
        owner_id=c.owner_id,
        created_by=c.created_by,
        spoc_name=c.spoc_name,
        spoc_email=c.spoc_email,
        spoc_phone=c.spoc_phone,
        linkedin_url=c.linkedin_url,
        priority=c.priority,
        vendor_type=c.vendor_type,
        payment_terms_days=c.payment_terms_days,
        commission_value=c.commission_value,
        commission_unit=c.commission_unit,
        resume_template_code=c.resume_template_code,
        contacts=[
            CompanyContactOut(id=ct.id, level=ct.level, name=ct.name,
                              email=ct.email, phone=ct.phone, title=ct.title)
            for ct in (contacts or [])
        ],
        custom_fields=c.custom_fields or {},
        created_at=c.created_at,
        updated_at=c.updated_at,
    )


def _load_contacts(db: Session, company_id: str) -> list[CompanyContact]:
    # Only the L1/L2/L3 escalation matrix — level-less sales contacts (M2) are
    # served via the dedicated /contacts endpoints.
    return (
        db.query(CompanyContact)
        .filter(CompanyContact.company_id == company_id, CompanyContact.level.isnot(None))
        .order_by(CompanyContact.level)
        .all()
    )


def _replace_contacts(db: Session, company_id: str, contacts: list) -> None:
    """Replace the full L1-L3 contact set for a company. Leaves level-less sales
    contacts untouched."""
    db.query(CompanyContact).filter(
        CompanyContact.company_id == company_id, CompanyContact.level.isnot(None)
    ).delete()
    for ct in contacts:
        # Skip fully-empty rows so clearing a level removes it.
        if not any([ct.name, ct.email, ct.phone, ct.title]):
            continue
        db.add(CompanyContact(
            company_id=company_id, level=ct.level, name=ct.name,
            email=ct.email, phone=ct.phone, title=ct.title,
        ))


@router.get("/distinct/{column}")
def distinct_values(
    column: str,
    company_type: str = Query(...),
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    module = _require_type(db, current["id"], company_type, "view")
    allowed = {"status", "city", "state", "country"}
    if column not in allowed:
        raise HTTPException(status_code=400, detail=f"Distinct not allowed for '{column}'")
    col = getattr(Company, column)
    base = (
        db.query(col)
        .filter(
            Company.deleted_at.is_(None),
            Company.company_type == company_type,
            col.isnot(None),
        )
    )
    base = filter_by_scope(
        base, db=db, user_id=current["id"],
        module=module, action="view", owner_column=Company.owner_id,
    )
    rows = base.distinct().order_by(col.asc()).all()
    return {"values": [r[0] for r in rows]}


class CompanyOption(BaseModel):
    id: str
    name: str


@router.get("/options", response_model=List[CompanyOption])
def company_options(
    company_type: _L["vendor", "client"] = Query(...),
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    """Names for pickers (requirement form, engagements) — id + name only.

    Recruiters hold no `companies` grant at all (Satish, 2026-09-16: they
    should not see the Sales section, only client names in dropdowns), so
    client names are open to every signed-in employee: they already appear
    on every requirement and deployment. Vendors stay behind `vendors.view`
    (rates and SPOCs are the sensitive part; the directory is scoped).
    """
    if company_type == "vendor":
        _require_type(db, current["id"], "vendor", "view")
    rows = (
        db.query(Company.id, Company.name)
        .filter(Company.deleted_at.is_(None), Company.company_type == company_type)
        .order_by(func.lower(Company.name))
        .all()
    )
    return [CompanyOption(id=i, name=n) for i, n in rows]


@router.post("/list", response_model=CompanyListResponse)
def list_(
    body: CompanyListRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    _require_type(db, current["id"], body.company_type, "view")
    entity = entity_type_for(body.company_type)
    defs = load_definitions(db, entity)
    base = db.query(Company).filter(
        Company.deleted_at.is_(None),
        Company.company_type == body.company_type,
    )
    base = filter_by_scope(
        # Scoped by the SAME module that guards it: a Recruiter is `own` on
        # companies but `all` on vendors, so filtering the vendor list by the
        # companies scope would show them an empty directory.
        base, db=db, user_id=current["id"],
        module=_module_for(body.company_type), action="view",
        owner_column=Company.owner_id,
    )
    rows, total = list_rows(
        db,
        base_query=base,
        model=Company,
        start_row=body.start_row,
        end_row=body.end_row,
        sort_model=body.sort_model,
        filter_model=body.filter_model,
        quick_search=body.quick_search,
        definitions=defs,
        core_columns=CORE_COLUMNS,
        search_columns=[Company.name, Company.primary_email, Company.primary_phone],
        default_order_col=Company.created_at,
    )
    # Escalation contacts in ONE batched query, not per row. The vendor page
    # decides "can I reach them?" from contacts as well as the SPOC, so a list
    # without them marks an L2-only vendor unreachable and disables Float.
    by_company: dict[str, list] = {}
    if rows:
        for ct in (
            db.query(CompanyContact)
            .filter(
                CompanyContact.company_id.in_([r.id for r in rows]),
                CompanyContact.level.isnot(None),
            )
            .all()
        ):
            by_company.setdefault(ct.company_id, []).append(ct)
    return CompanyListResponse(
        rows=[_to_out(r, by_company.get(r.id)) for r in rows], total=total,
    )


@router.post("", response_model=CompanyOut)
def create_company(
    data: CompanyCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    _require_type(db, current["id"], data.company_type, "create")
    _reject_same_name(db, data.company_type, data.name)
    if data.company_type == "vendor":
        from app.services.vendor_duplicates import is_free_mail, FREE_MAIL_MESSAGE
        if is_free_mail(data.spoc_email) or is_free_mail(data.primary_email):
            raise HTTPException(status_code=400, detail=FREE_MAIL_MESSAGE)
    defs = load_definitions(db, entity_type_for(data.company_type))
    try:
        cf = validate_custom_fields_payload(defs, data.custom_fields, enforce_required=True)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    c = Company(
        company_type=data.company_type,
        name=data.name,
        website=data.website,
        industry=data.industry,
        segment=data.segment,
        hq_location=data.hq_location,
        primary_email=data.primary_email,
        primary_phone=data.primary_phone,
        address=data.address,
        city=data.city,
        state=data.state,
        country=data.country,
        status=data.status,
        notes=data.notes,
        tags=data.tags,
        owner_id=data.owner_id or current["id"],
        created_by=current["id"],
        spoc_name=data.spoc_name,
        spoc_email=data.spoc_email,
        spoc_phone=data.spoc_phone,
        linkedin_url=data.linkedin_url,
        priority=data.priority,
        vendor_type=data.vendor_type,
        payment_terms_days=data.payment_terms_days,
        commission_value=data.commission_value,
        commission_unit=data.commission_unit,
        resume_template_code=data.resume_template_code,
        custom_fields=cf,
    )
    db.add(c)
    db.flush()
    if data.contacts:
        _replace_contacts(db, c.id, data.contacts)
    db.commit()
    db.refresh(c)
    log_activity(db, entity_type="company", entity_id=c.id, action="created",
                 actor_id=current["id"],
                 payload={"name": c.name, "company_type": c.company_type, "status": c.status})
    return _to_out(c, _load_contacts(db, c.id))


@router.get("/vendor-duplicates")
def vendor_duplicates(
    email: Optional[str] = None, website: Optional[str] = None, name: Optional[str] = None,
    gstin: Optional[str] = None, pan: Optional[str] = None, exclude: Optional[str] = None,
    db: Session = Depends(get_db),
    _: dict = Depends(require("vendors", "view")),
):
    """The whisper before a vendor is created twice: who already exists, and who
    already invited them. Informs; the caller decides — except on GSTIN/PAN."""
    from app.services.vendor_duplicates import find_vendor_duplicates
    if not any((email, website, name, gstin, pan)):
        return {"vendors": [], "registrations": [], "verdict": "none"}
    from app.services.vendor_duplicates import is_free_mail
    out = find_vendor_duplicates(db, email=email, website=website, name=name, gstin=gstin, pan=pan,
                                 exclude_company_id=exclude)
    out["free_mail"] = is_free_mail(email)
    return out


@router.get("/client-stats")
def client_stats(
    db: Session = Depends(get_db),
    _: dict = Depends(require("companies", "view")),
):
    """Per-client aggregates for the Clients grid: what the CRM actually knows
    about each account now that clients anchor Requirements and Deployments.
    One query per dimension, merged client-side by company id."""
    from sqlalchemy import func as safunc
    from app.models.activity import Activity
    from app.models.deployment import Deployment
    from app.models.jd import JobDescription

    ids = [r[0] for r in db.query(Company.id).filter(
        Company.company_type == "client", Company.deleted_at.is_(None)).all()]
    if not ids:
        return {}
    contacts = dict(db.query(CompanyContact.company_id, safunc.count()).filter(
        CompanyContact.company_id.in_(ids)).group_by(CompanyContact.company_id).all())
    open_jds = dict(db.query(JobDescription.client_company_id, safunc.count()).filter(
        JobDescription.client_company_id.in_(ids),
        JobDescription.deleted_at.is_(None), JobDescription.status == "open",
    ).group_by(JobDescription.client_company_id).all())
    active_deps = dict(db.query(Deployment.vendor_company_id, safunc.count()).filter(
        Deployment.vendor_company_id.in_(ids),
        Deployment.deleted_at.is_(None), Deployment.status == "active",
    ).group_by(Deployment.vendor_company_id).all())
    last_act = dict(db.query(Activity.entity_id, safunc.max(Activity.created_at)).filter(
        Activity.entity_type == "company", Activity.entity_id.in_(ids),
    ).group_by(Activity.entity_id).all())
    return {
        cid: {
            "contacts": int(contacts.get(cid, 0)),
            "open_requirements": int(open_jds.get(cid, 0)),
            "active_deployments": int(active_deps.get(cid, 0)),
            "last_activity": last_act[cid].isoformat() if cid in last_act else None,
        }
        for cid in ids
    }


@router.get("/{company_id}/account-360", response_model=Account360Response)
def account_360(
    company_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    """Aggregated Account 360 view: contacts, leads, opportunities, activities,
    documents for one account (single round-trip for the tabbed UI)."""
    ctype = db.query(Company.company_type).filter(
        Company.id == company_id, Company.deleted_at.is_(None)
    ).scalar()
    if ctype is None:
        raise HTTPException(status_code=404, detail="Account not found")
    module = _require_type(db, current["id"], ctype, "view")
    base = db.query(Company).filter(Company.id == company_id, Company.deleted_at.is_(None))
    base = filter_by_scope(
        base, db=db, user_id=current["id"],
        module=module, action="view", owner_column=Company.owner_id,
    )
    if not base.first():
        raise HTTPException(status_code=404, detail="Account not found")

    data = build_account_360(db, company_id)
    if not data:
        raise HTTPException(status_code=404, detail="Account not found")

    def _row(obj, fields: tuple) -> dict:
        out = {f: getattr(obj, f, None) for f in fields}
        # JSON-safe: datetimes/dates -> isoformat, Decimal -> float.
        for k, v in list(out.items()):
            if hasattr(v, "isoformat"):
                out[k] = v.isoformat()
            elif isinstance(v, Decimal):
                out[k] = float(v)
        return out

    return Account360Response(
        account=_to_out(data["account"], _load_contacts(db, company_id)),
        contacts=[_sales_contact_out(c) for c in data["contacts"] if c.level is None],
        leads=[_row(l, ("id", "full_name", "primary_email", "state", "lead_score",
                        "owner_id", "created_at")) for l in data["leads"]],
        opportunities=[_row(o, ("id", "lead_id", "state", "estimated_value",
                                "currency", "probability", "expected_close_date",
                                "created_at")) for o in data["opportunities"]],
        activities=[_row(a, ("id", "entity_type", "entity_id", "action",
                             "touch_type", "direction", "outcome", "occurred_at",
                             "created_at")) for a in data["activities"]],
        documents=[_row(d, ("id", "name", "doc_type", "version", "status",
                            "sent_at", "signed_at", "created_at")) for d in data["documents"]],
        counts=data["counts"],
    )


@router.get("/{company_id}", response_model=CompanyOut)
def get_company(
    company_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    ctype = db.query(Company.company_type).filter(
        Company.id == company_id, Company.deleted_at.is_(None)
    ).scalar()
    if ctype is None:
        raise HTTPException(status_code=404, detail="Company not found")
    module = _require_type(db, current["id"], ctype, "view")
    base = db.query(Company).filter(Company.id == company_id, Company.deleted_at.is_(None))
    base = filter_by_scope(
        base, db=db, user_id=current["id"],
        module=module, action="view", owner_column=Company.owner_id,
    )
    c = base.first()
    if not c:
        raise HTTPException(status_code=404, detail="Company not found")
    return _to_out(c, _load_contacts(db, c.id))


@router.patch("/{company_id}", response_model=CompanyOut)
def update_company(
    company_id: str,
    data: CompanyUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    ctype = db.query(Company.company_type).filter(
        Company.id == company_id, Company.deleted_at.is_(None)
    ).scalar()
    if ctype is None:
        raise HTTPException(status_code=404, detail="Company not found")
    module = _require_type(db, current["id"], ctype, "edit")
    base = db.query(Company).filter(Company.id == company_id, Company.deleted_at.is_(None))
    base = filter_by_scope(
        base, db=db, user_id=current["id"],
        module=module, action="edit", owner_column=Company.owner_id,
    )
    c = base.first()
    if not c:
        raise HTTPException(status_code=404, detail="Company not found")
    before = {"status": c.status, "name": c.name, "owner_id": c.owner_id}
    fields = data.model_dump(exclude_unset=True)
    if fields.get("name"):
        _reject_same_name(db, c.company_type, fields["name"], exclude_id=c.id)
    if c.company_type == "vendor":
        from app.services.vendor_duplicates import is_free_mail, FREE_MAIL_MESSAGE
        if is_free_mail(fields.get("spoc_email")) or is_free_mail(fields.get("primary_email")):
            raise HTTPException(status_code=400, detail=FREE_MAIL_MESSAGE)
    cf_patch = fields.pop("custom_fields", None)
    contacts_set = "contacts" in fields
    fields.pop("contacts", None)
    for k, v in fields.items():
        setattr(c, k, v)
    if contacts_set:
        # Explicit contacts in the payload replace the full L1-L3 set.
        _replace_contacts(db, c.id, data.contacts or [])
    if cf_patch is not None:
        defs = load_definitions(db, entity_type_for(c.company_type))
        try:
            normalized = validate_partial_custom_fields(defs, cf_patch)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        existing = dict(c.custom_fields or {})
        for def_id, val in normalized.items():
            if val is None:
                existing.pop(def_id, None)
            else:
                existing[def_id] = val
        c.custom_fields = existing
        flag_modified(c, "custom_fields")
    db.commit()
    db.refresh(c)
    after = {"status": c.status, "name": c.name, "owner_id": c.owner_id}
    diff = diff_payload(before, after)
    if diff:
        log_activity(db, entity_type="company", entity_id=c.id,
                     action="status_changed" if "status" in diff else "updated",
                     actor_id=current["id"], payload=diff)
    return _to_out(c, _load_contacts(db, c.id))


def _apply_company_patch(c, fields: dict, cf_patch: dict | None, defs_by_type: dict, db: Session):
    fields.pop("contacts", None)  # contacts aren't editable via bulk patch
    for k, v in fields.items():
        setattr(c, k, v)
    if cf_patch is not None:
        entity = entity_type_for(c.company_type)
        if entity not in defs_by_type:
            defs_by_type[entity] = load_definitions(db, entity)
        try:
            normalized = validate_partial_custom_fields(defs_by_type[entity], cf_patch)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=f"{c.id}: {e}")
        existing = dict(c.custom_fields or {})
        for def_id, val in normalized.items():
            if val is None:
                existing.pop(def_id, None)
            else:
                existing[def_id] = val
        c.custom_fields = existing
        flag_modified(c, "custom_fields")


@router.post("/bulk-update")
def bulk_update(
    data: CompanyBulkUpdateRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    updated = 0
    defs_by_type: dict = {}

    # Mode A: filter + single patch
    if data.items is None:
        if not data.patch or data.filter_model is None:
            raise HTTPException(status_code=400, detail="Provide either `items` or `filter_model` + `patch`")
        if not data.company_type:
            raise HTTPException(status_code=400, detail="company_type required for filter mode")
        module = _require_type(db, current["id"], data.company_type, "edit", "team")
        defs = load_definitions(db, entity_type_for(data.company_type))
        base = db.query(Company).filter(
            Company.deleted_at.is_(None),
            Company.company_type == data.company_type,
        )
        base = filter_by_scope(
            base, db=db, user_id=current["id"],
            module=module, action="edit", owner_column=Company.owner_id,
        )
        base = apply_filter_model(
            base, model=Company, filter_model=data.filter_model,
            core_columns=CORE_COLUMNS, definitions=defs,
        )
        if data.quick_search:
            base = apply_quick_search(
                base, data.quick_search,
                search_columns=[Company.name, Company.primary_email, Company.primary_phone],
            )
        rows = base.limit(5000).all()
        fields = data.patch.model_dump(exclude_unset=True)
        cf_patch = fields.pop("custom_fields", None)
        if fields.get("name") and len(rows) > 1:
            raise HTTPException(status_code=400, detail="A name applies to one company — pick a single row to rename.")
        for c in rows:
            if fields.get("name"):
                _reject_same_name(db, c.company_type, fields["name"], exclude_id=c.id)
            _apply_company_patch(c, dict(fields), cf_patch, defs_by_type, db)
            updated += 1
        db.commit()
        return {"updated": updated}

    # Mode B: per-row items — each row is checked against ITS type's module.
    for item in data.items:
        ctype = db.query(Company.company_type).filter(
            Company.id == item.id, Company.deleted_at.is_(None)
        ).scalar()
        if ctype is None:
            continue
        module = _require_type(db, current["id"], ctype, "edit", "team")
        base = db.query(Company).filter(Company.id == item.id, Company.deleted_at.is_(None))
        base = filter_by_scope(
            base, db=db, user_id=current["id"],
            module=module, action="edit", owner_column=Company.owner_id,
        )
        c = base.first()
        if not c:
            continue
        fields = item.patch.model_dump(exclude_unset=True)
        cf_patch = fields.pop("custom_fields", None)
        if fields.get("name"):
            _reject_same_name(db, c.company_type, fields["name"], exclude_id=c.id)
        _apply_company_patch(c, fields, cf_patch, defs_by_type, db)
        updated += 1
    db.commit()
    return {"updated": updated}


class CompanyBulkDeleteRequest(BaseModel):
    ids: Optional[List[str]] = None
    company_type: Optional[_L["vendor", "client"]] = None
    filter_model: Optional[dict] = None
    quick_search: Optional[str] = None


@router.post("/bulk-delete")
def bulk_delete(
    data: CompanyBulkDeleteRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    if data.ids is None and data.filter_model is None and not data.quick_search:
        raise HTTPException(status_code=400, detail="Provide ids or filter_model/quick_search")
    if data.ids is not None:
        # Ids may mix types; each type is checked against its own module.
        rows = []
        types = [t for (t,) in db.query(Company.company_type).filter(
            Company.id.in_(data.ids), Company.deleted_at.is_(None)).distinct().all()]
        for ctype in types:
            module = _require_type(db, current["id"], ctype, "delete", "team")
            base = db.query(Company).filter(
                Company.id.in_(data.ids), Company.deleted_at.is_(None),
                Company.company_type == ctype,
            )
            base = filter_by_scope(
                base, db=db, user_id=current["id"],
                module=module, action="delete", owner_column=Company.owner_id,
            )
            rows.extend(base.limit(5000).all())
    else:
        if not data.company_type:
            raise HTTPException(status_code=400, detail="company_type required for filter mode")
        module = _require_type(db, current["id"], data.company_type, "delete", "team")
        defs = load_definitions(db, entity_type_for(data.company_type))
        base = db.query(Company).filter(
            Company.deleted_at.is_(None),
            Company.company_type == data.company_type,
        )
        base = filter_by_scope(
            base, db=db, user_id=current["id"],
            module=module, action="delete", owner_column=Company.owner_id,
        )
        if data.filter_model:
            base = apply_filter_model(
                base, model=Company, filter_model=data.filter_model,
                core_columns=CORE_COLUMNS, definitions=defs,
            )
        if data.quick_search:
            base = apply_quick_search(
                base, data.quick_search,
                search_columns=[Company.name, Company.primary_email, Company.primary_phone],
            )
        rows = base.limit(5000).all()
    now = datetime.now(timezone.utc)
    for c in rows:
        c.deleted_at = now
    db.commit()
    for c in rows:
        log_activity(db, entity_type="company", entity_id=c.id,
                     action="deleted", actor_id=current["id"], payload={"via": "bulk"})
    return {"deleted": len(rows)}


@router.delete("/{company_id}")
def delete_company(
    company_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    ctype = db.query(Company.company_type).filter(
        Company.id == company_id, Company.deleted_at.is_(None)
    ).scalar()
    if ctype is None:
        raise HTTPException(status_code=404, detail="Company not found")
    module = _require_type(db, current["id"], ctype, "delete")
    base = db.query(Company).filter(Company.id == company_id, Company.deleted_at.is_(None))
    base = filter_by_scope(
        base, db=db, user_id=current["id"],
        module=module, action="delete", owner_column=Company.owner_id,
    )
    c = base.first()
    if not c:
        raise HTTPException(status_code=404, detail="Company not found")
    c.deleted_at = datetime.now(timezone.utc)
    db.commit()
    log_activity(db, entity_type="company", entity_id=c.id, action="deleted", actor_id=current["id"])
    return {"ok": True}
