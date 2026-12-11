"""Project allocation at creation time (Satish 2026-09-18): a person is placed on their projects when the
record is created or the onboarding invite goes out, so the first login never shows an empty timesheet."""
from typing import Iterable

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.project import Project, ProjectMember


def allocate_projects(db: Session, user_id: str, project_ids: Iterable[str], by_id: str | None) -> int:
    ids = [p for p in dict.fromkeys(project_ids or []) if p]
    if not ids:
        return 0
    projects = {p.id: p for p in db.query(Project).filter(Project.id.in_(ids), Project.deleted_at.is_(None)).all()}
    missing = [p for p in ids if p not in projects]
    if missing:
        raise HTTPException(status_code=400, detail="Project not found")
    inactive = [projects[p].code for p in ids if projects[p].status != "active"]
    if inactive:
        raise HTTPException(status_code=400, detail=f"Project {inactive[0]} is not active")
    have = {m.project_id for m in db.query(ProjectMember.project_id).filter(ProjectMember.user_id == user_id, ProjectMember.project_id.in_(ids)).all()}
    n = 0
    for pid in ids:
        if pid in have:
            continue
        db.add(ProjectMember(project_id=pid, user_id=user_id, role="member", assigned_by_id=by_id)); n += 1
    return n
