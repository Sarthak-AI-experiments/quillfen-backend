"""kyc_videos table — browser-captured KYC video stored server-side only.

Phase 3 of onboarding hardening. Runs in parallel to the doc checklist —
nothing in the existing status machine references KYC. HR reviews it from
the admin onboarding detail page.

Revision ID: 0027_kyc_videos
Revises: 0026_onboarding_signatures
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0027_kyc_videos"
down_revision: Union[str, None] = "0026_onboarding_signatures"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "kyc_videos",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("onboarding_id", sa.String(),
                  sa.ForeignKey("onboardings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("candidate_user_id", sa.String(),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("s3_key", sa.String(), nullable=False),
        sa.Column("content_type", sa.String(), nullable=True),
        sa.Column("size", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("snapshot_s3_key", sa.String(), nullable=True),
        sa.Column("capture_ip", sa.String(), nullable=True),
        sa.Column("user_agent", sa.Text(), nullable=True),
        sa.Column("captured_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.func.now()),
        sa.Column("status", sa.String(), nullable=False, server_default="pending_review"),
        sa.Column("reviewer_id", sa.String(),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("current", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.func.now()),
    )
    op.create_index("kyc_videos_onb_idx", "kyc_videos", ["onboarding_id"])
    op.create_index("kyc_videos_status_idx", "kyc_videos", ["status"])
    op.create_index("kyc_videos_current_idx", "kyc_videos", ["onboarding_id", "current"])


def downgrade() -> None:
    op.drop_index("kyc_videos_current_idx", table_name="kyc_videos")
    op.drop_index("kyc_videos_status_idx", table_name="kyc_videos")
    op.drop_index("kyc_videos_onb_idx", table_name="kyc_videos")
    op.drop_table("kyc_videos")
