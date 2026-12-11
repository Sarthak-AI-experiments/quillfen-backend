"""phase 6: conversions

Revision ID: 0007_phase6
Revises: 0006_phase5
Create Date: 2026-05-01
"""
from typing import Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0007_phase6"
down_revision: Union[str, None] = "0006_phase5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "conversions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("lead_id", sa.String(), sa.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("conversion_type", sa.String(), nullable=False),
        sa.Column("value", sa.Numeric(18, 2), nullable=True),
        sa.Column("currency", sa.String(3), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("cadence_enrollment_id", sa.String(), sa.ForeignKey("cadence_enrollments.id"), nullable=True),
        sa.Column("converted_by", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("custom_fields", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("conversions_lead_idx", "conversions", ["lead_id", "occurred_at"])
    op.create_index("conversions_type_idx", "conversions", ["conversion_type", "occurred_at"])
    op.create_index("conversions_occurred_at_idx", "conversions", ["occurred_at"])
    op.create_index("conversions_converted_by_idx", "conversions", ["converted_by"])
    op.create_index("conversions_custom_fields_gin_idx", "conversions", ["custom_fields"], postgresql_using="gin")


def downgrade() -> None:
    for ix in (
        "conversions_custom_fields_gin_idx",
        "conversions_converted_by_idx",
        "conversions_occurred_at_idx",
        "conversions_type_idx",
        "conversions_lead_idx",
    ):
        op.drop_index(ix, table_name="conversions")
    op.drop_table("conversions")
