"""Notification Studio: org kind settings, template overrides, digest flag.

- notification_kind_settings: org-level overrides per kind (row = customized).
- email_template_overrides: admin-edited email copy per kind.
- email_outbox.is_digest: rows held for a user's daily-digest mode.

Revision ID: 0073_notification_studio
Revises: 0072_outbox_reply_to
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


revision: str = "0073_notification_studio"
down_revision: Union[str, None] = "0072_outbox_reply_to"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "notification_kind_settings",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("kind", sa.String(), nullable=False, unique=True),
        sa.Column("enabled", sa.Boolean(), nullable=True),
        sa.Column("in_app_enabled", sa.Boolean(), nullable=True),
        sa.Column("email_enabled", sa.Boolean(), nullable=True),
        sa.Column("parties", JSONB(), nullable=True),
        sa.Column("batch_minutes", sa.Integer(), nullable=True),
        sa.Column("escalate_after_hours", sa.Integer(), nullable=True),
        sa.Column("renudge_hours", sa.Integer(), nullable=True),
        sa.Column("updated_by_id", sa.String(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_table(
        "email_template_overrides",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("kind", sa.String(), nullable=False, unique=True),
        sa.Column("subject_tmpl", sa.String(), nullable=True),
        sa.Column("heading_tmpl", sa.String(), nullable=True),
        sa.Column("lead_tmpl", sa.String(), nullable=True),
        sa.Column("note_label", sa.String(), nullable=True),
        sa.Column("cta_label", sa.String(), nullable=True),
        sa.Column("updated_by_id", sa.String(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.add_column("email_outbox", sa.Column("is_digest", sa.Boolean(), nullable=False, server_default="false"))


def downgrade() -> None:
    op.drop_column("email_outbox", "is_digest")
    op.drop_table("email_template_overrides")
    op.drop_table("notification_kind_settings")
