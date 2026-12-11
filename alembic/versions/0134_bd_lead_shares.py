"""Share a lead with colleagues — parallel work on one row.

Assign moves ownership; share keeps the owner and lets named team members
see and edit the same lead. A row per (lead, person), with who shared it and
an optional note. Nothing changes on bd_leads itself, so archive, convert and
the digest keep counting for the owner.
"""
from alembic import op
import sqlalchemy as sa

revision = "0134_bd_lead_shares"
down_revision = "0133_outreach_p1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "bd_lead_shares",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("lead_id", sa.String(), sa.ForeignKey("bd_leads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("shared_by", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("lead_id", "user_id", name="bd_lead_shares_lead_user_uniq"),
    )
    op.create_index("bd_lead_shares_user_idx", "bd_lead_shares", ["user_id"])


def downgrade() -> None:
    op.drop_index("bd_lead_shares_user_idx", table_name="bd_lead_shares")
    op.drop_table("bd_lead_shares")
