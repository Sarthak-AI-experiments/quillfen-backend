"""job_descriptions + jd_assignments

Revision ID: 0017_jds
Revises: 0016_bench
Create Date: 2026-05-05
"""
from typing import Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0017_jds"
down_revision: Union[str, None] = "0016_bench"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "job_descriptions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("code", sa.String(), nullable=False, unique=True),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("client_company_id", sa.String(), sa.ForeignKey("companies.id", ondelete="SET NULL"), nullable=True),
        sa.Column("location", sa.String(), nullable=True),
        sa.Column("seniority", sa.String(), nullable=True),
        sa.Column("employment_type", sa.String(), nullable=True),
        sa.Column("rate_or_salary", sa.String(), nullable=True),
        sa.Column("required_skills", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("nice_to_have_skills", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("years_of_experience_min", sa.Integer(), nullable=True),
        sa.Column("years_of_experience_max", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="open"),
        sa.Column("assigned_to_user_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("assigned_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("created_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("custom_fields", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("jds_code_idx", "job_descriptions", ["code"])
    op.create_index("jds_status_idx", "job_descriptions", ["status"])
    op.create_index("jds_assigned_to_idx", "job_descriptions", ["assigned_to_user_id"])
    op.create_index("jds_client_idx", "job_descriptions", ["client_company_id"])
    op.create_index("jds_custom_fields_gin_idx", "job_descriptions", ["custom_fields"], postgresql_using="gin")

    op.create_table(
        "jd_assignments",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("jd_id", sa.String(), sa.ForeignKey("job_descriptions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("candidate_id", sa.String(), sa.ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="submitted"),
        sa.Column("resume_run_id", sa.String(), sa.ForeignKey("resume_runs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("submitted_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("jd_assignments_jd_candidate_idx", "jd_assignments", ["jd_id", "candidate_id"])
    op.create_index("jd_assignments_status_idx", "jd_assignments", ["status"])
    op.create_index("jd_assignments_jd_idx", "jd_assignments", ["jd_id"])
    op.create_index("jd_assignments_candidate_idx", "jd_assignments", ["candidate_id"])


def downgrade() -> None:
    op.drop_table("jd_assignments")
    op.drop_table("job_descriptions")
