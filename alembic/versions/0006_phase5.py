"""phase 5: cadences, cadence_enrollments, cadence_step_runs

Revision ID: 0006_phase5
Revises: 0005_phase4_gaps
Create Date: 2026-05-01
"""
from typing import Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0006_phase5"
down_revision: Union[str, None] = "0005_phase4_gaps"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cadences",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="draft"),
        sa.Column("steps", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("created_by", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("cadences_status_idx", "cadences", ["status"])

    op.create_table(
        "cadence_enrollments",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("cadence_id", sa.String(), sa.ForeignKey("cadences.id", ondelete="CASCADE"), nullable=False),
        sa.Column("lead_id", sa.String(), sa.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("owner_id", sa.String(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="active"),
        sa.Column("current_step_index", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("paused_reason", sa.String(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("last_advanced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("cadence_id", "lead_id", name="cadence_enrollments_unique"),
    )
    op.create_index("cadence_enrollments_cadence_idx", "cadence_enrollments", ["cadence_id"])
    op.create_index("cadence_enrollments_lead_idx", "cadence_enrollments", ["lead_id"])
    op.create_index("cadence_enrollments_status_idx", "cadence_enrollments", ["status"])
    op.create_index("cadence_enrollments_owner_idx", "cadence_enrollments", ["owner_id"])

    op.create_table(
        "cadence_step_runs",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("enrollment_id", sa.String(), sa.ForeignKey("cadence_enrollments.id", ondelete="CASCADE"), nullable=False),
        sa.Column("step_index", sa.Integer(), nullable=False),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("gmail_message_id", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="pending"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("cadence_step_runs_status_sched_idx", "cadence_step_runs", ["status", "scheduled_at"])
    op.create_index("cadence_step_runs_enrollment_idx", "cadence_step_runs", ["enrollment_id"])


def downgrade() -> None:
    op.drop_index("cadence_step_runs_enrollment_idx", table_name="cadence_step_runs")
    op.drop_index("cadence_step_runs_status_sched_idx", table_name="cadence_step_runs")
    op.drop_table("cadence_step_runs")

    for ix in (
        "cadence_enrollments_owner_idx", "cadence_enrollments_status_idx",
        "cadence_enrollments_lead_idx", "cadence_enrollments_cadence_idx",
    ):
        op.drop_index(ix, table_name="cadence_enrollments")
    op.drop_table("cadence_enrollments")

    op.drop_index("cadences_status_idx", table_name="cadences")
    op.drop_table("cadences")
