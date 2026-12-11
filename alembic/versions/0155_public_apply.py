"""Public careers page — candidates apply on enabled requirements (Sarthak 2026-09-22).

1. job_descriptions.apply_enabled / apply_opened_at — the recruiter's switch. Only
   OPEN requirements with the switch on are listed at /apply.
2. jd_assignments.source / application — where a profile came from ("public_apply")
   and what the applicant told us beyond the candidate row (notice period, expected
   CTC, links, cover note). Profiles added by recruiters leave both null.

Idempotent: safe to re-run.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects import postgresql

revision = "0155_public_apply"
down_revision = "0154_tracked_leave_types"
branch_labels = None
depends_on = None


def _has_column(table, col):
    return col in {c["name"] for c in inspect(op.get_bind()).get_columns(table)}


def _has_index(table, name):
    return name in {i["name"] for i in inspect(op.get_bind()).get_indexes(table)}


def upgrade():
    if not _has_column("job_descriptions", "apply_enabled"):
        op.add_column("job_descriptions", sa.Column("apply_enabled", sa.Boolean(), nullable=False, server_default="false"))
    if not _has_column("job_descriptions", "apply_opened_at"):
        op.add_column("job_descriptions", sa.Column("apply_opened_at", sa.DateTime(timezone=True), nullable=True))
    if not _has_index("job_descriptions", "job_descriptions_apply_enabled_idx"):
        op.create_index("job_descriptions_apply_enabled_idx", "job_descriptions", ["apply_enabled"])

    if not _has_column("jd_assignments", "source"):
        op.add_column("jd_assignments", sa.Column("source", sa.String(), nullable=True))
    if not _has_column("jd_assignments", "application"):
        op.add_column("jd_assignments", sa.Column("application", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    if not _has_index("jd_assignments", "jd_assignments_source_idx"):
        op.create_index("jd_assignments_source_idx", "jd_assignments", ["source"])


def downgrade():
    if _has_index("jd_assignments", "jd_assignments_source_idx"):
        op.drop_index("jd_assignments_source_idx", table_name="jd_assignments")
    for col in ("application", "source"):
        if _has_column("jd_assignments", col):
            op.drop_column("jd_assignments", col)
    if _has_index("job_descriptions", "job_descriptions_apply_enabled_idx"):
        op.drop_index("job_descriptions_apply_enabled_idx", table_name="job_descriptions")
    for col in ("apply_opened_at", "apply_enabled"):
        if _has_column("job_descriptions", col):
            op.drop_column("job_descriptions", col)
