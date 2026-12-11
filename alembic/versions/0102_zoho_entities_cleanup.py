"""Drop the Zoho-style entities: leave_policies, comp_off_credits, L2 columns.

Satish, 2026-08-30: "Team already tried earlier building the Zoho style
module so don't want those entities anywhere now." Approvals are single-step
(manager, with HR able to decide anything — Q4); comp-off and the per-step
workflow engine had no users and no UI. Data verified droppable before this
migration: zero pending L2 requests, zero comp-off references, empty
comp_off_credits; the 4 leave_policies rows were config for the dead engine.
"""
from alembic import op
import sqlalchemy as sa

revision = "0102_zoho_entities_cleanup"
down_revision = "0101_attendance_carried"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_index("leave_requests_l2_idx", table_name="leave_requests")
    op.drop_column("leave_requests", "comp_off_credit_id")
    op.drop_column("leave_requests", "l2_approver_id")
    op.drop_column("leave_requests", "requires_l2")
    op.drop_table("comp_off_credits")
    op.drop_table("leave_policies")


def downgrade() -> None:
    # Recreates the SCHEMA only — the data was verifiably dead when dropped
    # (zero pending L2, zero comp-off refs, empty credits, 4 stale policy
    # config rows). CI validates downgrade base, so this must be runnable;
    # the entities stay gone by decision, not by accident.
    op.create_table(
        "leave_policies",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("leave_type_id", sa.String(), sa.ForeignKey("leave_types.id", ondelete="CASCADE"), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("auto_approve", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("l1_approver_kind", sa.String(), nullable=True),
        sa.Column("l1_approver_user_id", sa.String(), nullable=True),
        sa.Column("l1_approver_profile", sa.String(), nullable=True),
        sa.Column("l2_required", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("l2_threshold_days", sa.Float(), nullable=True),
        sa.Column("l2_approver_kind", sa.String(), nullable=True),
        sa.Column("l2_approver_user_id", sa.String(), nullable=True),
        sa.Column("l2_approver_profile", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "comp_off_credits",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("earned_for_date", sa.Date(), nullable=True),
        sa.Column("days", sa.Float(), nullable=False, server_default="1"),
        sa.Column("expires_on", sa.Date(), nullable=True),
        sa.Column("consumed", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    # Indexes 0010's own downgrade expects to drop — recreate faithfully.
    op.create_index("leave_policies_type_idx", "leave_policies", ["leave_type_id"])
    op.create_index("comp_off_user_idx", "comp_off_credits", ["user_id"])
    op.create_index("comp_off_consumed_idx", "comp_off_credits", ["consumed"])
    op.add_column("leave_requests", sa.Column("requires_l2", sa.Boolean(), nullable=False, server_default=sa.text("false")))
    op.add_column("leave_requests", sa.Column("l2_approver_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True))
    op.add_column("leave_requests", sa.Column("comp_off_credit_id", sa.String(), sa.ForeignKey("comp_off_credits.id", ondelete="SET NULL"), nullable=True))
    op.create_index("leave_requests_l2_idx", "leave_requests", ["l2_approver_id"])
