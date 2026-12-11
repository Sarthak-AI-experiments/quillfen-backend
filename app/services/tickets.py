"""Ticket helpers: code generation, category routing, and email notifications.

Routing lives in the singleton `ticket_routing_config` row. The shape is:

  {
    "categories": {
      "<category>": {"handler_user_id": "...", "recipients": [...]}
    },
    "management_recipients": [...]
  }

If a category is unconfigured, the ticket is created unassigned and the email
only goes to the reporting manager + global management list. That keeps the
system usable on day one before an admin seeds the routing table.
"""
from __future__ import annotations
from html import escape as _esc

import logging
from typing import Optional, Iterable

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models.ticket import Ticket, TicketRoutingConfig
from app.models.user import User
from app.services.email_outbox import queue_email
from app.services.email_templates import render_notification
from app.config import get_settings


log = logging.getLogger(__name__)


# ─── Code generation ─────────────────────────────────────────────────────
def next_ticket_code(db: Session) -> str:
    n = db.execute(text("SELECT nextval('tickets_code_seq')")).scalar()
    return f"TKT-{int(n):06d}"


# ─── Routing config ──────────────────────────────────────────────────────
def get_routing_config(db: Session) -> dict:
    row = db.query(TicketRoutingConfig).filter(TicketRoutingConfig.id == 1).first()
    if not row:
        # Migration seeds id=1, but be defensive — recreate if missing.
        row = TicketRoutingConfig(id=1, config={})
        db.add(row)
        db.commit()
        db.refresh(row)
    return dict(row.config or {})


def set_routing_config(db: Session, config: dict) -> dict:
    row = db.query(TicketRoutingConfig).filter(TicketRoutingConfig.id == 1).first()
    if not row:
        row = TicketRoutingConfig(id=1, config=config)
        db.add(row)
    else:
        row.config = config
    db.commit()
    db.refresh(row)
    return dict(row.config or {})


def resolve_category_route(db: Session, category: str) -> tuple[Optional[str], list[str]]:
    """Return (handler_user_id, recipient_emails) for the given category."""
    cfg = get_routing_config(db)
    cats = (cfg.get("categories") or {})
    entry = cats.get(category) or {}
    return entry.get("handler_user_id"), list(entry.get("recipients") or [])


# ─── Recipient assembly ──────────────────────────────────────────────────
def _email_for_user(db: Session, user_id: Optional[str]) -> Optional[str]:
    if not user_id:
        return None
    u = db.query(User).filter(User.id == user_id, User.active.is_(True)).first()
    return u.email if u else None


def _collect_recipients(
    db: Session,
    *,
    ticket: Ticket,
    creator: Optional[User],
    extra: Iterable[str] = (),
) -> list[str]:
    cfg = get_routing_config(db)
    _, cat_recipients = resolve_category_route(db, ticket.category)

    candidates: list[Optional[str]] = []
    candidates.append(_email_for_user(db, ticket.assignee_id))
    candidates.append(_email_for_user(db, ticket.reporting_manager_id))
    if creator and creator.secondary_manager_id:
        candidates.append(_email_for_user(db, creator.secondary_manager_id))
    candidates.extend(cat_recipients)
    candidates.extend(cfg.get("management_recipients") or [])
    candidates.extend(extra)

    seen: set[str] = set()
    out: list[str] = []
    for c in candidates:
        if not c:
            continue
        key = c.strip().lower()
        if key and key not in seen:
            seen.add(key)
            out.append(c.strip())
    return out


# ─── Email rendering ─────────────────────────────────────────────────────
def _row(label: str, value: str) -> str:
    return (
        f'<tr><td style="padding:4px 12px 4px 0;color:#555;">{label}</td>'
        f'<td style="padding:4px 0;"><strong>{value}</strong></td></tr>'
    )


# Urgency the reader can see before reading: a P1 shouldn't look like a P4.
_PRIORITY_TONE = {"urgent": "danger", "high": "danger", "medium": "warning", "low": "info"}


