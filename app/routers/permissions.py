"""Permissions: profiles, permission sets, and the /me bootstrap endpoint."""
from typing import List
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.auth.jwt import get_current_user, require_admin
from app.auth.permissions import (
    get_effective_permissions, is_admin_profile, locked_modules_for,
)
from app.auth.permissions_registry import MODULES, ACTIONS, SCOPES
from app.models.permission import (
    Profile, ProfilePermission,
    PermissionSet, PermissionSetPermission, UserPermissionSet,
)
from app.models.user import User
from app.schemas.permission import (
    PermissionEntry, ProfileOut, ProfileCreate, ProfileUpdate,
    PermissionSetOut, PermissionSetCreate, PermissionSetUpdate,
    MePermissionsOut, AssignPermissionSetsRequest, AssignProfileRequest,
)


router = APIRouter(prefix="/permissions", tags=["Permissions"])


# ---------- helpers ----------

def _validate_entries(entries: list[PermissionEntry]):
    for e in entries:
        if e.module not in MODULES:
            raise HTTPException(status_code=400, detail=f"Unknown module: {e.module}")
        if e.action not in ACTIONS:
            raise HTTPException(status_code=400, detail=f"Unknown action: {e.action}")
        if e.scope not in SCOPES:
            raise HTTPException(status_code=400, detail=f"Unknown scope: {e.scope}")


def _profile_to_out(db: Session, profile: Profile) -> ProfileOut:
    perms = db.query(ProfilePermission).filter(ProfilePermission.profile_id == profile.id).all()
    holders = [n for (n,) in db.query(User.name).filter(
        User.profile_id == profile.id, User.active.is_(True)).order_by(User.name).all()]
    return ProfileOut(
        id=profile.id,
        name=profile.name,
        description=profile.description,
        is_system=profile.is_system,
        permissions=[PermissionEntry(module=p.module, action=p.action, scope=p.scope) for p in perms],
        member_names=holders,
        members=len(holders),
    )


def _set_to_out(db: Session, ps: PermissionSet) -> PermissionSetOut:
    perms = db.query(PermissionSetPermission).filter(PermissionSetPermission.set_id == ps.id).all()
    return PermissionSetOut(
        id=ps.id,
        name=ps.name,
        description=ps.description,
        permissions=[PermissionEntry(module=p.module, action=p.action, scope=p.scope) for p in perms],
    )


# ---------- /permissions/me ----------

