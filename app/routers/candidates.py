from datetime import datetime, timezone
from html import escape as _esc
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.database import get_db
from app.auth.jwt import get_current_user, require_non_candidate, require_admin
from app.auth.permissions import require, filter_by_scope
from app.models.candidate import Candidate
from app.services.entity_settings import load_definitions
from app.services.grid_query import list_rows, apply_filter_model, apply_quick_search
from app.services.activity import log as log_activity, diff_payload
from app.schemas.custom_fields import (
    validate_custom_fields_payload,
    validate_partial_custom_fields,
)
from app.schemas.candidate import (
    CandidateCreate,
    CandidateUpdate,
    CandidateOut,
    CandidateListRequest,
    CandidateListResponse,
    CandidateBulkUpdateRequest,
    CandidateHireRequest,
    CandidateHireResponse,
    CandidateRejectRequest,
)

router = APIRouter(prefix="/candidates", tags=["Candidates"])

ENTITY = "candidate"

CORE_COLUMNS = {
    "full_name": Candidate.full_name,
    "primary_email": Candidate.primary_email,
    "primary_phone": Candidate.primary_phone,
    "current_title": Candidate.current_title,
    "current_company": Candidate.current_company,
    "location": Candidate.location,
    "status": Candidate.status,
    "source": Candidate.source,
    "owner_id": Candidate.owner_id,
    "created_at": Candidate.created_at,
    "updated_at": Candidate.updated_at,
}


def _to_out(c: Candidate) -> CandidateOut:
    return CandidateOut(
        id=c.id,
        full_name=c.full_name,
        primary_email=c.primary_email,
        primary_phone=c.primary_phone,
        current_title=c.current_title,
        current_company=c.current_company,
        location=c.location,
        tech_stack=c.tech_stack,
        expertise=c.expertise,
        years_of_experience=c.years_of_experience,
        status=c.status,
        candidate_type=c.candidate_type,
        vendor_company_id=c.vendor_company_id,
        talent_pool=c.talent_pool,
        source=c.source,
        notes=c.notes,
        tags=c.tags,
        resume_document_id=c.resume_document_id,
        owner_id=c.owner_id,
        created_by=c.created_by,
        custom_fields=c.custom_fields or {},
        created_at=c.created_at,
        updated_at=c.updated_at,
    )


@router.post("/list", response_model=CandidateListResponse)
def list_(
    body: CandidateListRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("candidates", "view")),
):
    defs = load_definitions(db, ENTITY)
    base = db.query(Candidate).filter(Candidate.deleted_at.is_(None))
    base = filter_by_scope(
        base, db=db, user_id=current["id"],
        module="candidates", action="view", owner_column=Candidate.owner_id,
    )
    rows, total = list_rows(
        db,
        base_query=base,
        model=Candidate,
        start_row=body.start_row,
        end_row=body.end_row,
        sort_model=body.sort_model,
        filter_model=body.filter_model,
        quick_search=body.quick_search,
        definitions=defs,
        core_columns=CORE_COLUMNS,
        search_columns=[Candidate.full_name, Candidate.primary_email, Candidate.primary_phone],
        default_order_col=Candidate.created_at,
    )
    return CandidateListResponse(rows=[_to_out(r) for r in rows], total=total)


@router.post("", response_model=CandidateOut)
def create_candidate(
    data: CandidateCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("candidates", "create")),
):
    defs = load_definitions(db, ENTITY)
    try:
        cf = validate_custom_fields_payload(defs, data.custom_fields, enforce_required=True)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    c = Candidate(
        full_name=data.full_name,
        primary_email=data.primary_email,
        primary_phone=data.primary_phone,
        current_title=data.current_title,
        current_company=data.current_company,
        location=data.location,
        status=data.status,
        candidate_type=data.candidate_type,
        vendor_company_id=data.vendor_company_id,
        source=data.source,
        notes=data.notes,
        tags=data.tags,
        resume_document_id=data.resume_document_id,
        owner_id=data.owner_id or current["id"],
        created_by=current["id"],
        custom_fields=cf,
    )
    db.add(c)
    db.commit()
    db.refresh(c)
    log_activity(db, entity_type="candidate", entity_id=c.id, action="created",
                 actor_id=current["id"],
                 payload={"full_name": c.full_name, "status": c.status})
    return _to_out(c)


