from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified
from typing import List, Optional

from app.database import get_db
from app.auth.jwt import get_current_user, require_non_candidate
from app.auth.permissions import require, is_self_scoped
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.schemas.project import (
    ProjectCreate, ProjectUpdate, ProjectOut,
    ProjectMemberAdd, ProjectMemberOut,
)
from app.services.entity_settings import load_definitions
from app.schemas.custom_fields import (
    validate_custom_fields_payload, validate_partial_custom_fields,
)


router = APIRouter(prefix="/projects", tags=["Projects"])

ENTITY = "project"


def _to_out(p: Project) -> ProjectOut:
    return ProjectOut(
        id=p.id, code=p.code, name=p.name, description=p.description,
        client_company_id=p.client_company_id,
        resource_manager_id=p.resource_manager_id,
        status=p.status,
        start_date=p.start_date, end_date=p.end_date,
        billable=p.billable, default_hourly_rate=p.default_hourly_rate, color=p.color,
        custom_fields=p.custom_fields or {}, created_at=p.created_at, updated_at=p.updated_at,
    )


def _member_out(m: ProjectMember) -> ProjectMemberOut:
    return ProjectMemberOut(
        id=m.id, project_id=m.project_id, user_id=m.user_id, role=m.role,
        allocation_pct=m.allocation_pct, assigned_at=m.assigned_at, assigned_by_id=m.assigned_by_id,
    )


@router.get("", response_model=List[ProjectOut])
def list_projects(
    status: Optional[str] = None,
    member_user_id: Optional[str] = None,
    db: Session = Depends(get_db),
    current: dict = Depends(require("projects", "view")),
):
    q = db.query(Project).filter(Project.deleted_at.is_(None))
    if status:
        q = q.filter(Project.status == status)
    # Self-scoped callers only ever see projects they're a member of, whether or
    # not they pass member_user_id — an unfiltered list would expose every
    # project (and its billing rate) to anyone who can log time.
    if is_self_scoped(db, current["id"], "projects") and member_user_id != "me":
        member_user_id = current["id"]
    if member_user_id:
        target = current["id"] if member_user_id == "me" else member_user_id
        member_proj_ids = [m.project_id for m in db.query(ProjectMember).filter(ProjectMember.user_id == target).all()]
        if not member_proj_ids:
            return []
        q = q.filter(Project.id.in_(member_proj_ids))
    rows = q.order_by(Project.name).all()
    # Member counts in one grouped query — the list view shows them inline.
    counts: dict = {}
    if rows:
        from sqlalchemy import func as sa_func
        counts = dict(
            db.query(ProjectMember.project_id, sa_func.count(ProjectMember.id))
            .filter(ProjectMember.project_id.in_([p.id for p in rows]))
            .group_by(ProjectMember.project_id)
            .all()
        )
    out = []
    for p in rows:
        o = _to_out(p)
        o.member_count = int(counts.get(p.id, 0))
        out.append(o)
    return out


@router.post("", response_model=ProjectOut)
def create_project(
    data: ProjectCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("projects", "create")),
):
    if db.query(Project).filter(Project.code == data.code, Project.deleted_at.is_(None)).first():
        raise HTTPException(status_code=400, detail=f"Project code '{data.code}' already in use")
    defs = load_definitions(db, ENTITY)
    try:
        cf = validate_custom_fields_payload(defs, data.custom_fields or {}, enforce_required=True)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    payload = data.model_dump(exclude={"custom_fields"})
    p = Project(**payload, custom_fields=cf)
    db.add(p)
    db.commit()
    db.refresh(p)
    return _to_out(p)


@router.get("/{project_id}", response_model=ProjectOut)
def get_project(project_id: str, db: Session = Depends(get_db), _: dict = Depends(require("projects", "view"))):
    p = db.query(Project).filter(Project.id == project_id, Project.deleted_at.is_(None)).first()
    if not p:
        raise HTTPException(status_code=404, detail="Project not found")
    return _to_out(p)


@router.patch("/{project_id}", response_model=ProjectOut)
def update_project(
    project_id: str, data: ProjectUpdate,
    db: Session = Depends(get_db),
    _: dict = Depends(require("projects", "edit")),
):
    p = db.query(Project).filter(Project.id == project_id, Project.deleted_at.is_(None)).first()
    if not p:
        raise HTTPException(status_code=404, detail="Project not found")
    fields = data.model_dump(exclude_unset=True)
    cf_patch = fields.pop("custom_fields", None)
    for k, v in fields.items():
        setattr(p, k, v)
    if cf_patch is not None:
        defs = load_definitions(db, ENTITY)
        try:
            normalized = validate_partial_custom_fields(defs, cf_patch)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        existing = dict(p.custom_fields or {})
        for def_id, val in normalized.items():
            if val is None:
                existing.pop(def_id, None)
            else:
                existing[def_id] = val
        p.custom_fields = existing
        flag_modified(p, "custom_fields")
    db.commit()
    db.refresh(p)
    return _to_out(p)


@router.delete("/{project_id}")
def delete_project(project_id: str, db: Session = Depends(get_db), _: dict = Depends(require("projects", "delete"))):
    p = db.query(Project).filter(Project.id == project_id, Project.deleted_at.is_(None)).first()
    if not p:
        raise HTTPException(status_code=404, detail="Project not found")
    p.deleted_at = datetime.now(timezone.utc)
    p.status = "archived"
    db.commit()
    return {"ok": True}


# ── Members ────────────────────────────────────────────────────────────
@router.get("/{project_id}/members", response_model=List[ProjectMemberOut])
def list_members(project_id: str, db: Session = Depends(get_db), _: dict = Depends(require("projects", "view"))):
    rows = db.query(ProjectMember).filter(ProjectMember.project_id == project_id).all()
    return [_member_out(m) for m in rows]


@router.post("/{project_id}/members", response_model=ProjectMemberOut)
def add_member(
    project_id: str, data: ProjectMemberAdd,
    db: Session = Depends(get_db),
    current: dict = Depends(require("projects", "edit")),
):
    p = db.query(Project).filter(Project.id == project_id, Project.deleted_at.is_(None)).first()
    if not p:
        raise HTTPException(status_code=404, detail="Project not found")
    user = db.query(User).filter(User.id == data.user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    existing = db.query(ProjectMember).filter(
        ProjectMember.project_id == project_id, ProjectMember.user_id == data.user_id,
    ).first()
    if existing:
        existing.role = data.role
        existing.allocation_pct = data.allocation_pct
        db.commit()
        db.refresh(existing)
        return _member_out(existing)
    m = ProjectMember(
        project_id=project_id, user_id=data.user_id, role=data.role,
        allocation_pct=data.allocation_pct, assigned_by_id=current["id"],
    )
    db.add(m)
    db.commit()
    db.refresh(m)
    return _member_out(m)


@router.delete("/{project_id}/members/{user_id}")
def remove_member(
    project_id: str, user_id: str,
    db: Session = Depends(get_db),
    _: dict = Depends(require("projects", "edit")),
):
    m = db.query(ProjectMember).filter(
        ProjectMember.project_id == project_id, ProjectMember.user_id == user_id,
    ).first()
    if not m:
        raise HTTPException(status_code=404, detail="Membership not found")
    db.delete(m)
    db.commit()
    return {"ok": True}