@router.get("/me", response_model=MePermissionsOut)
def get_my_permissions(
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    user = db.query(User).filter(User.id == current["id"]).first()
    profile_out = None
    if user and user.profile_id:
        profile = db.query(Profile).filter(Profile.id == user.profile_id).first()
        if profile:
            profile_out = _profile_to_out(db, profile)

    set_ids = [r.set_id for r in db.query(UserPermissionSet).filter(UserPermissionSet.user_id == current["id"]).all()]
    sets = db.query(PermissionSet).filter(PermissionSet.id.in_(set_ids)).all() if set_ids else []

    admin = is_admin_profile(db, current["id"])
    if admin:
        # Synthesize a fully-permissive matrix for the FE
        effective = {m: {a: "all" for a in ACTIONS} for m in MODULES}
    else:
        effective = get_effective_permissions(db, current["id"])

    locked = locked_modules_for(db, current["id"])
    for m in locked:
        effective[m] = {a: "none" for a in ACTIONS}

    return MePermissionsOut(
        is_admin=admin,
        locked_modules=sorted(locked),
        profile=profile_out,
        permission_sets=[_set_to_out(db, s) for s in sets],
        effective=effective,
    )


# ---------- profiles ----------

@router.get("/profiles", response_model=List[ProfileOut])
def list_profiles(db: Session = Depends(get_db), _: dict = Depends(require_admin)):
    profiles = db.query(Profile).order_by(Profile.is_system.desc(), Profile.name.asc()).all()
    return [_profile_to_out(db, p) for p in profiles]


@router.get("/profiles/{profile_id}", response_model=ProfileOut)
def get_profile(profile_id: str, db: Session = Depends(get_db), _: dict = Depends(require_admin)):
    p = db.query(Profile).filter(Profile.id == profile_id).first()
    if not p:
        raise HTTPException(status_code=404, detail="Profile not found")
    return _profile_to_out(db, p)


@router.post("/profiles", response_model=ProfileOut)
def create_profile(data: ProfileCreate, db: Session = Depends(get_db), _: dict = Depends(require_admin)):
    if db.query(Profile).filter(Profile.name == data.name).first():
        raise HTTPException(status_code=400, detail="Profile name already in use")
    _validate_entries(data.permissions)

    profile = Profile(name=data.name, description=data.description, is_system=False)
    db.add(profile)
    db.flush()
    for e in data.permissions:
        db.add(ProfilePermission(profile_id=profile.id, module=e.module, action=e.action, scope=e.scope))
    db.commit()
    return _profile_to_out(db, profile)


@router.put("/profiles/{profile_id}", response_model=ProfileOut)
def update_profile(
    profile_id: str,
    data: ProfileUpdate,
    db: Session = Depends(get_db),
    _: dict = Depends(require_admin),
):
    profile = db.query(Profile).filter(Profile.id == profile_id).first()
    if not profile:
        raise HTTPException(status_code=404, detail="Profile not found")

    if data.name is not None:
        if profile.is_system:
            raise HTTPException(status_code=400, detail="Cannot rename a system profile")
        if db.query(Profile).filter(Profile.name == data.name, Profile.id != profile_id).first():
            raise HTTPException(status_code=400, detail="Profile name already in use")
        profile.name = data.name
    if data.description is not None:
        profile.description = data.description

    if data.permissions is not None:
        if profile.is_system and profile.name == "Administrator":
            raise HTTPException(status_code=400, detail="Administrator profile is locked")
        _validate_entries(data.permissions)
        db.query(ProfilePermission).filter(ProfilePermission.profile_id == profile.id).delete()
        db.flush()
        for e in data.permissions:
            db.add(ProfilePermission(profile_id=profile.id, module=e.module, action=e.action, scope=e.scope))

    db.commit()
    return _profile_to_out(db, profile)


@router.delete("/profiles/{profile_id}")
def delete_profile(profile_id: str, db: Session = Depends(get_db), _: dict = Depends(require_admin)):
    profile = db.query(Profile).filter(Profile.id == profile_id).first()
    if not profile:
        raise HTTPException(status_code=404, detail="Profile not found")
    if profile.is_system:
        raise HTTPException(status_code=400, detail="Cannot delete a system profile")
    in_use = db.query(User).filter(User.profile_id == profile_id).count()
    if in_use:
        raise HTTPException(status_code=400, detail=f"Profile is assigned to {in_use} user(s)")
    db.delete(profile)
    db.commit()
    return {"ok": True}


# ---------- permission sets ----------

@router.get("/sets", response_model=List[PermissionSetOut])
def list_permission_sets(db: Session = Depends(get_db), _: dict = Depends(require_admin)):
    sets = db.query(PermissionSet).order_by(PermissionSet.name.asc()).all()
    return [_set_to_out(db, s) for s in sets]


@router.post("/sets", response_model=PermissionSetOut)
def create_permission_set(
    data: PermissionSetCreate, db: Session = Depends(get_db), _: dict = Depends(require_admin),
):
    if db.query(PermissionSet).filter(PermissionSet.name == data.name).first():
        raise HTTPException(status_code=400, detail="Set name already in use")
    _validate_entries(data.permissions)
    ps = PermissionSet(name=data.name, description=data.description)
    db.add(ps)
    db.flush()
    for e in data.permissions:
        db.add(PermissionSetPermission(set_id=ps.id, module=e.module, action=e.action, scope=e.scope))
    db.commit()
    return _set_to_out(db, ps)


@router.put("/sets/{set_id}", response_model=PermissionSetOut)
def update_permission_set(
    set_id: str, data: PermissionSetUpdate,
    db: Session = Depends(get_db), _: dict = Depends(require_admin),
):
    ps = db.query(PermissionSet).filter(PermissionSet.id == set_id).first()
    if not ps:
        raise HTTPException(status_code=404, detail="Permission set not found")
    if data.name is not None:
        if db.query(PermissionSet).filter(PermissionSet.name == data.name, PermissionSet.id != set_id).first():
            raise HTTPException(status_code=400, detail="Set name already in use")
        ps.name = data.name
    if data.description is not None:
        ps.description = data.description
    if data.permissions is not None:
        _validate_entries(data.permissions)
        db.query(PermissionSetPermission).filter(PermissionSetPermission.set_id == ps.id).delete()
        db.flush()
        for e in data.permissions:
            db.add(PermissionSetPermission(set_id=ps.id, module=e.module, action=e.action, scope=e.scope))
    db.commit()
    return _set_to_out(db, ps)


@router.delete("/sets/{set_id}")
def delete_permission_set(set_id: str, db: Session = Depends(get_db), _: dict = Depends(require_admin)):
    ps = db.query(PermissionSet).filter(PermissionSet.id == set_id).first()
    if not ps:
        raise HTTPException(status_code=404, detail="Permission set not found")
    db.delete(ps)
    db.commit()
    return {"ok": True}


# ---------- assigning to users ----------

@router.put("/users/{user_id}/profile")
def assign_profile(
    user_id: str, data: AssignProfileRequest,
    db: Session = Depends(get_db), _: dict = Depends(require_admin),
):
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if data.profile_id:
        profile = db.query(Profile).filter(Profile.id == data.profile_id).first()
        if not profile:
            raise HTTPException(status_code=404, detail="Profile not found")
    user.profile_id = data.profile_id
    db.commit()
    return {"ok": True, "profile_id": data.profile_id}


@router.get("/users/{user_id}/sets")
def get_user_sets(
    user_id: str, db: Session = Depends(get_db), _: dict = Depends(require_admin),
):
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    rows = db.query(UserPermissionSet).filter(UserPermissionSet.user_id == user_id).all()
    return {"set_ids": [r.set_id for r in rows]}


@router.put("/users/{user_id}/sets")
def assign_permission_sets(
    user_id: str, data: AssignPermissionSetsRequest,
    db: Session = Depends(get_db), _: dict = Depends(require_admin),
):
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    if data.set_ids:
        existing = {s.id for s in db.query(PermissionSet).filter(PermissionSet.id.in_(data.set_ids)).all()}
        missing = set(data.set_ids) - existing
        if missing:
            raise HTTPException(status_code=400, detail=f"Unknown set ids: {sorted(missing)}")

    db.query(UserPermissionSet).filter(UserPermissionSet.user_id == user_id).delete()
    db.flush()
    for sid in data.set_ids:
        db.add(UserPermissionSet(user_id=user_id, set_id=sid))
    db.commit()
    return {"ok": True, "set_ids": data.set_ids}


# ---------- registry endpoint (so the FE knows what to render) ----------

@router.get("/registry")
def get_registry(_: dict = Depends(require_admin)):
    """Return the modules/actions/scopes the FE matrix editor should render."""
    return {"modules": list(MODULES), "actions": list(ACTIONS), "scopes": list(SCOPES)}
