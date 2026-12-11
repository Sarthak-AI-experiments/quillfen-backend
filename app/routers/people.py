"""Unified People endpoints.

Background: today the app splits "user management" (admin/settings/users) and
"candidate onboarding" (admin/onboarding) across two screens with two separate
APIs. The data is largely the same — every candidate IS a User row already,
since onboarding.candidate_user_id FKs to users. This module consolidates the
read + write surface behind one router so the new /admin/people UI doesn't
have to juggle multiple endpoints.

Endpoints implemented in this slice:
  GET    /people                          list with filters
  GET    /people/{user_id}                full detail (masked identity)
  POST   /people                          unified invite — creates user +
                                          onboarding + identity + education
  PATCH  /people/{user_id}                partial edit
  POST   /people/{user_id}/stage          lifecycle transition
  PUT    /people/{user_id}/education/{slot}    upsert one education slot
  DELETE /people/{user_id}/education/{slot}    clear one education slot
  GET    /people/{user_id}/identity       audit-logged decrypt
                                          (admin-only; never via /people)

Old endpoints remain functional. Migration of clients off them is a UI
follow-up.
"""
from __future__ import annotations
from html import escape as _esc

import logging
import secrets
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import or_, func
from sqlalchemy.orm import Session

from app.auth.jwt import require_admin, require_non_candidate
from app.auth.password import hash_password
from app.auth.permissions import require
from app.config import get_settings
from app.database import get_db
from app.models.onboarding import Onboarding
from app.models.permission import Profile
from app.models.user import EDUCATION_SLOTS, EducationRecord, User
from app.schemas.people import (
    EducationIn,
    EducationOut,
    EducationSlot,
    PersonCreate,
    PersonList,
    PersonListItem,
    PersonOnboardingRef,
    PersonOut,
    PersonPatch,
    StageTransition,
)
from app.services import identity_crypto


log = logging.getLogger(__name__)
router = APIRouter(prefix="/people", tags=["People"])
settings = get_settings()


# ---------------------------------------------------------------------------
# Serialisation helpers
# ---------------------------------------------------------------------------


def _education_to_out(rec: EducationRecord) -> EducationOut:
    return EducationOut(
        id=rec.id,
        user_id=rec.user_id,
        slot=rec.slot,  # type: ignore[arg-type]
        institution=rec.institution,
        board_or_university=rec.board_or_university,
        degree=rec.degree,
        field_of_study=rec.field_of_study,
        start_year=rec.start_year,
        end_year=rec.end_year,
        grade=rec.grade,
        document_id=rec.document_id,
        created_at=rec.created_at,
        updated_at=rec.updated_at,
    )


def _person_to_out(
    db: Session, user: User, *, unmask: bool = False
) -> PersonOut:
    """Build the full PersonOut shape. `unmask` toggles full Aadhaar/PAN."""
    education_rows = (
        db.query(EducationRecord)
        .filter(EducationRecord.user_id == user.id)
        .all()
    )
    edu_map: dict[EducationSlot, Optional[EducationOut]] = {
        "ssc": None, "hsc": None, "ug": None, "pg": None,
    }
    for rec in education_rows:
        if rec.slot in edu_map:
            edu_map[rec.slot] = _education_to_out(rec)  # type: ignore[index]

    # Active project engagements (derived from project_members — read-only).
    from app.models.project import Project, ProjectMember
    current_projects = [
        name for (name,) in (
            db.query(Project.name)
            .join(ProjectMember, ProjectMember.project_id == Project.id)
            .filter(ProjectMember.user_id == user.id, Project.status == "active")
            .order_by(Project.name)
            .all()
        )
    ]

    return PersonOut(
        id=user.id,
        email=user.email,
        name=user.name,
        active=user.active,
        attendance_tracked=bool(user.attendance_tracked) if user.attendance_tracked is not None else True,
        lifecycle_stage=user.lifecycle_stage,  # type: ignore[arg-type]
        stage_changed_at=user.stage_changed_at,
        designation=user.designation,
        department=user.department,
        location=user.location,
        current_projects=current_projects,
        phone=user.phone,
        date_of_birth=user.date_of_birth,
        gender=user.gender,
        hire_date=user.hire_date,
        onboarding_completed_at=user.onboarding_completed_at,
        exit_date=user.exit_date,
        exit_reason=user.exit_reason,
        profile_id=user.profile_id,
        manager_id=user.manager_id,
        secondary_manager_id=user.secondary_manager_id,
        aadhaar=identity_crypto.render_aadhaar(user.aadhaar_enc, unmask=unmask),
        pan=identity_crypto.render_pan(user.pan_enc, unmask=unmask),
        aadhaar_present=bool(user.aadhaar_enc),
        pan_present=bool(user.pan_enc),
        education=edu_map,
        created_at=user.created_at,
        updated_at=user.updated_at,
    )


