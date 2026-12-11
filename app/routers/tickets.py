from datetime import datetime, timezone
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from sqlalchemy import or_, func

from app.database import get_db
from app.auth.jwt import get_current_user
from app.models.user import User
from app.models.ticket import Ticket, TicketComment
from app.schemas.ticket import (
    Attachment, TicketCreate, TicketUpdate, TicketClose, TicketCommentCreate,
    TicketOut, TicketDetailOut, TicketCommentOut,
    TicketListOut, TicketRoutingConfigOut, TicketRoutingConfigUpdate, CategoryRoute,
)
from app.services.tickets import (
    next_ticket_code, resolve_category_route,
    notify_ticket_created, notify_ticket_closed,
    get_routing_config, set_routing_config,
)


router = APIRouter(prefix="/tickets", tags=["Tickets"])


# ─── Helpers ─────────────────────────────────────────────────────────────
def _user_name(db: Session, user_id: Optional[str]) -> Optional[str]:
    if not user_id:
        return None
    return db.query(User.name).filter(User.id == user_id).scalar()


def _to_out(db: Session, t: Ticket) -> TicketOut:
    return TicketOut(
        id=t.id, ticket_code=t.ticket_code,
        created_by_id=t.created_by_id, created_by_name=_user_name(db, t.created_by_id),
        assignee_id=t.assignee_id, assignee_name=_user_name(db, t.assignee_id),
        reporting_manager_id=t.reporting_manager_id,
        reporting_manager_name=_user_name(db, t.reporting_manager_id),
        department=t.department, category=t.category, priority=t.priority, status=t.status,
        subject=t.subject, description=t.description,
        attachments=[Attachment(**a) for a in (t.attachments or [])],
        closure_remarks=t.closure_remarks, closed_by_id=t.closed_by_id, closed_at=t.closed_at,
        created_at=t.created_at, updated_at=t.updated_at,
    )


def _to_comment_out(db: Session, c: TicketComment) -> TicketCommentOut:
    return TicketCommentOut(
        id=c.id, ticket_id=c.ticket_id,
        author_id=c.author_id, author_name=_user_name(db, c.author_id),
        kind=c.kind, body=c.body, meta=c.meta or {}, created_at=c.created_at,
    )


def _can_modify(t: Ticket, current: dict) -> bool:
    return current["is_admin"] or current["id"] in (t.created_by_id, t.assignee_id)


def _log(db: Session, ticket_id: str, *, author_id: Optional[str], kind: str,
         body: Optional[str] = None, meta: Optional[dict] = None) -> None:
    db.add(TicketComment(
        ticket_id=ticket_id, author_id=author_id, kind=kind, body=body, meta=meta or {},
    ))


