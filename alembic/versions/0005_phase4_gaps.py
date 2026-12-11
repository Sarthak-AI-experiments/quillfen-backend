"""phase 4 gap fixes: message_attachments, meeting external organizer flags

Revision ID: 0005_phase4_gaps
Revises: 0004_phase4
Create Date: 2026-05-01
"""
from typing import Union
from alembic import op
import sqlalchemy as sa

revision: str = "0005_phase4_gaps"
down_revision: Union[str, None] = "0004_phase4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "message_attachments",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("message_id", sa.String(), sa.ForeignKey("messages.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("content_type", sa.String(), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("s3_key", sa.String(), nullable=False),
        sa.Column("gmail_attachment_id", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("message_attachments_message_idx", "message_attachments", ["message_id"])

    op.add_column("meetings", sa.Column(
        "is_external", sa.Boolean(), nullable=False, server_default=sa.text("false"),
    ))
    op.add_column("meetings", sa.Column("external_organizer_email", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("meetings", "external_organizer_email")
    op.drop_column("meetings", "is_external")
    op.drop_index("message_attachments_message_idx", table_name="message_attachments")
    op.drop_table("message_attachments")
