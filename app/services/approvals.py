"""Approval gate shared by offers and HR letters.

Approvers come from OFFERS_APPROVERS (emails). When the list is empty the gate is off
and Generate works as before. An approver who generates directly approves implicitly.
"""
from datetime import datetime, timezone
from typing import Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.user import User
from app.services.notifications import notify


def approver_emails() -> set[str]:
    return {a.strip().lower() for a in (get_settings().offers_approvers or "").split(",") if a.strip()}


def enabled() -> bool:
    return bool(approver_emails())


def is_approver(current: dict) -> bool:
    return (current.get("email") or "").lower() in approver_emails()


def approver_users(db: Session) -> list[User]:
    emails = approver_emails()
    return db.query(User).filter(User.email.in_(list(emails)), User.active.is_(True)).all() if emails else []


def summary(db: Session) -> dict:
    return {"enabled": enabled(), "approvers": [u.name for u in approver_users(db)]}


def request(db: Session, row, current: dict, *, kind: str, title: str, link_path: str) -> None:
    """Draft → pending; tells the approvers."""
    if row.approval_status == "pending":
        return
    now = datetime.now(timezone.utc)
    row.approval_status = "pending"; row.approval_requested_at = now; row.approval_requested_by_id = current["id"]
    row.approved_by_id = None; row.approved_at = None; row.approval_note = None
    ids = [u.id for u in approver_users(db)]
    if ids:
        notify(db, user_ids=ids, actor_id=current["id"], kind=f"{kind}_approval_requested",
               title=f"Approval needed: {title}", body=f"Sent for approval by {current.get('name') or 'a colleague'}.",
               entity_type=kind, entity_id=row.id, also_email=True, email_link_path=link_path, include_actor=True)


def decide(db: Session, row, current: dict, decision: str, note: Optional[str], *, kind: str, title: str, link_path: str) -> None:
    if not is_approver(current):
        raise HTTPException(403, "Only an approver can do this")
    if decision not in ("approved", "rejected"):
        raise HTTPException(400, "decision must be approved or rejected")
    if decision == "rejected" and not (note or "").strip():
        raise HTTPException(400, "Say why, so the drafter can fix it")
    row.approval_status = decision; row.approved_by_id = current["id"]; row.approved_at = datetime.now(timezone.utc)
    row.approval_note = (note or "").strip() or None
    target = row.approval_requested_by_id or row.created_by_id
    if target and target != current["id"]:
        notify(db, user_ids=[target], actor_id=current["id"], kind=f"{kind}_approval_decided",
               title=f"{'Approved' if decision == 'approved' else 'Sent back'}: {title}",
               body=(f"{current.get('name') or 'The approver'} approved it — you can generate the letter." if decision == "approved"
                     else f"{current.get('name') or 'The approver'} sent it back: {row.approval_note}"),
               entity_type=kind, entity_id=row.id, also_email=True, email_link_path=link_path,
               email_note=row.approval_note if decision == "rejected" else None, email_note_label="Approver's note")


def gate_generate(db: Session, row, current: dict) -> None:
    """Raise unless approved; an approver generating approves on the spot."""
    if not enabled():
        return
    if row.approval_status == "approved":
        return
    if is_approver(current):
        row.approval_status = "approved"; row.approved_by_id = current["id"]; row.approved_at = datetime.now(timezone.utc)
        return
    raise HTTPException(409, "This needs approval before it can be generated — use Send for approval")


def reset_on_edit(row, current: dict) -> None:
    """An edit after approval needs a fresh approval, unless the approver made it."""
    if row.approval_status in ("approved", "pending", "rejected") and not is_approver(current):
        row.approval_status = None; row.approved_by_id = None; row.approved_at = None; row.approval_note = None
