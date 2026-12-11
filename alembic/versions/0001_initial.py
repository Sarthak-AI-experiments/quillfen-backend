"""initial schema: users, refresh_tokens, entity_settings, leads, saved_views

Revision ID: 0001_initial
Revises:
Create Date: 2026-04-30
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial"
down_revision: Union[str, None] = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("email", sa.String(), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("role", sa.String(), nullable=False, server_default="member"),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("users_email_idx", "users", ["email"])
    op.create_index("users_role_idx", "users", ["role"])

    op.create_table(
        "refresh_tokens",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token", sa.String(), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("refresh_tokens_user_id_idx", "refresh_tokens", ["user_id"])
    op.create_index("refresh_tokens_token_idx", "refresh_tokens", ["token"])

    op.create_table(
        "entity_settings",
        sa.Column("entity_type", sa.String(), primary_key=True),
        sa.Column(
            "custom_field_definitions",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "leads",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("full_name", sa.String(), nullable=False),
        sa.Column("primary_email", sa.String(), nullable=True),
        sa.Column("primary_phone", sa.String(), nullable=True),
        sa.Column("source", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="new"),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("tags", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("owner_id", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_by", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column(
            "custom_fields",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("leads_owner_id_idx", "leads", ["owner_id"])
    op.create_index("leads_status_idx", "leads", ["status"])
    op.create_index("leads_created_at_idx", "leads", ["created_at"])
    op.create_index("leads_primary_email_idx", "leads", ["primary_email"])
    op.create_index("leads_primary_phone_idx", "leads", ["primary_phone"])
    op.create_index("leads_custom_fields_gin_idx", "leads", ["custom_fields"], postgresql_using="gin")
    op.create_index("leads_tags_gin_idx", "leads", ["tags"], postgresql_using="gin")

    op.create_table(
        "saved_views",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("entity_type", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("is_shared", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("saved_views_user_entity_idx", "saved_views", ["user_id", "entity_type"])


def downgrade() -> None:
    op.drop_index("saved_views_user_entity_idx", table_name="saved_views")
    op.drop_table("saved_views")

    op.drop_index("leads_tags_gin_idx", table_name="leads")
    op.drop_index("leads_custom_fields_gin_idx", table_name="leads")
    op.drop_index("leads_primary_phone_idx", table_name="leads")
    op.drop_index("leads_primary_email_idx", table_name="leads")
    op.drop_index("leads_created_at_idx", table_name="leads")
    op.drop_index("leads_status_idx", table_name="leads")
    op.drop_index("leads_owner_id_idx", table_name="leads")
    op.drop_table("leads")

    op.drop_table("entity_settings")

    op.drop_index("refresh_tokens_token_idx", table_name="refresh_tokens")
    op.drop_index("refresh_tokens_user_id_idx", table_name="refresh_tokens")
    op.drop_table("refresh_tokens")

    op.drop_index("users_role_idx", table_name="users")
    op.drop_index("users_email_idx", table_name="users")
    op.drop_table("users")