# ─── Create ──────────────────────────────────────────────────────────────
@router.post("", response_model=TicketOut)
def create_ticket(
    data: TicketCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    creator = db.query(User).filter(User.id == current["id"]).first()
    if not creator:
        raise HTTPException(status_code=404, detail="User not found")

    handler_id, _ = resolve_category_route(db, data.category)

    ticket = Ticket(
        ticket_code=next_ticket_code(db),
        created_by_id=creator.id,
        assignee_id=handler_id,
        reporting_manager_id=creator.manager_id,
        department=data.department,
        category=data.category,
        priority=data.priority,
        status="open",
        subject=data.subject,
        description=data.description,
        attachments=[a.model_dump() for a in data.attachments],
    )
    db.add(ticket)
    db.flush()  # need ticket.id for the comment row

    _log(db, ticket.id, author_id=creator.id, kind="status_change",
         body="Ticket opened", meta={"to": "open"})
    if handler_id:
        _log(db, ticket.id, author_id=None, kind="assignment",
             body=None, meta={"assignee_id": handler_id, "auto": True})

    db.commit()
    db.refresh(ticket)

    notify_ticket_created(db, ticket, creator)
    return _to_out(db, ticket)


# ─── List ────────────────────────────────────────────────────────────────
@router.get("", response_model=TicketListOut)
def list_tickets(
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
    status: Optional[str] = Query(None),
    category: Optional[str] = Query(None),
    priority: Optional[str] = Query(None),
    assignee_id: Optional[str] = Query(None),
    mine_only: bool = Query(False),
    assigned_to_me: bool = Query(False),
    search: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=200),
):
    q = db.query(Ticket).filter(Ticket.deleted_at.is_(None))

    # Non-admins only see tickets they raised or are assigned to handle.
    if not current["is_admin"]:
        q = q.filter(or_(
            Ticket.created_by_id == current["id"],
            Ticket.assignee_id == current["id"],
        ))

    if status:
        q = q.filter(Ticket.status == status)
    if category:
        q = q.filter(Ticket.category == category)
    if priority:
        q = q.filter(Ticket.priority == priority)
    if assignee_id:
        q = q.filter(Ticket.assignee_id == assignee_id)
    if mine_only:
        q = q.filter(Ticket.created_by_id == current["id"])
    if assigned_to_me:
        q = q.filter(Ticket.assignee_id == current["id"])
    if search:
        like = f"%{search.strip()}%"
        q = q.filter(or_(
            Ticket.ticket_code.ilike(like),
            Ticket.subject.ilike(like),
            Ticket.description.ilike(like),
        ))

    total = q.with_entities(func.count(Ticket.id)).scalar() or 0
    rows = (q.order_by(Ticket.created_at.desc())
              .offset((page - 1) * page_size)
              .limit(page_size)
              .all())
    return TicketListOut(
        items=[_to_out(db, t) for t in rows],
        total=total, page=page, page_size=page_size,
    )


