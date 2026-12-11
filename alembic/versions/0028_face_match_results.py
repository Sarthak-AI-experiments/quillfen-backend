"""face_match_results table — auto face-match runs for video KYC.

Phase 4 of onboarding hardening. HR triggers a comparison of the KYC video
snapshot against the candidate's Aadhaar + PAN ID photos via a Gemini vision
call. Result is advisory: HR records a separate `hr_override` decision so
the model output is never silently overridden.

Revision ID: 0028_face_match_results
Revises: 0027_kyc_videos
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0028_face_match_results"
down_revision: Union[str, None] = "0027_kyc_videos"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "face_match_results",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("onboarding_id", sa.String(),
                  sa.ForeignKey("onboardings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kyc_video_id", sa.String(),
                  sa.ForeignKey("kyc_videos.id", ondelete="SET NULL"), nullable=True),
        sa.Column("aadhaar_doc_id", sa.String(),
                  sa.ForeignKey("onboarding_documents.id", ondelete="SET NULL"), nullable=True),
        sa.Column("pan_doc_id", sa.String(),
                  sa.ForeignKey("onboarding_documents.id", ondelete="SET NULL"), nullable=True),
        sa.Column("kyc_snapshot_s3_key", sa.String(), nullable=True),
        sa.Column("provider", sa.String(), nullable=False, server_default="gemini"),
        sa.Column("model", sa.String(), nullable=True),
        sa.Column("similarity_pct", sa.Float(), nullable=True),
        sa.Column("threshold_used", sa.Float(), nullable=False, server_default="85.0"),
        sa.Column("decision", sa.String(), nullable=False, server_default="indeterminate"),
        sa.Column("rationale", sa.Text(), nullable=True),
        sa.Column("raw_response", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("requested_by_id", sa.String(),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("hr_override", sa.String(), nullable=True),
        sa.Column("hr_note", sa.Text(), nullable=True),
        sa.Column("reviewer_id", sa.String(),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("current", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.func.now()),
    )
    op.create_index("face_match_results_onb_idx", "face_match_results", ["onboarding_id"])
    op.create_index("face_match_results_current_idx", "face_match_results", ["onboarding_id", "current"])
    op.create_index("face_match_results_decision_idx", "face_match_results", ["decision"])


def downgrade() -> None:
    op.drop_index("face_match_results_decision_idx", table_name="face_match_results")
    op.drop_index("face_match_results_current_idx", table_name="face_match_results")
    op.drop_index("face_match_results_onb_idx", table_name="face_match_results")
    op.drop_table("face_match_results")