def _upsert_education(
    db: Session, user_id: str, slot: EducationSlot, payload: EducationIn
) -> EducationRecord:
    """Update or create the row for (user_id, slot). Per the unique index."""
    rec = (
        db.query(EducationRecord)
        .filter(
            EducationRecord.user_id == user_id, EducationRecord.slot == slot
        )
        .first()
    )
    if rec is None:
        rec = EducationRecord(user_id=user_id, slot=slot)
        db.add(rec)
    rec.institution = payload.institution
    rec.board_or_university = payload.board_or_university
    rec.degree = payload.degree
    rec.field_of_study = payload.field_of_study
    rec.start_year = payload.start_year
    rec.end_year = payload.end_year
    rec.grade = payload.grade
    rec.document_id = payload.document_id
    return rec


# ---------------------------------------------------------------------------
# GET /people — list
# ---------------------------------------------------------------------------


@router.get("", response_model=PersonList)
def list_people(
    q: Optional[str] = Query(None, description="Search name or email"),
    stage: Optional[str] = Query(
        None,
        description=(
            "Comma-separated lifecycle stages. Default omits 'rejected', "
            "'withdrawn', 'dropped' so the active workforce surfaces first."
        ),
    ),
    department: Optional[str] = Query(None),
    manager_id: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    _: dict = Depends(require_non_candidate),
):
    query = db.query(User)
    if q:
        like = f"%{q.lower()}%"
        query = query.filter(
            or_(User.name.ilike(like), User.email.ilike(like))
        )
    if stage:
        stages = [s.strip() for s in stage.split(",") if s.strip()]
        query = query.filter(User.lifecycle_stage.in_(stages))
    else:
        query = query.filter(
            User.lifecycle_stage.notin_(["rejected", "withdrawn", "dropped"])
        )
    if department:
        query = query.filter(User.department == department)
    if manager_id:
        query = query.filter(
            or_(
                User.manager_id == manager_id,
                User.secondary_manager_id == manager_id,
            )
        )

    total = query.count()
    rows = (
        query.order_by(User.name.asc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return PersonList(
        rows=[
            PersonListItem(
                id=u.id,
                email=u.email,
                name=u.name,
                active=u.active,
                lifecycle_stage=u.lifecycle_stage,  # type: ignore[arg-type]
                designation=u.designation,
                department=u.department,
                location=u.location,
                manager_id=u.manager_id,
                secondary_manager_id=u.secondary_manager_id,
                hire_date=u.hire_date,
                last_seen_at=u.last_seen_at,
            )
            for u in rows
        ],
        total=total,
    )


# ---------------------------------------------------------------------------
# GET /people/lookup?email=  — reuse existing onboarding data when adding a
# reportee. Declared before /{user_id} so "lookup" isn't captured as an id.
# ---------------------------------------------------------------------------


@router.get("/lookup", response_model=PersonOut)
def lookup_person(
    email: str = Query(..., description="Work email to look up an already-onboarded person"),
    db: Session = Depends(get_db),
    _: dict = Depends(require_non_candidate),
):
    """Return the full record of an existing person by email so the RM
    Add-Reportee flow can prefill from onboarding data (read-only) rather than
    re-creating the user. 404 when no such person exists (caller then creates)."""
    user = db.query(User).filter(func.lower(User.email) == email.strip().lower()).first()
    if not user:
        raise HTTPException(status_code=404, detail="No person with that email")
    return _person_to_out(db, user, unmask=False)


# ---------------------------------------------------------------------------
# GET /people/{id}
# ---------------------------------------------------------------------------


@router.get("/{user_id}", response_model=PersonOut)
def get_person(
    user_id: str,
    db: Session = Depends(get_db),
    _: dict = Depends(require_non_candidate),
):
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="not found")
    return _person_to_out(db, user, unmask=False)


# ---------------------------------------------------------------------------
# GET /people/{id}/identity — admin-only, audit-logged unmask
# ---------------------------------------------------------------------------


@router.get("/{user_id}/identity", response_model=PersonOut)
def reveal_identity(
    user_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require_admin),
):
    """Unmasked Aadhaar + PAN. Admin-only; logs the access for compliance.

    Use sparingly — the masked values on GET /people/{user_id} are enough for
    most HR workflows. This endpoint exists for legal/finance scenarios where
    the full ID is needed.
    """
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="not found")

    # Audit log. Best-effort; failure here shouldn't block the operation but
    # absence of logs would be a compliance red flag, so log loudly.
    try:
        from app.services.activity import log as log_activity

        log_activity(
            db,
            actor_id=current["id"],
            entity_type="user",
            entity_id=user.id,
            action="identity_revealed",
            payload={
                "had_aadhaar": bool(user.aadhaar_enc),
                "had_pan": bool(user.pan_enc),
            },
        )
        db.commit()
    except Exception as e:
        log.warning(
            "identity_revealed activity log failed for %s: %s", user.id, e
        )

    return _person_to_out(db, user, unmask=True)


