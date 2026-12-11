"""resources + resource_events — the roster that replaces Notion/Sheets.

Bench-to-Billing step 3 (Satish, 2026-08-30). Human states training|bench
only; Client-Interview and Deployed derive from live submissions and
deployments at read time. Exclusion is archive-with-reason, reversible.
"""
from alembic import op
import sqlalchemy as sa

revision = "0103_resources"
down_revision = "0102_zoho_entities_cleanup"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "resources",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("candidate_id", sa.String(), sa.ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("state", sa.String(), nullable=False, server_default="training"),
        sa.Column("state_since", sa.Date(), nullable=False, server_default=sa.func.current_date()),
        sa.Column("excluded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("excluded_reason", sa.Text(), nullable=True),
        sa.Column("added_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "resource_events",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("resource_id", sa.String(), sa.ForeignKey("resources.id", ondelete="CASCADE"), nullable=False),
        sa.Column("event", sa.String(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("actor_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("resource_events_resource_idx", "resource_events", ["resource_id"])


def downgrade() -> None:
    op.drop_index("resource_events_resource_idx", table_name="resource_events")
    op.drop_table("resource_events")
    op.drop_table("resources")
