"""Outreach from the sheet: guardrail ledger + per-send From override.

bd_outreach_sends counts the daily per-BD cap and the same-template-14-day
rule; email_outbox gains from_name/from_email so outreach goes out as the
BD's name via the product identity (one@) with replies to the team inbox
(bd@) — the product owner's sender decision, 2026-08-31.
"""
from alembic import op
import sqlalchemy as sa

revision = "0118_bd_outreach"
down_revision = "0117_bd_leads_sample_data"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("email_outbox", sa.Column("from_name", sa.String(), nullable=True))
    op.add_column("email_outbox", sa.Column("from_email", sa.String(), nullable=True))
    op.create_table(
        "bd_outreach_sends",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("lead_id", sa.String(), sa.ForeignKey("bd_leads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("template_family_id", sa.String(), nullable=True),
        sa.Column("subject", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.create_index("bd_outreach_lead_idx", "bd_outreach_sends", ["lead_id", "created_at"])
    op.create_index("bd_outreach_user_idx", "bd_outreach_sends", ["user_id", "created_at"])


def downgrade() -> None:
    op.drop_index("bd_outreach_user_idx", table_name="bd_outreach_sends")
    op.drop_index("bd_outreach_lead_idx", table_name="bd_outreach_sends")
    op.drop_table("bd_outreach_sends")
    op.drop_column("email_outbox", "from_email")
    op.drop_column("email_outbox", "from_name")
