"""Vendor reply tokens: hash at rest, and an expiry.

0081 stored `reply_token` in the clear with no expiry. Nothing consumed it yet
(the inbound reader is Phase 3), so this tightens it before it ever becomes a
live credential:

  - store sha256(token) instead of the token, so a database dump can't be
    turned into a working reply address — same rule as screening_tokens;
  - add reply_expires_at, so a reply address stops working. Without it, an
    address printed in an old email would grant attachment rights to a
    requirement forever.

The token itself stays a short opaque string rather than a JWT because it has
to fit inside an email local part (jd-{token}@reply.example.com), which
is why expiry lives on the row rather than inside the token.
"""
from alembic import op
import sqlalchemy as sa

revision = "0082_vendor_reply_token_expiry"
down_revision = "0081_vendor_shares"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("jd_vendor_shares", sa.Column("reply_expires_at", sa.DateTime(timezone=True), nullable=True))
    # Rename rather than drop+add: keeps any existing row's uniqueness intact.
    # Values become stale hashes of nothing, which is correct — a pre-expiry
    # token was never usable anyway, since nothing read it.
    op.alter_column("jd_vendor_shares", "reply_token", new_column_name="reply_token_hash")


def downgrade() -> None:
    op.alter_column("jd_vendor_shares", "reply_token_hash", new_column_name="reply_token")
    op.drop_column("jd_vendor_shares", "reply_expires_at")
