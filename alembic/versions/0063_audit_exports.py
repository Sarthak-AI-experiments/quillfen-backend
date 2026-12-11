"""Audit: bulk-export log (M8).

`audit_exports` records every bulk export (BD_HEAD/ADMIN only per the permission
matrix): who, when, which entity/scope, row count, and the filter used. The
per-entity field-level audit trail (who/when/before-after JSON) already lives in
the `activities` table via diff payloads, so no new table is needed for that.

Revision ID: 0063_audit_exports
Revises: 0062_pipeline_documents
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0063_audit_exports"
down_revision: Union[str, None] = "0062_pipeline_documents"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "audit_exports",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("entity", sa.String(), nullable=False),       # leads|opportunities|...
        sa.Column("fmt", sa.String(), nullable=False, server_default="csv"),
        sa.Column("row_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("filters", sa.dialects.postgresql.JSONB(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("audit_exports_user_idx", "audit_exports", ["user_id", "created_at"])
    op.create_index("audit_exports_entity_idx", "audit_exports", ["entity", "created_at"])


def downgrade() -> None:
    op.drop_index("audit_exports_entity_idx", table_name="audit_exports")
    op.drop_index("audit_exports_user_idx", table_name="audit_exports")
    op.drop_table("audit_exports")
