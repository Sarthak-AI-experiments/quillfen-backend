"""Query & Ticket Management models.

A ticket is a query/request raised by any user (resource) — finance, HR, IT,
client, etc. Routing of the assigned handler and notification recipients is
driven by `TicketRoutingConfig` (a singleton JSONB document keyed by category).

`TicketComment` is an append-only event/comment log per ticket — it covers both
human comments and machine-generated audit entries (status changes, priority
changes, assignment, closure) by varying `kind`.
"""
import uuid
from sqlalchemy import Column, String, Text, DateTime, ForeignKey, Index, Integer
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


class Ticket(Base):
    __tablename__ = "tickets"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    # Human-readable code, e.g. TKT-000123. Populated at insert time from a
    # Postgres sequence (see migration).
    ticket_code = Column(String, nullable=False, unique=True)

    created_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    assignee_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    # Snapshot of the creator's reporting manager at the moment the ticket was
    # raised — keeps audit accurate even if the org chart changes later.
    reporting_manager_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    department = Column(String, nullable=True)
    category = Column(String, nullable=False)   # finance|salary|reimbursement|health|documents|hr_support|technical_support|client_concern|operations|other
    priority = Column(String, nullable=False, default="medium")  # low|medium|high|critical
    status = Column(String, nullable=False, default="open")      # open|closed

    subject = Column(String, nullable=False)
    description = Column(Text, nullable=False)
    attachments = Column(JSONB, nullable=False, default=list, server_default="[]")

    closure_remarks = Column(Text, nullable=True)
    closed_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    closed_at = Column(DateTime(timezone=True), nullable=True)

    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("tickets_created_by_idx", "created_by_id"),
        Index("tickets_assignee_idx", "assignee_id"),
        Index("tickets_status_idx", "status"),
        Index("tickets_category_idx", "category"),
        Index("tickets_priority_idx", "priority"),
        Index("tickets_created_at_idx", "created_at"),
    )


class TicketComment(Base):
    """Append-only timeline entry on a ticket.

    `kind` values:
      comment           — free-text remark from creator/assignee/admin
      status_change     — open ↔ closed
      priority_change   — priority updated
      assignment        — assignee set/changed
      closure           — final closure with remarks (also flips status)
    """
    __tablename__ = "ticket_comments"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    ticket_id = Column(String, ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False)
    author_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    kind = Column(String, nullable=False, default="comment")
    body = Column(Text, nullable=True)
    meta = Column(JSONB, nullable=False, default=dict, server_default="{}")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("ticket_comments_ticket_idx", "ticket_id"),
        Index("ticket_comments_kind_idx", "kind"),
    )


class TicketRoutingConfig(Base):
    """Singleton row holding the per-category routing + recipient document.

    Shape of `config`:
      {
        "categories": {
          "finance":   {"handler_user_id": "<uuid>", "recipients": ["fin@..."]},
          "hr_support":{"handler_user_id": "<uuid>", "recipients": ["hr@..."]},
          ...
        },
        "management_recipients": ["mgmt@..."]
      }

    A single-row table (id=1) keeps the document compact and avoids the
    per-key row gymnastics of a generic key-value store.
    """
    __tablename__ = "ticket_routing_config"

    id = Column(Integer, primary_key=True, default=1)
    config = Column(JSONB, nullable=False, default=dict, server_default="{}")
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
