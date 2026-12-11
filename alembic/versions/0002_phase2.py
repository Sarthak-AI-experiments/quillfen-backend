"""phase 2: companies, documents, candidates, engagements, interviews

Revision ID: 0002_phase2
Revises: 0001_initial
Create Date: 2026-04-30
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0002_phase2"
down_revision: Union[str, None] = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # companies
    op.create_table(
        "companies",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("company_type", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("website", sa.String(), nullable=True),
        sa.Column("primary_email", sa.String(), nullable=True),
        sa.Column("primary_phone", sa.String(), nullable=True),
        sa.Column("address", sa.String(), nullable=True),
        sa.Column("city", sa.String(), nullable=True),
        sa.Column("state", sa.String(), nullable=True),
        sa.Column("country", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="active"),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("tags", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("owner_id", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_by", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("custom_fields", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("companies_company_type_idx", "companies", ["company_type"])
    op.create_index("companies_owner_id_idx", "companies", ["owner_id"])
    op.create_index("companies_status_idx", "companies", ["status"])
    op.create_index("companies_created_at_idx", "companies", ["created_at"])
    op.create_index("companies_name_idx", "companies", ["name"])
    op.create_index("companies_custom_fields_gin_idx", "companies", ["custom_fields"], postgresql_using="gin")
    op.create_index("companies_tags_gin_idx", "companies", ["tags"], postgresql_using="gin")

    # documents
    op.create_table(
        "documents",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("entity_type", sa.String(), nullable=False),
        sa.Column("entity_id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("s3_key", sa.String(), nullable=False, unique=True),
        sa.Column("content_type", sa.String(), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("uploaded_by", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("documents_entity_idx", "documents", ["entity_type", "entity_id"])
    op.create_index("documents_uploaded_by_idx", "documents", ["uploaded_by"])

    # candidates
    op.create_table(
        "candidates",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("full_name", sa.String(), nullable=False),
        sa.Column("primary_email", sa.String(), nullable=True),
        sa.Column("primary_phone", sa.String(), nullable=True),
        sa.Column("current_title", sa.String(), nullable=True),
        sa.Column("current_company", sa.String(), nullable=True),
        sa.Column("location", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="active"),
        sa.Column("source", sa.String(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("tags", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("resume_document_id", sa.String(), sa.ForeignKey("documents.id"), nullable=True),
        sa.Column("owner_id", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_by", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("custom_fields", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("candidates_owner_id_idx", "candidates", ["owner_id"])
    op.create_index("candidates_status_idx", "candidates", ["status"])
    op.create_index("candidates_created_at_idx", "candidates", ["created_at"])
    op.create_index("candidates_full_name_idx", "candidates", ["full_name"])
    op.create_index("candidates_primary_email_idx", "candidates", ["primary_email"])
    op.create_index("candidates_custom_fields_gin_idx", "candidates", ["custom_fields"], postgresql_using="gin")
    op.create_index("candidates_tags_gin_idx", "candidates", ["tags"], postgresql_using="gin")

    # candidate_engagements
    op.create_table(
        "candidate_engagements",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("candidate_id", sa.String(), sa.ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False),
        sa.Column("company_id", sa.String(), sa.ForeignKey("companies.id"), nullable=False),
        sa.Column("engagement_type", sa.String(), nullable=False),
        sa.Column("role_title", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="active"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("engagements_candidate_idx", "candidate_engagements", ["candidate_id"])
    op.create_index("engagements_company_idx", "candidate_engagements", ["company_id"])
    op.create_index("engagements_type_idx", "candidate_engagements", ["engagement_type"])

    # interviews
    op.create_table(
        "interviews",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("candidate_id", sa.String(), sa.ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False),
        sa.Column("company_id", sa.String(), sa.ForeignKey("companies.id"), nullable=True),
        sa.Column("engagement_id", sa.String(), sa.ForeignKey("candidate_engagements.id", ondelete="SET NULL"), nullable=True),
        sa.Column("stage", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="scheduled"),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("interviewer_user_ids", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("feedback", sa.Text(), nullable=True),
        sa.Column("custom_fields", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_by", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("interviews_candidate_idx", "interviews", ["candidate_id"])
    op.create_index("interviews_company_idx", "interviews", ["company_id"])
    op.create_index("interviews_engagement_idx", "interviews", ["engagement_id"])
    op.create_index("interviews_stage_idx", "interviews", ["stage"])
    op.create_index("interviews_scheduled_at_idx", "interviews", ["scheduled_at"])
    op.create_index("interviews_custom_fields_gin_idx", "interviews", ["custom_fields"], postgresql_using="gin")


def downgrade() -> None:
    for ix in (
        "interviews_custom_fields_gin_idx", "interviews_scheduled_at_idx", "interviews_stage_idx",
        "interviews_engagement_idx", "interviews_company_idx", "interviews_candidate_idx",
    ):
        op.drop_index(ix, table_name="interviews")
    op.drop_table("interviews")

    for ix in ("engagements_type_idx", "engagements_company_idx", "engagements_candidate_idx"):
        op.drop_index(ix, table_name="candidate_engagements")
    op.drop_table("candidate_engagements")

    for ix in (
        "candidates_tags_gin_idx", "candidates_custom_fields_gin_idx",
        "candidates_primary_email_idx", "candidates_full_name_idx",
        "candidates_created_at_idx", "candidates_status_idx", "candidates_owner_id_idx",
    ):
        op.drop_index(ix, table_name="candidates")
    op.drop_table("candidates")

    op.drop_index("documents_uploaded_by_idx", table_name="documents")
    op.drop_index("documents_entity_idx", table_name="documents")
    op.drop_table("documents")

    for ix in (
        "companies_tags_gin_idx", "companies_custom_fields_gin_idx", "companies_name_idx",
        "companies_created_at_idx", "companies_status_idx", "companies_owner_id_idx",
        "companies_company_type_idx",
    ):
        op.drop_index(ix, table_name="companies")
    op.drop_table("companies")
