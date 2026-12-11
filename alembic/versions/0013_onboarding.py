"""onboarding: doc templates, onboardings, documents, steps, invite tokens

Revision ID: 0013_onboarding
Revises: 0012_projects_timesheets
Create Date: 2026-05-04
"""
from typing import Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0013_onboarding"
down_revision: Union[str, None] = "0012_projects_timesheets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "onboarding_doc_templates",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("code", sa.String(), nullable=False, unique=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("category", sa.String(), nullable=True),
        sa.Column("required", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("multi_file", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("hr_uploaded", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("outbound", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("allowed_mime_types", postgresql.JSONB(), nullable=True),
        sa.Column("max_size_mb", sa.Integer(), nullable=True),
        sa.Column("order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("custom_fields", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("onboarding_doc_templates_category_idx", "onboarding_doc_templates", ["category"])

    op.create_table(
        "onboardings",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("candidate_user_id", sa.String(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("hr_owner_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("role_title", sa.String(), nullable=True),
        sa.Column("department", sa.String(), nullable=True),
        sa.Column("start_date", sa.Date(), nullable=True),
        sa.Column("location", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="invited"),
        sa.Column("bgv_status", sa.String(), nullable=False, server_default="not_started"),
        sa.Column("invited_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("docs_submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("custom_fields", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("onboardings_candidate_uniq", "onboardings", ["candidate_user_id"], unique=True)
    op.create_index("onboardings_status_idx", "onboardings", ["status"])
    op.create_index("onboardings_hr_idx", "onboardings", ["hr_owner_id"])
    op.create_index("onboardings_custom_fields_gin_idx", "onboardings", ["custom_fields"], postgresql_using="gin")

    op.create_table(
        "onboarding_documents",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("onboarding_id", sa.String(), sa.ForeignKey("onboardings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("template_id", sa.String(), sa.ForeignKey("onboarding_doc_templates.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("current", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("s3_key", sa.String(), nullable=False),
        sa.Column("filename", sa.String(), nullable=False),
        sa.Column("content_type", sa.String(), nullable=True),
        sa.Column("size", sa.Integer(), nullable=True),
        sa.Column("uploaded_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("status", sa.String(), nullable=False, server_default="pending_review"),
        sa.Column("reviewer_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("candidate_note", sa.Text(), nullable=True),
        sa.Column("custom_fields", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("onboarding_docs_onboarding_idx", "onboarding_documents", ["onboarding_id"])
    op.create_index("onboarding_docs_template_idx", "onboarding_documents", ["template_id"])
    op.create_index("onboarding_docs_status_idx", "onboarding_documents", ["status"])
    op.create_index("onboarding_docs_current_idx", "onboarding_documents", ["onboarding_id", "template_id", "current"])
    op.create_index("onboarding_docs_custom_fields_gin_idx", "onboarding_documents", ["custom_fields"], postgresql_using="gin")

    op.create_table(
        "onboarding_steps",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("onboarding_id", sa.String(), sa.ForeignKey("onboardings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("step", sa.String(), nullable=False),
        sa.Column("actor_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("diff", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("snapshot", postgresql.JSONB(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("onboarding_steps_onb_idx", "onboarding_steps", ["onboarding_id"])
    op.create_index("onboarding_steps_step_idx", "onboarding_steps", ["step"])

    op.create_table(
        "candidate_invite_tokens",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("candidate_user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("onboarding_id", sa.String(), sa.ForeignKey("onboardings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token", sa.String(), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("candidate_invite_tokens_token_idx", "candidate_invite_tokens", ["token"])
    op.create_index("candidate_invite_tokens_user_idx", "candidate_invite_tokens", ["candidate_user_id"])


def downgrade() -> None:
    op.drop_index("candidate_invite_tokens_user_idx", table_name="candidate_invite_tokens")
    op.drop_index("candidate_invite_tokens_token_idx", table_name="candidate_invite_tokens")
    op.drop_table("candidate_invite_tokens")
    op.drop_index("onboarding_steps_step_idx", table_name="onboarding_steps")
    op.drop_index("onboarding_steps_onb_idx", table_name="onboarding_steps")
    op.drop_table("onboarding_steps")
    for idx in (
        "onboarding_docs_custom_fields_gin_idx", "onboarding_docs_current_idx",
        "onboarding_docs_status_idx", "onboarding_docs_template_idx",
        "onboarding_docs_onboarding_idx",
    ):
        op.drop_index(idx, table_name="onboarding_documents")
    op.drop_table("onboarding_documents")
    for idx in (
        "onboardings_custom_fields_gin_idx", "onboardings_hr_idx",
        "onboardings_status_idx", "onboardings_candidate_uniq",
    ):
        op.drop_index(idx, table_name="onboardings")
    op.drop_table("onboardings")
    op.drop_index("onboarding_doc_templates_category_idx", table_name="onboarding_doc_templates")
    op.drop_table("onboarding_doc_templates")
