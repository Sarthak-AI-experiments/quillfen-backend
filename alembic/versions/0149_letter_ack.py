"""Letters: acknowledgement link (appointment accept / increment acknowledge) with email OTP."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0149_letter_ack"
down_revision = "0148_approvals"
branch_labels = None
depends_on = None

COLS = [("ack_token_hash", sa.String(64)), ("ack_token_expires_at", sa.DateTime(timezone=True)), ("opened_at", sa.DateTime(timezone=True)),
        ("acknowledged_at", sa.DateTime(timezone=True)), ("ack_response", postgresql.JSONB()), ("otp_hash", sa.String(64)),
        ("otp_expires_at", sa.DateTime(timezone=True)), ("otp_attempts", sa.Integer())]


def _has_column(table, column):
    return any(c["name"] == column for c in sa.inspect(op.get_bind()).get_columns(table))


def upgrade():
    for name, typ in COLS:
        if not _has_column("letters", name):
            op.add_column("letters", sa.Column(name, typ, nullable=False, server_default="0") if name == "otp_attempts" else sa.Column(name, typ))


def downgrade():
    for name, _ in COLS:
        op.drop_column("letters", name)
