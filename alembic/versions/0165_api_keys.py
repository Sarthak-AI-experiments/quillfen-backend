"""Partner API (/api/v1): API keys, idempotency, external ids, replaced sessions.

LEJC schedules practice calls from their own app (2026-12-03). Their backend
holds a key, creates sessions against our requirements, and reads the report
back. Nothing in the engine changes — these columns only let a caller be
recognised, a person be matched by the partner's own id, and a re-run with a
different round point back at the call it replaced.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0165_api_keys"
down_revision = "0164_offer_agreement"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "api_keys",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        # First characters of the key, for the admin list only ("bk_live_3f8a…").
        sa.Column("key_prefix", sa.String(), nullable=False),
        # sha256 of the key. The key itself is shown once, at creation.
        sa.Column("key_hash", sa.String(), nullable=False, unique=True),
        sa.Column("scopes", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("created_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )
    # One response per (key, Idempotency-Key): a retried POST gets the same
    # answer instead of a second session.
    op.create_table(
        "api_idempotency",
        sa.Column("api_key_id", sa.String(), sa.ForeignKey("api_keys.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("idem_key", sa.String(), primary_key=True),
        sa.Column("request_hash", sa.String(), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=False),
        sa.Column("body", postgresql.JSONB(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    # The partner's own id for a person (LEJC: the account email). Matched
    # before email and phone, so a renamed or re-numbered person stays one record.
    op.add_column("candidates", sa.Column("external_id", sa.String(), nullable=True))
    op.create_index("ix_candidates_external_id", "candidates", ["external_id"])
    op.add_column("screening_sessions",
                  sa.Column("api_key_id", sa.String(), sa.ForeignKey("api_keys.id", ondelete="SET NULL"), nullable=True))
    op.create_index("ix_screening_sessions_api_key_id", "screening_sessions", ["api_key_id"])
    op.add_column("screening_sessions",
                  sa.Column("replaces_session_id", sa.String(),
                            sa.ForeignKey("screening_sessions.id", ondelete="SET NULL"), nullable=True))


def downgrade() -> None:
    op.drop_column("screening_sessions", "replaces_session_id")
    op.drop_index("ix_screening_sessions_api_key_id", table_name="screening_sessions")
    op.drop_column("screening_sessions", "api_key_id")
    op.drop_index("ix_candidates_external_id", table_name="candidates")
    op.drop_column("candidates", "external_id")
    op.drop_table("api_idempotency")
    op.drop_table("api_keys")
