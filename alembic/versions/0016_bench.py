"""bench: candidate fields + bench_entries + resume_templates + resume_runs

Revision ID: 0016_bench
Revises: 0015_lms
Create Date: 2026-05-05
"""
from typing import Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0016_bench"
down_revision: Union[str, None] = "0015_lms"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Candidate profile fields used by bench + resume parser
    op.add_column("candidates", sa.Column("tech_stack", postgresql.JSONB(), nullable=True))
    op.add_column("candidates", sa.Column("expertise", sa.String(), nullable=True))
    op.add_column("candidates", sa.Column("years_of_experience", sa.Integer(), nullable=True))

    op.create_table(
        "bench_entries",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("candidate_id", sa.String(), sa.ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="available"),
        sa.Column("availability_date", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rate_expectation", sa.Float(), nullable=True),
        sa.Column("rate_currency", sa.String(), nullable=True),
        sa.Column("bench_notes", sa.Text(), nullable=True),
        sa.Column("added_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("added_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("custom_fields", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("bench_entries_candidate_uniq", "bench_entries", ["candidate_id"], unique=True)
    op.create_index("bench_entries_status_idx", "bench_entries", ["status"])
    op.create_index("bench_entries_custom_fields_gin_idx", "bench_entries", ["custom_fields"], postgresql_using="gin")

    op.create_table(
        "resume_templates",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("code", sa.String(), nullable=False, unique=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("category", sa.String(), nullable=True),
        sa.Column("s3_key", sa.String(), nullable=False),
        sa.Column("filename", sa.String(), nullable=False),
        sa.Column("uploaded_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("resume_templates_active_idx", "resume_templates", ["active"])
    op.create_index("resume_templates_category_idx", "resume_templates", ["category"])

    op.create_table(
        "resume_runs",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("candidate_id", sa.String(), sa.ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False),
        sa.Column("template_id", sa.String(), sa.ForeignKey("resume_templates.id", ondelete="SET NULL"), nullable=True),
        sa.Column("actor_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("jd_text", sa.Text(), nullable=True),
        sa.Column("jd_filename", sa.String(), nullable=True),
        sa.Column("source_cv_s3_key", sa.String(), nullable=True),
        sa.Column("source_cv_filename", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="running"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("score_pct", sa.Integer(), nullable=True),
        sa.Column("recommendations", postgresql.JSONB(), nullable=True),
        sa.Column("structured_resume", postgresql.JSONB(), nullable=True),
        sa.Column("output_s3_key", sa.String(), nullable=True),
        sa.Column("output_filename", sa.String(), nullable=True),
        sa.Column("model", sa.String(), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("total_tokens", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("resume_runs_candidate_idx", "resume_runs", ["candidate_id"])
    op.create_index("resume_runs_actor_idx", "resume_runs", ["actor_id"])
    op.create_index("resume_runs_status_idx", "resume_runs", ["status"])


def downgrade() -> None:
    for tbl in ("resume_runs", "resume_templates", "bench_entries"):
        op.drop_table(tbl)
    op.drop_column("candidates", "years_of_experience")
    op.drop_column("candidates", "expertise")
    op.drop_column("candidates", "tech_stack")
