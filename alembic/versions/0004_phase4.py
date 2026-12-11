"""phase 4: google_credentials, messages, meetings

Revision ID: 0004_phase4
Revises: 0003_phase3
Create Date: 2026-04-30
"""
from typing import Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0004_phase4"
down_revision: Union[str, None] = "0003_phase3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "google_credentials",
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("email", sa.String(), nullable=False),
        sa.Column("refresh_token_encrypted", sa.String(), nullable=False),
        sa.Column("access_token", sa.String(), nullable=True),
        sa.Column("access_token_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("scopes", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("gmail_history_id", sa.String(), nullable=True),
        sa.Column("gmail_watch_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("calendar_sync_token", sa.String(), nullable=True),
        sa.Column("calendar_channel_id", sa.String(), nullable=True),
        sa.Column("calendar_resource_id", sa.String(), nullable=True),
        sa.Column("calendar_watch_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("connected_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "messages",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("gmail_message_id", sa.String(), nullable=False, unique=True),
        sa.Column("gmail_thread_id", sa.String(), nullable=True),
        sa.Column("direction", sa.String(), nullable=False),
        sa.Column("from_address", sa.String(), nullable=True),
        sa.Column("to_addresses", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("cc_addresses", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("bcc_addresses", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("subject", sa.String(), nullable=True),
        sa.Column("snippet", sa.String(), nullable=True),
        sa.Column("body_text", sa.Text(), nullable=True),
        sa.Column("body_html", sa.Text(), nullable=True),
        sa.Column("entity_type", sa.String(), nullable=True),
        sa.Column("entity_id", sa.String(), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("messages_thread_idx", "messages", ["gmail_thread_id"])
    op.create_index("messages_entity_idx", "messages", ["entity_type", "entity_id", "sent_at"])
    op.create_index("messages_user_idx", "messages", ["user_id"])

    op.create_table(
        "meetings",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("location", sa.String(), nullable=True),
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="scheduled"),
        sa.Column("organizer_id", sa.String(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("attendee_user_ids", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("attendee_emails", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("entity_type", sa.String(), nullable=True),
        sa.Column("entity_id", sa.String(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("gcal_event_id", sa.String(), nullable=True),
        sa.Column("gcal_etag", sa.String(), nullable=True),
        sa.Column("gcal_html_link", sa.String(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("meetings_organizer_idx", "meetings", ["organizer_id"])
    op.create_index("meetings_entity_idx", "meetings", ["entity_type", "entity_id"])
    op.create_index("meetings_start_at_idx", "meetings", ["start_at"])
    op.create_index("meetings_gcal_event_idx", "meetings", ["gcal_event_id"])


def downgrade() -> None:
    for ix in ("meetings_gcal_event_idx", "meetings_start_at_idx",
               "meetings_entity_idx", "meetings_organizer_idx"):
        op.drop_index(ix, table_name="meetings")
    op.drop_table("meetings")

    for ix in ("messages_user_idx", "messages_entity_idx", "messages_thread_idx"):
        op.drop_index(ix, table_name="messages")
    op.drop_table("messages")

    op.drop_table("google_credentials")