# ─── Detail ──────────────────────────────────────────────────────────────
@router.get("/{ticket_id}", response_model=TicketDetailOut)
def get_ticket(
    ticket_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    t = db.query(Ticket).filter(Ticket.id == ticket_id, Ticket.deleted_at.is_(None)).first()
    if not t:
        raise HTTPException(status_code=404, detail="Ticket not found")
    if not current["is_admin"] and current["id"] not in (t.created_by_id, t.assignee_id):
        raise HTTPException(status_code=403, detail="Not allowed")

    base = _to_out(db, t)
    comments = (db.query(TicketComment)
                  .filter(TicketComment.ticket_id == t.id)
                  .order_by(TicketComment.created_at.asc())
                  .all())
    return TicketDetailOut(
        **base.model_dump(),
        comments=[_to_comment_out(db, c) for c in comments],
    )


# ─── Update (priority / assignee / department) ───────────────────────────
@router.patch("/{ticket_id}", response_model=TicketOut)
def update_ticket(
    ticket_id: str,
    data: TicketUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    t = db.query(Ticket).filter(Ticket.id == ticket_id, Ticket.deleted_at.is_(None)).first()
    if not t:
        raise HTTPException(status_code=404, detail="Ticket not found")
    if not _can_modify(t, current):
        raise HTTPException(status_code=403, detail="Not allowed")
    if t.status == "closed":
        raise HTTPException(status_code=400, detail="Ticket is closed")

    if data.priority is not None and data.priority != t.priority:
        old = t.priority
        t.priority = data.priority
        _log(db, t.id, author_id=current["id"], kind="priority_change",
             body=f"Priority changed from {old} to {t.priority}",
             meta={"from": old, "to": t.priority})

    if data.assignee_id is not None and data.assignee_id != t.assignee_id:
        # Verify assignee exists when set (allow None to unassign).
        if data.assignee_id:
            exists = db.query(User.id).filter(User.id == data.assignee_id).scalar()
            if not exists:
                raise HTTPException(status_code=400, detail="Assignee user not found")
        old = t.assignee_id
        t.assignee_id = data.assignee_id
        _log(db, t.id, author_id=current["id"], kind="assignment",
             body=None, meta={"from": old, "to": t.assignee_id})

    if data.department is not None:
        t.department = data.department

    db.commit()
    db.refresh(t)
    return _to_out(db, t)


# ─── Comment ─────────────────────────────────────────────────────────────
@router.post("/{ticket_id}/comments", response_model=TicketCommentOut)
def add_comment(
    ticket_id: str,
    data: TicketCommentCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    t = db.query(Ticket).filter(Ticket.id == ticket_id, Ticket.deleted_at.is_(None)).first()
    if not t:
        raise HTTPException(status_code=404, detail="Ticket not found")
    if not _can_modify(t, current):
        raise HTTPException(status_code=403, detail="Not allowed")

    c = TicketComment(
        ticket_id=t.id, author_id=current["id"], kind="comment", body=data.body,
    )
    db.add(c)
    db.commit()
    db.refresh(c)
    return _to_comment_out(db, c)


# ─── Close ───────────────────────────────────────────────────────────────
@router.post("/{ticket_id}/close", response_model=TicketOut)
def close_ticket(
    ticket_id: str,
    data: TicketClose,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    t = db.query(Ticket).filter(Ticket.id == ticket_id, Ticket.deleted_at.is_(None)).first()
    if not t:
        raise HTTPException(status_code=404, detail="Ticket not found")
    if not _can_modify(t, current):
        raise HTTPException(status_code=403, detail="Not allowed")
    if t.status == "closed":
        raise HTTPException(status_code=400, detail="Ticket already closed")

    t.status = "closed"
    t.closure_remarks = data.closure_remarks
    t.closed_by_id = current["id"]
    t.closed_at = datetime.now(timezone.utc)
    _log(db, t.id, author_id=current["id"], kind="closure",
         body=data.closure_remarks, meta={"to": "closed"})
    db.commit()
    db.refresh(t)

    creator = db.query(User).filter(User.id == t.created_by_id).first() if t.created_by_id else None
    closer = db.query(User).filter(User.id == current["id"]).first()
    notify_ticket_closed(db, t, creator, closer)
    return _to_out(db, t)


# ─── Reopen ──────────────────────────────────────────────────────────────
@router.post("/{ticket_id}/reopen", response_model=TicketOut)
def reopen_ticket(
    ticket_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    t = db.query(Ticket).filter(Ticket.id == ticket_id, Ticket.deleted_at.is_(None)).first()
    if not t:
        raise HTTPException(status_code=404, detail="Ticket not found")
    if not (current["is_admin"] or current["id"] == t.assignee_id):
        raise HTTPException(status_code=403, detail="Not allowed")
    if t.status != "closed":
        raise HTTPException(status_code=400, detail="Ticket is not closed")

    t.status = "open"
    t.closed_at = None
    t.closed_by_id = None
    t.closure_remarks = None
    _log(db, t.id, author_id=current["id"], kind="status_change",
         body="Ticket reopened", meta={"to": "open"})
    db.commit()
    db.refresh(t)
    return _to_out(db, t)


# ─── Routing config (admin) ──────────────────────────────────────────────
@router.get("/routing/config", response_model=TicketRoutingConfigOut)
def get_routing(
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    if not current["is_admin"]:
        raise HTTPException(status_code=403, detail="Admin only")
    cfg = get_routing_config(db)
    cats_raw = cfg.get("categories") or {}
    cats = {k: CategoryRoute(**(v or {})) for k, v in cats_raw.items()}
    return TicketRoutingConfigOut(
        categories=cats,
        management_recipients=list(cfg.get("management_recipients") or []),
    )


@router.put("/routing/config", response_model=TicketRoutingConfigOut)
def update_routing(
    data: TicketRoutingConfigUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    if not current["is_admin"]:
        raise HTTPException(status_code=403, detail="Admin only")
    cfg = get_routing_config(db)
    if data.categories is not None:
        cfg["categories"] = {k: v.model_dump() for k, v in data.categories.items()}
    if data.management_recipients is not None:
        cfg["management_recipients"] = list(data.management_recipients)
    saved = set_routing_config(db, cfg)
    cats_raw = saved.get("categories") or {}
    return TicketRoutingConfigOut(
        categories={k: CategoryRoute(**(v or {})) for k, v in cats_raw.items()},
        management_recipients=list(saved.get("management_recipients") or []),
    )
