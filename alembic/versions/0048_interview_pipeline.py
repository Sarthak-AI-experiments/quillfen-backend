"""interview pipeline: candidate_type, interview.jd_id, interview_reports

Revision ID: 0048_interview_pipeline
Revises: 0047_people_foundation
Create Date: 2026-06-02

Adds:
  - candidates.candidate_type ('V' = Vendor, 'MR' = Managed Resource)
  - interviews.jd_id  (links the pipeline Client → Requirement(JD) → Interview)
  - interview_reports + interview_report_steps (recruiter-authored,
    admin-approved-with-feedback report).
"""
from typing import Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0048_interview_pipeline"
down_revision: Union[str, None] = "0047_people_foundation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. Candidate type (V / MR)
    op.add_column("candidates", sa.Column("candidate_type", sa.String(), nullable=True))

    # 2. Interview → requirement (job description) link
    op.add_column(
        "interviews",
        sa.Column(
            "jd_id", sa.String(),
            sa.ForeignKey("job_descriptions.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index("interviews_jd_idx", "interviews", ["jd_id"])

    # 3. Interview reports
    op.create_table(
        "interview_reports",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("interview_id", sa.String(), sa.ForeignKey("interviews.id", ondelete="CASCADE"), nullable=False),
        sa.Column("candidate_id", sa.String(), sa.ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False),
        sa.Column("jd_id", sa.String(), sa.ForeignKey("job_descriptions.id", ondelete="SET NULL"), nullable=True),
        sa.Column("company_id", sa.String(), sa.ForeignKey("companies.id", ondelete="SET NULL"), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("recommendation", sa.String(), nullable=True),
        sa.Column("rating", sa.Float(), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="pending"),
        sa.Column("submitted_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("approver_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("approver_feedback", sa.Text(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("custom_fields", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("interview_reports_interview_idx", "interview_reports", ["interview_id"])
    op.create_index("interview_reports_candidate_idx", "interview_reports", ["candidate_id"])
    op.create_index("interview_reports_jd_idx", "interview_reports", ["jd_id"])
    op.create_index("interview_reports_status_idx", "interview_reports", ["status"])
    op.create_index("interview_reports_submitted_by_idx", "interview_reports", ["submitted_by_id"])

    op.create_table(
        "interview_report_steps",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("report_id", sa.String(), sa.ForeignKey("interview_reports.id", ondelete="CASCADE"), nullable=False),
        sa.Column("step", sa.String(), nullable=False),
        sa.Column("actor_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("interview_report_steps_report_idx", "interview_report_steps", ["report_id"])
    op.create_index("interview_report_steps_step_idx", "interview_report_steps", ["step"])


def downgrade() -> None:
    op.drop_table("interview_report_steps")
    op.drop_table("interview_reports")
    op.drop_index("interviews_jd_idx", table_name="interviews")
    op.drop_column("interviews", "jd_id")
    op.drop_column("candidates", "candidate_type")
