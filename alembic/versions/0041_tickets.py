"""tickets, ticket_comments, ticket_routing_config

Revision ID: 0041_tickets
Revises: 0040_bench_monthly
Create Date: 2026-05-22
"""
from typing import Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0041_tickets"
down_revision: Union[str, None] = "0040_bench_monthly"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Sequence backing the human-readable TKT-###### code.
    op.execute("CREATE SEQUENCE IF NOT EXISTS tickets_code_seq START 1")

    op.create_table(
        "tickets",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("ticket_code", sa.String(), nullable=False, unique=True),
        sa.Column("created_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("assignee_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("reporting_manager_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("department", sa.String(), nullable=True),
        sa.Column("category", sa.String(), nullable=False),
        sa.Column("priority", sa.String(), nullable=False, server_default="medium"),
        sa.Column("status", sa.String(), nullable=False, server_default="open"),
        sa.Column("subject", sa.String(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("attachments", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
        sa.Column("closure_remarks", sa.Text(), nullable=True),
        sa.Column("closed_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("tickets_created_by_idx", "tickets", ["created_by_id"])
    op.create_index("tickets_assignee_idx", "tickets", ["assignee_id"])
    op.create_index("tickets_status_idx", "tickets", ["status"])
    op.create_index("tickets_category_idx", "tickets", ["category"])
    op.create_index("tickets_priority_idx", "tickets", ["priority"])
    op.create_index("tickets_created_at_idx", "tickets", ["created_at"])

    op.create_table(
        "ticket_comments",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("ticket_id", sa.String(), sa.ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False),
        sa.Column("author_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("kind", sa.String(), nullable=False, server_default="comment"),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("meta", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ticket_comments_ticket_idx", "ticket_comments", ["ticket_id"])
    op.create_index("ticket_comments_kind_idx", "ticket_comments", ["kind"])

    op.create_table(
        "ticket_routing_config",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("config", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="{}"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    # Seed the singleton row so the service can always read/write id=1.
    op.execute("INSERT INTO ticket_routing_config (id, config) VALUES (1, '{}'::jsonb)")


def downgrade() -> None:
    op.drop_table("ticket_routing_config")
    op.drop_index("ticket_comments_kind_idx", table_name="ticket_comments")
    op.drop_index("ticket_comments_ticket_idx", table_name="ticket_comments")
    op.drop_table("ticket_comments")
    op.drop_index("tickets_created_at_idx", table_name="tickets")
    op.drop_index("tickets_priority_idx", table_name="tickets")
    op.drop_index("tickets_category_idx", table_name="tickets")
    op.drop_index("tickets_status_idx", table_name="tickets")
    op.drop_index("tickets_assignee_idx", table_name="tickets")
    op.drop_index("tickets_created_by_idx", table_name="tickets")
    op.drop_table("tickets")
    op.execute("DROP SEQUENCE IF EXISTS tickets_code_seq")
