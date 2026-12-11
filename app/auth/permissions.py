"""Effective-permission resolution and FastAPI dependency for module/action gating.

Effective permission for a user = profile permissions ∪ all assigned permission_sets,
keeping the most permissive scope per (module, action). Admin profile bypasses checks.
"""
from typing import Optional
from fastapi import Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.auth.jwt import get_current_user
from app.auth.permissions_registry import merge_scope, scope_rank
from app.models.permission import (
    Profile, ProfilePermission, PermissionSetPermission, UserPermissionSet,
)
from app.models.user import User
from app.config import get_settings


# Modules whose access is additionally restricted to a config allowlist of
# emails (module -> settings attribute). The allowlist wins over every
# profile, Administrator included: compensation data is need-to-know.
LOCKED_MODULES: dict[str, str] = {"offers": "offers_allowed_emails"}


def locked_modules_for(db: Session, user_id: str) -> set[str]:
    """Locked modules this user is NOT allow-listed for (empty when no allowlist is configured)."""
    out: set[str] = set()
    email = None
    for module, attr in LOCKED_MODULES.items():
        allow = {a.strip().lower() for a in (getattr(get_settings(), attr, "") or "").split(",") if a.strip()}
        if not allow:
            continue
        if email is None:
            user = db.query(User).filter(User.id == user_id).first()
            email = (user.email or "").lower() if user else ""
        if email not in allow:
            out.add(module)
    return out


PermissionMap = dict[str, dict[str, str]]  # module -> action -> scope


def get_effective_permissions(db: Session, user_id: str) -> PermissionMap:
    """Resolve a user's full (module, action) -> scope map. Returns {} if no profile."""
    user = db.query(User).filter(User.id == user_id).first()
    if not user or not user.profile_id:
        return {}

    out: PermissionMap = {}

    for row in db.query(ProfilePermission).filter(ProfilePermission.profile_id == user.profile_id).all():
        out.setdefault(row.module, {})[row.action] = row.scope

    set_ids = [r.set_id for r in db.query(UserPermissionSet).filter(UserPermissionSet.user_id == user_id).all()]
    if set_ids:
        for row in db.query(PermissionSetPermission).filter(PermissionSetPermission.set_id.in_(set_ids)).all():
            existing = out.setdefault(row.module, {}).get(row.action, "none")
            out[row.module][row.action] = merge_scope(existing, row.scope)

    return out


def get_profile_name(db: Session, user_id: str) -> Optional[str]:
    """Return the user's profile name, or None if unassigned. Used for narrow checks
    like 'is this a Candidate' that don't fit cleanly into the permissions matrix."""
    user = db.query(User).filter(User.id == user_id).first()
    if not user or not user.profile_id:
        return None
    profile = db.query(Profile).filter(Profile.id == user.profile_id).first()
    return profile.name if profile else None


def is_admin_profile(db: Session, user_id: str) -> bool:
    """Administrator system profile bypasses permission checks."""
    return get_profile_name(db, user_id) == "Administrator"


def is_candidate_profile(db: Session, user_id: str) -> bool:
    """Candidates only see the onboarding flow; other surfaces should redirect them."""
    return get_profile_name(db, user_id) == "Candidate"


def get_scope(db: Session, user_id: str, module: str, action: str) -> str:
    """Return effective scope for (module, action). 'all' for admin, 'none' if missing.
    Locked modules (see LOCKED_MODULES) return 'none' for anyone outside their allowlist."""
    if module in LOCKED_MODULES and module in locked_modules_for(db, user_id):
        return "none"
    if is_admin_profile(db, user_id):
        return "all"
    perms = get_effective_permissions(db, user_id)
    return perms.get(module, {}).get(action, "none")


def has_permission(db: Session, user_id: str, module: str, action: str, min_scope: str = "own") -> bool:
    """True if the user's effective scope for (module, action) is >= min_scope."""
    scope = get_scope(db, user_id, module, action)
    return scope_rank(scope) >= scope_rank(min_scope)


def require(module: str, action: str, min_scope: str = "own"):
    """FastAPI dependency. Raises 403 unless user has >= min_scope on (module, action)."""
    def _dep(
        user: dict = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> dict:
        if not has_permission(db, user["id"], module, action, min_scope):
            raise HTTPException(
                status_code=403,
                detail=f"Missing permission: {action} on {module}",
            )
        return user
    return _dep


def is_self_scoped(db: Session, user_id: str, module: str, action: str = "view") -> bool:
    """True when the caller may only reach their OWN records for (module, action).

    Use this instead of comparing profile names (e.g. `profile_name == "Member"`).
    A name check fails open for every custom or renamed profile — this reads the
    effective scope, so anything below 'team' is treated as self-only.
    """
    return scope_rank(get_scope(db, user_id, module, action)) < scope_rank("team")


def filter_by_scope(query, *, db: Session, user_id: str, module: str, action: str, owner_column):
    """Apply ownership filter to a SQLAlchemy query based on the user's scope.

    - all  → no filter
    - team → owner_id IN (user + direct reports)
    - own  → owner_id = user
    - none → impossible result (empty set)

    `owner_column` is the SQLAlchemy column representing record ownership (e.g. Task.assignee_id).
    """
    scope = get_scope(db, user_id, module, action)
    if scope == "all":
        return query
    if scope == "department":
        # Everyone in my department (me included). No department set →
        # degrade to team so the grant never silently widens.
        me = db.query(User).filter(User.id == user_id).first()
        if me is not None and me.department_id:
            dept_ids = [u.id for u in db.query(User.id).filter(
                User.department_id == me.department_id).all()]
            return query.filter(owner_column.in_(dept_ids or [user_id]))
        scope = "team"
    if scope == "team":
        from sqlalchemy import or_ as _or
        report_ids = [
            u.id for u in db.query(User.id).filter(
                _or(User.manager_id == user_id, User.secondary_manager_id == user_id)
            ).all()
        ]
        return query.filter(owner_column.in_([user_id, *report_ids]))
    if scope == "own":
        return query.filter(owner_column == user_id)
    # none — return an empty result set
    return query.filter(owner_column == None).filter(owner_column != None)  # noqa: E711