# ---------------------------------------------------------------------------
# POST /people — unified invite
# ---------------------------------------------------------------------------


def _resolve_org(db: Session, department_id: Optional[str], designation_id: Optional[str]):
    """Predefined lists (2026-08-31): ids resolve to display text, written
    through to the legacy columns so every existing reader keeps working."""
    from app.models.org import Department, Designation

    dept = desig = None
    if department_id:
        dept = db.get(Department, department_id)
        if not dept or not dept.active:
            raise HTTPException(status_code=400, detail="Unknown or inactive department")
    if designation_id:
        desig = db.get(Designation, designation_id)
        if not desig or not desig.active:
            raise HTTPException(status_code=400, detail="Unknown or inactive designation")
    return dept, desig


@router.post("", response_model=PersonOut)
def create_person(
    data: PersonCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(require_admin),
):
    """Create a Person: user row + lifecycle + (optional) onboarding + identity
    + education. Replaces the old split of POST /onboarding/invite and POST
    /users for HR-driven new-hire flows."""
    email = data.email.lower()

    existing = db.query(User).filter(User.email == email).first()
    if existing:
        raise HTTPException(
            status_code=400,
            detail=f"A user with email {email} already exists",
        )

    # Encrypt aadhaar / PAN up-front so we don't half-create on validation
    # failure.
    try:
        aadhaar_enc = identity_crypto.encrypt_aadhaar(data.aadhaar)
        pan_enc = identity_crypto.encrypt_pan(data.pan)
    except identity_crypto.IdentityFormatError as e:
        raise HTTPException(status_code=400, detail=str(e))

    candidate_profile = (
        db.query(Profile)
        .filter(Profile.name == "Candidate", Profile.is_system.is_(True))
        .first()
    )
    cand_pid = candidate_profile.id if candidate_profile else None

    # If skip_onboarding, the user lands as 'active' directly. Otherwise the
    # default is 'onboarding' which surfaces the row on the onboarding pages.
    if data.skip_onboarding:
        lifecycle = "active"
        profile_id = data.profile_id  # whatever the admin selected
        password_hash = hash_password(secrets.token_urlsafe(32))
    else:
        lifecycle = "onboarding"
        profile_id = data.profile_id or cand_pid
        password_hash = hash_password(secrets.token_urlsafe(32))

    dept, desig = _resolve_org(db, data.department_id, data.designation_id)
    if not profile_id and desig is not None and desig.default_profile_id:
        # The designation picks the DEFAULT profile — pre-selected, never forced.
        profile_id = desig.default_profile_id

    user = User(
        email=email,
        name=data.name,
        password_hash=password_hash,
        profile_id=profile_id,
        manager_id=data.manager_id,
        secondary_manager_id=data.secondary_manager_id,
        gender=data.gender,
        hire_date=data.hire_date,
        active=True,
        lifecycle_stage=lifecycle,
        stage_changed_at=datetime.now(timezone.utc),
        designation=desig.name if desig else data.designation,
        department=dept.name if dept else data.department,
        department_id=dept.id if dept else None,
        designation_id=desig.id if desig else None,
        location=data.location,
        phone=data.phone,
        date_of_birth=data.date_of_birth,
        aadhaar_enc=aadhaar_enc,
        pan_enc=pan_enc,
    )
    db.add(user)
    db.flush()  # need user.id for downstream rows

    # Education slots
    for slot in EDUCATION_SLOTS:
        payload = getattr(data, slot, None)
        if payload is not None:
            _upsert_education(db, user.id, slot, payload)  # type: ignore[arg-type]

    # Project allocation at creation — the first timesheet must not be empty
    if data.project_ids:
        from app.services.project_allocation import allocate_projects
        allocate_projects(db, user.id, data.project_ids, current["id"])

    # Onboarding row + invite token (when not skipping)
    if not data.skip_onboarding:
        ob = Onboarding(
            candidate_user_id=user.id,
            hr_owner_id=current["id"],
            kind="onboarding",
            role_title=data.role_title or data.designation,
            department=data.department,
            start_date=data.hire_date,
            phone=data.phone,
            status="invited",
            invited_at=datetime.now(timezone.utc),
            custom_fields={},
        )
        db.add(ob)
        db.flush()

        # Reuse the existing onboarding helpers so step logs + invite tokens
        # work identically to the legacy invite flow.
        from app.services.onboarding import log_step, make_invite_token

        log_step(db, ob.id, "created", current["id"])
        log_step(db, ob.id, "invited", current["id"], note=f"Invite sent to {email}")
        tok = make_invite_token(db, user.id, ob.id)
        invite_link = f"{settings.frontend_url}/onboarding/accept?token={tok.token}"

        if data.send_invite:
            from app.services.email_outbox import queue_email
            from app.services.invite_emails import build_invite_email
            from app.services.onboarding import INVITE_TTL_DAYS

            subject, html, text = build_invite_email(
                kind="onboarding_invite", name=data.name, invite_link=invite_link,
                expires_days=INVITE_TTL_DAYS,
                inviter_name=current.get("name"), inviter_email=current.get("email"),
            )
            try:
                queue_email(
                    db, kind="onboarding_invite", to_email=email,
                    subject=subject, html=html, text=text,
                    user_id=user.id,
                    reply_to=current.get("email"), from_name=f"{current.get('name') or 'Acme Software'} · Acme Software",
                )
            except Exception as e:
                log_step(
                    db, ob.id, "edited", current["id"],
                    note=f"Invite email NOT queued: {e}. Share manually: {invite_link}",
                )

    db.commit()
    db.refresh(user)
    return _person_to_out(db, user, unmask=False)