@router.get("/{candidate_id}", response_model=CandidateOut)
def get_candidate(
    candidate_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("candidates", "view")),
):
    base = db.query(Candidate).filter(Candidate.id == candidate_id, Candidate.deleted_at.is_(None))
    base = filter_by_scope(
        base, db=db, user_id=current["id"],
        module="candidates", action="view", owner_column=Candidate.owner_id,
    )
    c = base.first()
    if not c:
        raise HTTPException(status_code=404, detail="Candidate not found")
    return _to_out(c)


@router.patch("/{candidate_id}", response_model=CandidateOut)
def update_candidate(
    candidate_id: str,
    data: CandidateUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("candidates", "edit")),
):
    base = db.query(Candidate).filter(Candidate.id == candidate_id, Candidate.deleted_at.is_(None))
    base = filter_by_scope(
        base, db=db, user_id=current["id"],
        module="candidates", action="edit", owner_column=Candidate.owner_id,
    )
    c = base.first()
    if not c:
        raise HTTPException(status_code=404, detail="Candidate not found")
    before = {"status": c.status, "full_name": c.full_name, "owner_id": c.owner_id}
    fields = data.model_dump(exclude_unset=True)
    cf_patch = fields.pop("custom_fields", None)
    for k, v in fields.items():
        setattr(c, k, v)
    if cf_patch is not None:
        defs = load_definitions(db, ENTITY)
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
    after = {"status": c.status, "full_name": c.full_name, "owner_id": c.owner_id}
    diff = diff_payload(before, after)
    if diff:
        log_activity(db, entity_type="candidate", entity_id=c.id,
                     action="status_changed" if "status" in diff else "updated",
                     actor_id=current["id"], payload=diff)
    return _to_out(c)


def _apply_candidate_patch(c: Candidate, fields: dict, cf_patch: dict | None, defs: list):
    for k, v in fields.items():
        setattr(c, k, v)
    if cf_patch is not None:
        try:
            normalized = validate_partial_custom_fields(defs, cf_patch)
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


@router.delete("/{candidate_id}")
def delete_candidate(
    candidate_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("candidates", "delete")),
):
    base = db.query(Candidate).filter(Candidate.id == candidate_id, Candidate.deleted_at.is_(None))
    base = filter_by_scope(
        base, db=db, user_id=current["id"],
        module="candidates", action="delete", owner_column=Candidate.owner_id,
    )
    c = base.first()
    if not c:
        raise HTTPException(status_code=404, detail="Candidate not found")
    c.deleted_at = datetime.now(timezone.utc)
    db.commit()
    log_activity(db, entity_type="candidate", entity_id=c.id, action="deleted", actor_id=current["id"])
    return {"ok": True}


# ---------------------------------------------------------------------------
# Outcome actions: hire (→ onboarding) and reject (+ talent pool)
# ---------------------------------------------------------------------------


