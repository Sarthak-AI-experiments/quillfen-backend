"""Extend `documents` with sales document type/version/status workflow.

Reuses the existing polymorphic `documents` table (entity_type='opportunity').
All new columns are nullable/defaulted so existing document rows (resumes,
onboarding docs, etc.) are unaffected — a row is a sales document when
`doc_type` is set.

Columns added:
  - doc_type : proposal | sow | profile_pack | agreement
  - version  : integer, defaults to 1
  - status   : draft | sent | viewed | signed | declined (default 'draft')
  - sent_at  : timestamp the doc was sent
  - signed_at: timestamp the doc was signed

Revision ID: 0057_documents_versioning
Revises: 0056_activities_sales_touch
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0057_documents_versioning"
down_revision: Union[str, None] = "0056_activities_sales_touch"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


DOC_TYPES = ("proposal", "sow", "profile_pack", "agreement")
DOC_STATUSES = ("draft", "sent", "viewed", "signed", "declined")


def upgrade() -> None:
    op.add_column("documents", sa.Column("doc_type", sa.String(), nullable=True))
    op.add_column("documents", sa.Column("version", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("documents", sa.Column("status", sa.String(), nullable=True))
    op.add_column("documents", sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("documents", sa.Column("signed_at", sa.DateTime(timezone=True), nullable=True))

    op.create_check_constraint(
        "documents_doc_type_check", "documents",
        "doc_type IS NULL OR doc_type IN (%s)" % ", ".join("'%s'" % d for d in DOC_TYPES),
    )
    op.create_check_constraint(
        "documents_status_check", "documents",
        "status IS NULL OR status IN (%s)" % ", ".join("'%s'" % s for s in DOC_STATUSES),
    )

    op.create_index(
        "documents_opportunity_doc_idx", "documents",
        ["entity_id", "doc_type", "version"],
        postgresql_where=sa.text("doc_type IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("documents_opportunity_doc_idx", table_name="documents")
    op.drop_constraint("documents_status_check", "documents", type_="check")
    op.drop_constraint("documents_doc_type_check", "documents", type_="check")
    op.drop_column("documents", "signed_at")
    op.drop_column("documents", "sent_at")
    op.drop_column("documents", "status")
    op.drop_column("documents", "version")
    op.drop_column("documents", "doc_type")
