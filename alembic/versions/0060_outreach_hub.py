"""Outreach Hub (M3): templates, sequence enrollments, send-window overrides.

New tables:
  - templates: versioned email/call scripts. status draft|approved|archived;
    structural edits & approval gated to BD_HEAD at the API layer. Personalisation
    tokens {{first_name}} {{designation}} {{account}} {{opening_line}}.
  - sequence_enrollments: the Day-4/8/12 task sequence state per lead. One active
    enrollment per lead; tracks current step + the open task it spawned.
  - send_window_overrides: append-only log of sends made outside the approved
    Tue–Thu / 09:30–11:00 / 14:00–15:30 windows (AUT-12 compliance report).

Revision ID: 0060_outreach_hub
Revises: 0059_account_segment_fields
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0060_outreach_hub"
down_revision: Union[str, None] = "0059_account_segment_fields"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


TEMPLATE_KINDS = ("email", "call_script")
TEMPLATE_STATUSES = ("draft", "approved", "archived")
SEQ_STATUSES = ("active", "completed", "stopped", "parked")


def upgrade() -> None:
    op.create_table(
        "templates",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False, server_default="email"),  # email|call_script
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        # Groups all versions of one logical template; v1's own id by default.
        sa.Column("family_id", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="draft"),
        sa.Column("subject", sa.Text(), nullable=True),   # email only
        sa.Column("body", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_by", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("approved_by", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("kind IN ('email','call_script')", name="templates_kind_check"),
        sa.CheckConstraint("status IN ('draft','approved','archived')", name="templates_status_check"),
        sa.UniqueConstraint("family_id", "version", name="templates_family_version_uniq"),
    )
    op.create_index("templates_family_idx", "templates", ["family_id"])
    op.create_index("templates_status_idx", "templates", ["status"])

    op.create_table(
        "sequence_enrollments",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("lead_id", sa.String(), sa.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("owner_id", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("contact_id", sa.String(), sa.ForeignKey("company_contacts.id", ondelete="SET NULL"), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="active"),
        # step 0 = first outreach done; 1 = Day-4; 2 = Day-8; 3 = Day-12.
        sa.Column("current_step", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("current_task_id", sa.String(), sa.ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("last_step_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("status IN ('active','completed','stopped','parked')", name="sequence_enrollments_status_check"),
    )
    op.create_index("sequence_enrollments_lead_idx", "sequence_enrollments", ["lead_id"])
    op.create_index("sequence_enrollments_status_idx", "sequence_enrollments", ["status"])
    op.create_index("sequence_enrollments_owner_idx", "sequence_enrollments", ["owner_id"])

    op.create_table(
        "send_window_overrides",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("lead_id", sa.String(), sa.ForeignKey("leads.id", ondelete="SET NULL"), nullable=True),
        sa.Column("contact_id", sa.String(), sa.ForeignKey("company_contacts.id", ondelete="SET NULL"), nullable=True),
        sa.Column("channel", sa.String(), nullable=True),   # email|call|linkedin_touch
        sa.Column("override_reason", sa.Text(), nullable=False),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("contact_timezone", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("send_window_overrides_user_idx", "send_window_overrides", ["user_id", "attempted_at"])


def downgrade() -> None:
    op.drop_index("send_window_overrides_user_idx", table_name="send_window_overrides")
    op.drop_table("send_window_overrides")

    op.drop_index("sequence_enrollments_owner_idx", table_name="sequence_enrollments")
    op.drop_index("sequence_enrollments_status_idx", table_name="sequence_enrollments")
    op.drop_index("sequence_enrollments_lead_idx", table_name="sequence_enrollments")
    op.drop_table("sequence_enrollments")

    op.drop_index("templates_status_idx", table_name="templates")
    op.drop_index("templates_family_idx", table_name="templates")
    op.drop_table("templates")