@router.post("/{candidate_id}/hire", response_model=CandidateHireResponse)
def hire_candidate(
    candidate_id: str,
    body: CandidateHireRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require_admin),
):
    """Promote a candidate into the onboarding pipeline: create the person +
    onboarding row (reusing the People invite flow), and mark the candidate
    placed. Requires admin (same as POST /people)."""
    c = db.query(Candidate).filter(
        Candidate.id == candidate_id, Candidate.deleted_at.is_(None),
    ).first()
    if not c:
        raise HTTPException(status_code=404, detail="Candidate not found")

    email = (body.email or c.primary_email or "").strip().lower()
    if not email:
        raise HTTPException(status_code=400, detail="An email is required to start onboarding")

    # Build the People invite and reuse create_person — one source of truth for
    # user + onboarding + invite token + welcome email.
    from app.routers.people import create_person
    from app.schemas.people import PersonCreate

    person_in = PersonCreate(
        email=email,
        name=(body.name or c.full_name),
        designation=(body.role_title or c.current_title),
        department=body.department,
        phone=c.primary_phone,
        profile_id=body.profile_id,
        manager_id=body.manager_id,
        hire_date=body.hire_date,
        role_title=(body.role_title or c.current_title),
        skip_onboarding=False,
        send_invite=body.send_invite,
    )
    person = create_person(person_in, db=db, current=current)

    c.status = "placed"
    db.commit()
    log_activity(db, entity_type="candidate", entity_id=c.id, action="hired",
                 actor_id=current["id"], payload={"user_id": person.id, "email": email})

    # Resolve the onboarding row just created for this user.
    from app.models.onboarding import Onboarding
    ob = (
        db.query(Onboarding)
        .filter(Onboarding.candidate_user_id == person.id,
                Onboarding.kind == "onboarding",
                Onboarding.deleted_at.is_(None))
        .first()
    )
    return CandidateHireResponse(user_id=person.id, onboarding_id=ob.id if ob else None)


@router.post("/{candidate_id}/reject", response_model=CandidateOut)
def reject_candidate(
    candidate_id: str,
    body: CandidateRejectRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(require("candidates", "edit")),
):
    """Reject a candidate: set status, optionally add to the talent pool, and
    optionally send a polite rejection email (best-effort)."""
    base = db.query(Candidate).filter(Candidate.id == candidate_id, Candidate.deleted_at.is_(None))
    base = filter_by_scope(
        base, db=db, user_id=current["id"],
        module="candidates", action="edit", owner_column=Candidate.owner_id,
    )
    c = base.first()
    if not c:
        raise HTTPException(status_code=404, detail="Candidate not found")

    c.status = "rejected"
    if body.add_to_talent_pool:
        c.talent_pool = True
    db.commit()
    db.refresh(c)

    log_activity(db, entity_type="candidate", entity_id=c.id, action="rejected",
                 actor_id=current["id"],
                 payload={"reason": body.reason, "talent_pool": c.talent_pool})

    if body.send_email and c.primary_email:
        from app.services.email_outbox import queue_email
        from app.services.email_templates import render_notification
        from app.services.unsubscribe import unsubscribe_url
        # Deliberately the plainest mail we send: no logo card, no badge, no
        # hero number. A branded marketing layout on a rejection reads as
        # corporate; a short signed note reads as human (Satish, 2026-08-29).
        # It still goes through render_notification so it inherits the mobile
        # rules, the text alternative and one-click unsubscribe.
        first_name = (c.full_name or "").strip().split(" ")[0] or None
        html, text = render_notification(
            audience="candidate",
            heading="Thank you for your time",
            recipient_name=first_name,
            lead=(
                "Thank you for taking the time to interview with us. After careful "
                "consideration, we won't be moving forward at this time.\n\n"
                "We were genuinely impressed, and we'd like to stay in touch for "
                "future roles. Wishing you the very best."
            ),
            preheader="An update on your application",
            sender_name=current.get("name"),
            sender_email=current.get("email"),
            unsubscribe_url=unsubscribe_url(c.primary_email),
        )
        try:
            queue_email(
                db, kind="candidate_rejection", to_email=c.primary_email,
                subject="Update on your application",
                html=html,
                text=text,
                audience="candidate",
                entity_type="candidate", entity_id=c.id,
                reply_to=current.get("email"), from_name=f"{current.get('name') or 'Acme Software'} · Acme Software",
            )
            db.commit()
        except Exception as e:
            log_activity(db, entity_type="candidate", entity_id=c.id, action="note",
                         actor_id=current["id"], payload={"rejection_email_failed": str(e)})

    return _to_out(c)
