"""Global search across leads, companies, candidates, tasks, cadences, messages.

Uses Postgres ILIKE on indexed columns. At ~100k rows per entity this stays
under ~100 ms. If needed later we can swap to tsvector — same shape of result.

Each entity is filtered by the caller's effective scope on the corresponding
module so a recruiter with `view=own` never sees another recruiter's records
through the global search bar.
"""
from typing import List, Optional
from sqlalchemy import or_, func
from sqlalchemy.orm import Session

from app.auth.permissions import filter_by_scope, is_admin_profile
from app.models.lead import Lead
from app.models.company import Company
from app.models.candidate import Candidate
from app.models.task import Task
from app.models.cadence import Cadence
from app.models.message import Message


def _ilike(col, q: str):
    return col.ilike(f"%{q}%")


def search(
    db: Session,
    *,
    q: str,
    user_id: str,
    limit_per_kind: int = 8,
    kinds: Optional[List[str]] = None,
) -> dict:
    q = (q or "").strip()
    if not q:
        return {"q": q, "results": []}

    wanted = set(kinds or ["lead", "company", "candidate", "task", "cadence", "message"])
    out: list[dict] = []
    admin = is_admin_profile(db, user_id)

    if "lead" in wanted:
        base = (
            db.query(Lead)
            .filter(
                Lead.deleted_at.is_(None),
                or_(
                    _ilike(Lead.full_name, q),
                    _ilike(Lead.primary_email, q),
                    _ilike(Lead.primary_phone, q),
                ),
            )
        )
        base = filter_by_scope(
            base, db=db, user_id=user_id,
            module="leads", action="view", owner_column=Lead.owner_id,
        )
        rows = base.order_by(Lead.created_at.desc()).limit(limit_per_kind).all()
        for r in rows:
            out.append({
                "kind": "lead",
                "id": r.id,
                "title": r.full_name,
                "subtitle": r.primary_email or r.primary_phone or "",
                "extra": r.status,
            })

    if "company" in wanted:
        base = (
            db.query(Company)
            .filter(
                Company.deleted_at.is_(None),
                or_(
                    _ilike(Company.name, q),
                    _ilike(Company.primary_email, q),
                    _ilike(Company.website, q),
                ),
            )
        )
        base = filter_by_scope(
            base, db=db, user_id=user_id,
            module="companies", action="view", owner_column=Company.owner_id,
        )
        rows = base.order_by(Company.created_at.desc()).limit(limit_per_kind).all()
        for r in rows:
            out.append({
                "kind": "company",
                "id": r.id,
                "title": r.name,
                "subtitle": r.website or r.primary_email or "",
                "extra": r.company_type,
            })

    if "candidate" in wanted:
        base = (
            db.query(Candidate)
            .filter(
                Candidate.deleted_at.is_(None),
                or_(
                    _ilike(Candidate.full_name, q),
                    _ilike(Candidate.primary_email, q),
                    _ilike(Candidate.current_company, q),
                    _ilike(Candidate.current_title, q),
                ),
            )
        )
        base = filter_by_scope(
            base, db=db, user_id=user_id,
            module="candidates", action="view", owner_column=Candidate.owner_id,
        )
        rows = base.order_by(Candidate.created_at.desc()).limit(limit_per_kind).all()
        for r in rows:
            sub = " · ".join([s for s in (r.current_title, r.current_company) if s])
            out.append({
                "kind": "candidate",
                "id": r.id,
                "title": r.full_name,
                "subtitle": sub or (r.primary_email or ""),
                "extra": r.status,
            })

    if "task" in wanted:
        base = (
            db.query(Task)
            .filter(
                Task.deleted_at.is_(None),
                or_(_ilike(Task.title, q), _ilike(Task.description, q)),
            )
        )
        base = filter_by_scope(
            base, db=db, user_id=user_id,
            module="tasks", action="view", owner_column=Task.assignee_id,
        )
        rows = base.order_by(Task.created_at.desc()).limit(limit_per_kind).all()
        for r in rows:
            out.append({
                "kind": "task",
                "id": r.id,
                "title": r.title,
                "subtitle": (r.description or "")[:120],
                "extra": r.status,
            })

    if "cadence" in wanted:
        # Cadence ownership isn't modeled today; until it is, only admins can
        # search cadences globally. Non-admins still reach them via list APIs.
        if admin:
            rows = (
                db.query(Cadence)
                .filter(
                    Cadence.deleted_at.is_(None),
                    or_(_ilike(Cadence.name, q), _ilike(Cadence.description, q)),
                )
                .order_by(Cadence.created_at.desc())
                .limit(limit_per_kind)
                .all()
            )
        else:
            rows = []
        for r in rows:
            out.append({
                "kind": "cadence",
                "id": r.id,
                "title": r.name,
                "subtitle": (r.description or "")[:120],
                "extra": r.status,
            })

    if "message" in wanted:
        # Messages have no scope/ownership wired into the registry. Until they
        # do, admins are the only callers who get them in global search.
        if admin:
            rows = (
                db.query(Message)
                .filter(or_(
                    _ilike(Message.subject, q),
                    _ilike(Message.snippet, q),
                    _ilike(Message.from_address, q),
                ))
                .order_by(Message.created_at.desc())
                .limit(limit_per_kind)
                .all()
            )
        else:
            rows = []
        for r in rows:
            out.append({
                "kind": "message",
                "id": r.id,
                "title": r.subject or "(no subject)",
                "subtitle": f"{r.direction} · {r.from_address or ''}",
                "extra": r.entity_type or "",
                # Messages aren't directly openable via a drawer — caller jumps to
                # the linked entity if entity_type/entity_id are present.
                "entity_type": r.entity_type,
                "entity_id": r.entity_id,
            })

    return {"q": q, "results": out}
