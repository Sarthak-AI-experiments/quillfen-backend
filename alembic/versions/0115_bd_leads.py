"""The living sheet: bd_leads + bd_lead_events.

A fresh start for lead generation, shaped like the team's Excel tracker
(every column nullable, no lifecycle) rather than the CRM flow they never
adopted. The old leads/pipeline machinery stays in place untouched for now —
it gets demolished separately once the sheet has survived its adoption test.
"""
from alembic import op
import sqlalchemy as sa

revision = "0115_bd_leads"
down_revision = "0114_interview_gcal_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "bd_leads",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("owner_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("added_on", sa.Date(), nullable=True),
        sa.Column("name", sa.String(), nullable=True),
        sa.Column("designation", sa.String(), nullable=True),
        sa.Column("company", sa.String(), nullable=True),
        sa.Column("location", sa.String(), nullable=True),
        sa.Column("phone", sa.String(), nullable=True),
        sa.Column("email", sa.String(), nullable=True),
        sa.Column("linkedin_url", sa.String(), nullable=True),
        sa.Column("call_status", sa.String(), nullable=True),
        sa.Column("email_status", sa.String(), nullable=True),
        sa.Column("linkedin_status", sa.String(), nullable=True),
        sa.Column("whatsapp_status", sa.String(), nullable=True),
        sa.Column("follow_up_raw", sa.String(), nullable=True),
        sa.Column("follow_up_on", sa.Date(), nullable=True),
        sa.Column("remarks", sa.Text(), nullable=True),
        sa.Column("highlight", sa.String(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.create_index("bd_leads_owner_idx", "bd_leads", ["owner_id"])
    op.create_index("bd_leads_follow_up_idx", "bd_leads", ["follow_up_on"])
    op.create_index("bd_leads_email_idx", "bd_leads", ["email"])
    op.create_table(
        "bd_lead_events",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("lead_id", sa.String(), sa.ForeignKey("bd_leads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("field", sa.String(), nullable=False),
        sa.Column("old_value", sa.Text(), nullable=True),
        sa.Column("new_value", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.create_index("bd_lead_events_lead_idx", "bd_lead_events", ["lead_id", "created_at"])


def downgrade() -> None:
    op.drop_index("bd_lead_events_lead_idx", table_name="bd_lead_events")
    op.drop_table("bd_lead_events")
    for ix in ("bd_leads_email_idx", "bd_leads_follow_up_idx", "bd_leads_owner_idx"):
        op.drop_index(ix, table_name="bd_leads")
    op.drop_table("bd_leads")
