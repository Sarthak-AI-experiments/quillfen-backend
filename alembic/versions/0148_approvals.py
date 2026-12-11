"""Offers and letters: approval before generate (an approver approves — 2026-09-17).

approval_status: null (not requested) | pending | approved | rejected.
Approvals are on when OFFERS_APPROVERS lists at least one email.
"""
from alembic import op
import sqlalchemy as sa

revision = "0148_approvals"
down_revision = "0147_incentive_wording"
branch_labels = None
depends_on = None

COLS = [
    ("approval_status", sa.String(16)), ("approval_requested_at", sa.DateTime(timezone=True)),
    ("approval_requested_by_id", sa.String()), ("approved_by_id", sa.String()),
    ("approved_at", sa.DateTime(timezone=True)), ("approval_note", sa.Text()),
]


def _has_column(table, column):
    return any(c["name"] == column for c in sa.inspect(op.get_bind()).get_columns(table))


def upgrade():
    for table in ("offers", "letters"):
        for name, typ in COLS:
            if not _has_column(table, name):
                op.add_column(table, sa.Column(name, typ))


def downgrade():
    for table in ("offers", "letters"):
        for name, _ in COLS:
            op.drop_column(table, name)