def _render_ticket_email(
    *, ticket: Ticket, creator: Optional[User], heading: str, footer: str,
    extra_note: Optional[tuple[str, str]] = None,   # (label, body)
) -> tuple[str, str]:
    creator_name = creator.name if creator else "—"
    creator_email = creator.email if creator else "—"
    created = ticket.created_at.strftime("%Y-%m-%d %H:%M UTC") if ticket.created_at else "—"

    # The old footer said "log in to the portal to respond" — telling someone
    # to go find it themselves when we could just link the ticket.
    fe = (get_settings().frontend_url or "").rstrip("/")
    html, _text = render_notification(
        audience="internal",
        heading=heading,
        lead=ticket.subject,
        details=[
            ("Ticket", ticket.ticket_code),
            ("Raised by", f"{creator_name} <{creator_email}>"),
            ("Department", ticket.department or "—"),
            ("Category", ticket.category),
            ("Priority", ticket.priority.upper()),
            ("Status", ticket.status.upper()),
            ("Created", created),
        ],
        note=(extra_note[1] if extra_note else (ticket.description or "").strip()) or None,
        note_label=extra_note[0] if extra_note else "Description",
        tone=_PRIORITY_TONE.get((ticket.priority or "").lower(), "info"),
        badge="🎫",
        preheader=f"{ticket.priority.upper()} · {ticket.subject}",
        cta_url=f"{fe}/admin/tickets?id={ticket.id}" if fe else None,
        cta_label="Open the ticket",
        kind_label="Ticket",
    )

    lines = [
        heading,
        "",
        f"Ticket ID:   {ticket.ticket_code}",
        f"Subject:     {ticket.subject}",
        f"Raised by:   {creator_name} <{creator_email}>",
        f"Department:  {ticket.department or '-'}",
        f"Category:    {ticket.category}",
        f"Priority:    {ticket.priority.upper()}",
        f"Status:      {ticket.status.upper()}",
        f"Created:     {created}",
        "",
        "Description:",
        ticket.description or "",
        "",
        (f"Open the ticket: {fe}/admin/tickets?id={ticket.id}" if fe else footer),
    ]
    return html, "\n".join(lines)


# ─── Notification entry points ───────────────────────────────────────────
def notify_ticket_created(db: Session, ticket: Ticket, creator: Optional[User]) -> None:
    recipients = _collect_recipients(db, ticket=ticket, creator=creator)
    if not recipients:
        log.info("ticket.notify_created skipped (no recipients) code=%s", ticket.ticket_code)
        return
    html, text_body = _render_ticket_email(
        ticket=ticket, creator=creator,
        heading=f"New ticket {ticket.ticket_code} — {ticket.category}",
        footer="Please log in to the portal to respond.",
    )
    try:
        for r in recipients:
            queue_email(
                db, kind="ticket_created", to_email=r,
                subject=f"[{ticket.ticket_code}] {ticket.priority.upper()} · {ticket.subject}",
                html=html, text=text_body,
                entity_type="ticket", entity_id=ticket.id,
                reply_to=(creator.email if creator else None),
            )
        db.commit()
    except Exception as e:
        log.warning("ticket.notify_created failed code=%s err=%s", ticket.ticket_code, e)


def notify_ticket_closed(db: Session, ticket: Ticket, creator: Optional[User], closer: Optional[User]) -> None:
    recipients = _collect_recipients(db, ticket=ticket, creator=creator)
    if creator and creator.email:
        # Make sure the creator is informed of the closure even if they're not
        # in any other recipient bucket.
        if creator.email.strip().lower() not in {r.strip().lower() for r in recipients}:
            recipients.append(creator.email)
    if not recipients:
        return

    closer_name = closer.name if closer else "—"
    html, text_body = _render_ticket_email(
        ticket=ticket, creator=creator,
        heading=f"Ticket {ticket.ticket_code} closed",
        footer=f"Closed by {closer_name}.",
        extra_note=("Closure remarks", ticket.closure_remarks) if ticket.closure_remarks else None,
    )
    text_body += f"\n\nClosure remarks:\n{ticket.closure_remarks or ''}\nClosed by: {closer_name}\n"

    try:
        for r in recipients:
            queue_email(
                db, kind="ticket_closed", to_email=r,
                subject=f"[{ticket.ticket_code}] Closed · {ticket.subject}",
                html=html, text=text_body,
                entity_type="ticket", entity_id=ticket.id,
            )
        db.commit()
    except Exception as e:
        log.warning("ticket.notify_closed failed code=%s err=%s", ticket.ticket_code, e)