# ---------------------------------------------------------------------------
# PATCH /people/{id}
# ---------------------------------------------------------------------------


@router.patch("/{user_id}", response_model=PersonOut)
def update_person(
    user_id: str,
    data: PersonPatch,
    db: Session = Depends(get_db),
    current: dict = Depends(require_admin),
):
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="not found")

    # Identity fields — re-encrypt if a value was provided. None means
    # leave-as-is; the caller must hit DELETE /people/{id}/identity to clear
    # (not implemented in this slice; out of scope).
    try:
        if data.aadhaar is not None:
            user.aadhaar_enc = identity_crypto.encrypt_aadhaar(data.aadhaar)
        if data.pan is not None:
            user.pan_enc = identity_crypto.encrypt_pan(data.pan)
    except identity_crypto.IdentityFormatError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if data.department_id is not None or data.designation_id is not None:
        dept, desig = _resolve_org(
            db,
            data.department_id or None,
            data.designation_id or None,
        )
        if data.department_id is not None:
            user.department_id = dept.id if dept else None
            user.department = dept.name if dept else None
        if data.designation_id is not None:
            user.designation_id = desig.id if desig else None
            user.designation = desig.name if desig else None

    for field in (
        "name", "designation", "department", "location", "phone",
        "date_of_birth", "gender", "hire_date", "profile_id", "manager_id",
        "secondary_manager_id", "exit_reason", "exit_date", "attendance_tracked",
    ):
        val = getattr(data, field)
        if val is not None:
            setattr(user, field, val)

    db.commit()
    db.refresh(user)
    return _person_to_out(db, user, unmask=False)


