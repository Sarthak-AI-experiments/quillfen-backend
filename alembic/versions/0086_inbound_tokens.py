"""Tokens that make a reply address actionable.

Generalises the vendor reply token so one mailbox can serve many actions. The
vendor tokens stay on jd_vendor_shares.reply_token_hash — they work, and moving
a live auth path onto a new table to share code is how quiet breakage happens.

No data migration: this table starts empty and fills as notifications mint
tokens.
"""
from alembic import op
import sqlalchemy as sa

revision = "0086_inbound_tokens"
down_revision = "0085_duplicate_detection"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "inbound_tokens",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("purpose", sa.String(), nullable=False),
        sa.Column("token_hash", sa.String(), nullable=False),
        sa.Column("entity_type", sa.String(), nullable=False),
        sa.Column("entity_id", sa.String(), nullable=False),
        sa.Column("actor_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
        sa.Column("context", sa.String(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_unique_constraint("inbound_tokens_token_key", "inbound_tokens", ["token_hash"])
    op.create_index("inbound_tokens_purpose_idx", "inbound_tokens", ["purpose"])
    op.create_index("inbound_tokens_entity_idx", "inbound_tokens", ["entity_type", "entity_id"])


def downgrade() -> None:
    op.drop_index("inbound_tokens_entity_idx", table_name="inbound_tokens")
    op.drop_index("inbound_tokens_purpose_idx", table_name="inbound_tokens")
    op.drop_constraint("inbound_tokens_token_key", "inbound_tokens", type_="unique")
    op.drop_table("inbound_tokens")
