"""Pipeline + Documents (M4/M6): handover checklists + profile-pack tracker.

New tables:
  - handover_checklists: one row generated when an opportunity reaches
    CLOSED_WON (AUT-10). Captures requirement summary, agreed terms, onboarding
    date; commercial fields on the opportunity are locked once won.
  - profile_pack_items: tracks which candidate profiles were sent to a client
    on an opportunity, when, and the per-profile feedback. SLA timer runs
    24–48h from the discovery meeting.

Document type/version/status columns already exist on `documents` (added in
0057); no schema change needed there for M6.

Revision ID: 0062_pipeline_documents
Revises: 0061_dept_wall
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0062_pipeline_documents"
down_revision: Union[str, None] = "0061_dept_wall"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


PACK_STATUSES = ("sent", "shortlisted", "rejected", "interview", "feedback_pending")


def upgrade() -> None:
    op.create_table(
        "handover_checklists",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("opportunity_id", sa.String(),
                  sa.ForeignKey("conversions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("requirement_summary", sa.Text(), nullable=True),
        sa.Column("agreed_terms", sa.Text(), nullable=True),
        sa.Column("onboarding_date", sa.Date(), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="open"),  # open|in_progress|done
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("opportunity_id", name="handover_checklists_opp_uniq"),
    )
    op.create_index("handover_checklists_opp_idx", "handover_checklists", ["opportunity_id"])

    op.create_table(
        "profile_pack_items",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("opportunity_id", sa.String(),
                  sa.ForeignKey("conversions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("candidate_id", sa.String(),
                  sa.ForeignKey("candidates.id", ondelete="SET NULL"), nullable=True),
        sa.Column("candidate_name", sa.String(), nullable=True),  # snapshot / free-text
        sa.Column("status", sa.String(), nullable=False, server_default="sent"),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        # SLA timer anchor: the discovery meeting time (profiles due 24–48h after).
        sa.Column("discovery_meeting_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("client_feedback", sa.Text(), nullable=True),
        sa.Column("feedback_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint(
            "status IN ('sent','shortlisted','rejected','interview','feedback_pending')",
            name="profile_pack_items_status_check",
        ),
    )
    op.create_index("profile_pack_items_opp_idx", "profile_pack_items", ["opportunity_id"])
    op.create_index("profile_pack_items_candidate_idx", "profile_pack_items", ["candidate_id"])


def downgrade() -> None:
    op.drop_index("profile_pack_items_candidate_idx", table_name="profile_pack_items")
    op.drop_index("profile_pack_items_opp_idx", table_name="profile_pack_items")
    op.drop_table("profile_pack_items")
    op.drop_index("handover_checklists_opp_idx", table_name="handover_checklists")
    op.drop_table("handover_checklists")