# ---------------------------------------------------------------------------
# POST /people/{id}/stage — lifecycle transition
# ---------------------------------------------------------------------------


@router.post("/{user_id}/stage", response_model=PersonOut)
def transition_stage(
    user_id: str,
    data: StageTransition,
    db: Session = Depends(get_db),
    current: dict = Depends(require_admin),
):
    """Move a person through their lifecycle. Most transitions are simple
    flag flips. Some carry side effects:

      - active   ← onboarding: marks onboarding_completed_at and assigns the
                                profile the admin chose (if not already set).
      - offboarding ← active : exit_date + exit_reason are required.
      - alumni   ← offboarding: revoke active flag, finalise exit_date.
    """
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="not found")

    target = data.to
    valid_transitions = {
        "candidate": {"onboarding", "rejected", "withdrawn"},
        "onboarding": {"active", "dropped", "withdrawn"},
        "active": {"offboarding", "terminated"},
        "offboarding": {"alumni"},
        # Terminal states cannot transition out.
        "alumni": set(),
        "rejected": set(),
        "withdrawn": set(),
        "dropped": set(),
        "terminated": set(),
    }
    cur = user.lifecycle_stage
    if target not in valid_transitions.get(cur, set()):
        raise HTTPException(
            status_code=400,
            detail=f"Cannot transition from {cur!r} to {target!r}",
        )

    now = datetime.now(timezone.utc)
    user.lifecycle_stage = target
    user.stage_changed_at = now

    if target == "active":
        user.onboarding_completed_at = now
    elif target == "offboarding":
        if not data.exit_date:
            raise HTTPException(
                status_code=400,
                detail="exit_date required when transitioning to offboarding",
            )
        user.exit_date = data.exit_date
        if data.exit_reason:
            user.exit_reason = data.exit_reason
        # Spin up the exit document checklist so "My Exit" / the person's
        # Documents tab has items to work through. Idempotent — skip if an
        # offboarding row already exists for this user.
        existing_off = (
            db.query(Onboarding)
            .filter(
                Onboarding.candidate_user_id == user.id,
                Onboarding.kind == "offboarding",
                Onboarding.deleted_at.is_(None),
            )
            .first()
        )
        if existing_off is None:
            from app.services.onboarding import log_step

            off = Onboarding(
                candidate_user_id=user.id,
                hr_owner_id=current["id"],
                kind="offboarding",
                last_working_day=data.exit_date,
                status="started",  # employee already exists; skip "invited"
                invited_at=now,
                started_at=now,
                custom_fields={},
            )
            db.add(off)
            db.flush()
            log_step(db, off.id, "created", current["id"], note="Offboarding initiated via stage change")
            log_step(db, off.id, "started", current["id"])
    elif target == "alumni":
        user.active = False
        if data.exit_date and not user.exit_date:
            user.exit_date = data.exit_date
    elif target in ("terminated", "dropped", "rejected", "withdrawn"):
        user.active = False
        if data.exit_date and not user.exit_date:
            user.exit_date = data.exit_date
        if data.exit_reason and not user.exit_reason:
            user.exit_reason = data.exit_reason

    # Persist the transition (and its free-text reason) in the audit trail so
    # the note the operator typed isn't silently dropped. Best-effort.
    try:
        from app.services.activity import log as log_activity

        log_activity(
            db,
            actor_id=current["id"],
            entity_type="user",
            entity_id=user.id,
            action="stage_changed",
            payload={
                "from": cur,
                "to": target,
                "reason": data.reason,
                "exit_date": str(data.exit_date) if data.exit_date else None,
                "exit_reason": data.exit_reason,
            },
        )
    except Exception as e:
        log.warning("stage_changed activity log failed for %s: %s", user.id, e)

    db.commit()
    db.refresh(user)
    return _person_to_out(db, user, unmask=False)


