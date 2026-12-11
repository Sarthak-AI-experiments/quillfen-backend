"""Offers Phase 2: send to candidate, accept/decline link, reminders.

- sent_at / sent_to / accept_token_hash / accept_token_expires_at — the
  candidate link (hash only; exp kept so a resend re-mints the same link)
- opened_at — first time the candidate opened the page
- response JSONB — {decision, typed_name, email, at, ip, user_agent}
- otp_hash / otp_expires_at / otp_attempts — email OTP before responding
- last_reminder_at — the T-2 reminder went out
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0142_offers_send"
down_revision = "0141_recruiter_no_companies_view"
branch_labels = None
depends_on = None


def _has_table(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def _has_column(table: str, column: str) -> bool:
    return any(c["name"] == column for c in sa.inspect(op.get_bind()).get_columns(table))


def upgrade():
    for col in (
        sa.Column("sent_at", sa.DateTime(timezone=True)),
        sa.Column("sent_to", sa.String(200)),
        sa.Column("accept_token_hash", sa.String(64)),
        sa.Column("accept_token_expires_at", sa.DateTime(timezone=True)),
        sa.Column("opened_at", sa.DateTime(timezone=True)),
        sa.Column("response", postgresql.JSONB()),
        sa.Column("otp_hash", sa.String(64)),
        sa.Column("otp_expires_at", sa.DateTime(timezone=True)),
        sa.Column("otp_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_reminder_at", sa.DateTime(timezone=True)),
    ):
        if not _has_column("offers", col.name):   # idempotent: an aborted deploy may already have applied this
            op.add_column("offers", col)


def downgrade():
    for name in ("last_reminder_at", "otp_attempts", "otp_expires_at", "otp_hash", "response", "opened_at",
                 "accept_token_expires_at", "accept_token_hash", "sent_to", "sent_at"):
        op.drop_column("offers", name)
