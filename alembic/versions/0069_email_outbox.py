"""email_outbox — transactional-email outbox (Notification Rails, phase 1).

Every email becomes a row first; a Celery beat task drains pending rows with
retry/backoff. The table is also the audit log of every attempted send:
who was emailed what, when, and what happened (sent / failed / skipped).

Revision ID: 0069_email_outbox
Revises: 0068_backfill_lesson_order
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0069_email_outbox"
down_revision: Union[str, None] = "0068_backfill_lesson_order"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "email_outbox",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("recipient", sa.String(), nullable=False),
        sa.Column("recipient_user_id", sa.String(), nullable=True),
        sa.Column("subject", sa.String(), nullable=False),
        sa.Column("html_body", sa.Text(), nullable=False),
        sa.Column("text_body", sa.Text(), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("ses_message_id", sa.String(), nullable=True),
        sa.Column("dedupe_key", sa.String(), nullable=True, unique=True),
        sa.Column("entity_type", sa.String(), nullable=True),
        sa.Column("entity_id", sa.String(), nullable=True),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("email_outbox_drain_idx", "email_outbox", ["status", "scheduled_at"])
    op.create_index("email_outbox_entity_idx", "email_outbox", ["entity_type", "entity_id"])


def downgrade() -> None:
    op.drop_index("email_outbox_entity_idx", table_name="email_outbox")
    op.drop_index("email_outbox_drain_idx", table_name="email_outbox")
    op.drop_table("email_outbox")