# ---------------------------------------------------------------------------
# Documents container
# ---------------------------------------------------------------------------


@router.post("/{user_id}/onboarding", response_model=PersonOnboardingRef)
def ensure_onboarding(
    user_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("onboarding", "create")),
):
    """Get-or-create this person's onboarding row — the per-person document
    container. Documents, KYC, signatures and BGV all hang off an onboarding
    row, and `onboardings_candidate_kind_uniq` guarantees exactly one per
    person. Pre-existing employees (created with skip_onboarding) have none, so
    their Documents tab has nowhere to store uploads. This lazily creates a
    bare row (no invite sent) so the same checklist UI works for everyone.

    Idempotent: returns the existing row if one is already present.
    """
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="not found")

    ob = (
        db.query(Onboarding)
        .filter(
            Onboarding.candidate_user_id == user_id,
            Onboarding.kind == "onboarding",
            Onboarding.deleted_at.is_(None),
        )
        .first()
    )
    created = False
    if ob is None:
        ob = Onboarding(
            candidate_user_id=user.id,
            hr_owner_id=current["id"],
            kind="onboarding",
            role_title=user.designation,
            department=user.department,
            # No invite: this is a document container for an existing person,
            # not a new-hire flow. Status stays at the default "invited" so the
            # existing checklist/list endpoints treat it uniformly.
            status="invited",
            custom_fields={},
        )
        db.add(ob)
        db.flush()
        # Audit the lazy creation so it's distinguishable from a real invite.
        from app.services.onboarding import log_step

        log_step(
            db, ob.id, "created", current["id"],
            note="Document tracking enabled (no invite sent)",
        )
        db.commit()
        created = True

    return PersonOnboardingRef(onboarding_id=ob.id, status=ob.status, created=created)


# ---------------------------------------------------------------------------
# Education sub-resource
# ---------------------------------------------------------------------------


@router.put("/{user_id}/education/{slot}", response_model=EducationOut)
def upsert_education(
    user_id: str,
    slot: str,
    payload: EducationIn,
    db: Session = Depends(get_db),
    current: dict = Depends(require_admin),
):
    if slot not in EDUCATION_SLOTS:
        raise HTTPException(
            status_code=400,
            detail=f"slot must be one of {EDUCATION_SLOTS!r}",
        )
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="user not found")
    rec = _upsert_education(db, user_id, slot, payload)  # type: ignore[arg-type]
    db.commit()
    db.refresh(rec)
    return _education_to_out(rec)


@router.delete("/{user_id}/education/{slot}")
def delete_education(
    user_id: str,
    slot: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require_admin),
):
    if slot not in EDUCATION_SLOTS:
        raise HTTPException(status_code=400, detail="invalid slot")
    rec = (
        db.query(EducationRecord)
        .filter(EducationRecord.user_id == user_id, EducationRecord.slot == slot)
        .first()
    )
    if not rec:
        return {"deleted": False}
    db.delete(rec)
    db.commit()
    return {"deleted": True}
