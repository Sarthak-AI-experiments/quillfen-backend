"""Confidential SOW access codes on users (2026-09-22). Idempotent."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0156_sow_access_codes"
down_revision = "0155_public_apply"
branch_labels = None
depends_on = None


def _has(col):
    return col in {c["name"] for c in inspect(op.get_bind()).get_columns("users")}


def upgrade():
    if not _has("sow_code_hash"):
        op.add_column("users", sa.Column("sow_code_hash", sa.String(64), nullable=True))
    if not _has("sow_code_expires_at"):
        op.add_column("users", sa.Column("sow_code_expires_at", sa.DateTime(timezone=True), nullable=True))
    if not _has("sow_code_attempts"):
        op.add_column("users", sa.Column("sow_code_attempts", sa.Integer(), nullable=False, server_default="0"))


def downgrade():
    for c in ("sow_code_attempts", "sow_code_expires_at", "sow_code_hash"):
        op.drop_column("users", c)
