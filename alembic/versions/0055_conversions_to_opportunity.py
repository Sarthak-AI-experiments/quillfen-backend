"""Reshape `conversions` into the Opportunity deal entity.

Per discovery decisions (Q2/Q3) the `conversions` table is literally
repurposed into the stateful Opportunity deal record (one row = one deal with a
current `state`), NOT a parallel table. Existing `conversions` rows are
disposable (dev data) and are TRUNCATEd. Per-state history now lives in the
immutable `state_transitions` table (added in 0058).

Preserved columns: id, lead_id (NOT NULL, 1:1 originating lead), converted_by,
cadence_enrollment_id (cadence attribution), custom_fields, deleted_at,
created_at.

Removed: conversion_type (replaced by `state` + `probability`).
Renamed:  value -> estimated_value.
Added:    state, account_id, requirement_summary, roles_required (JSONB),
          engagement_model, probability, expected_close_date, loss_reason,
          updated_at.

Revision ID: 0055_conversions_to_opportunity
Revises: 0054_contacts_sales_fields
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0055_conversions_to_opportunity"
down_revision: Union[str, None] = "0054_contacts_sales_fields"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


OPP_STATES = ("MEETING_SCHEDULED", "PROPOSAL_SENT", "NEGOTIATION", "CLOSED_WON", "CLOSED_LOST", "DISQUALIFIED")
ENGAGEMENT_MODELS = ("onsite", "remote", "hybrid")
LOSS_REASONS = ("price", "timing", "competitor", "no_budget", "no_decision", "lost_to_internal", "other")


def upgrade() -> None:
    # Disposable event-log rows; reshape into a deal record from empty.
    op.execute("TRUNCATE TABLE conversions")

    # Old type index + column go away.
    op.drop_index("conversions_type_idx", table_name="conversions")
    op.drop_column("conversions", "conversion_type")
    op.drop_column("conversions", "occurred_at")

    # value -> estimated_value
    op.alter_column("conversions", "value", new_column_name="estimated_value")

    # New deal fields.
    op.add_column("conversions", sa.Column("state", sa.String(), nullable=False, server_default="MEETING_SCHEDULED"))
    op.add_column("conversions", sa.Column("account_id", sa.String(), nullable=True))
    op.add_column("conversions", sa.Column("requirement_summary", sa.Text(), nullable=True))
    op.add_column("conversions", sa.Column("roles_required", sa.dialects.postgresql.JSONB(), nullable=True))
    op.add_column("conversions", sa.Column("engagement_model", sa.String(), nullable=True))
    op.add_column("conversions", sa.Column("probability", sa.Integer(), nullable=False, server_default="30"))
    op.add_column("conversions", sa.Column("expected_close_date", sa.Date(), nullable=True))
    op.add_column("conversions", sa.Column("loss_reason", sa.String(), nullable=True))
    op.add_column(
        "conversions",
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )

    op.create_foreign_key(
        "conversions_account_id_fkey", "conversions", "companies",
        ["account_id"], ["id"], ondelete="SET NULL",
    )

    op.create_check_constraint(
        "conversions_state_check", "conversions",
        "state IN (%s)" % ", ".join("'%s'" % s for s in OPP_STATES),
    )
    op.create_check_constraint(
        "conversions_engagement_model_check", "conversions",
        "engagement_model IS NULL OR engagement_model IN (%s)"
        % ", ".join("'%s'" % s for s in ENGAGEMENT_MODELS),
    )
    op.create_check_constraint(
        "conversions_loss_reason_check", "conversions",
        "loss_reason IS NULL OR loss_reason IN (%s)"
        % ", ".join("'%s'" % s for s in LOSS_REASONS),
    )

    op.create_index("conversions_state_idx", "conversions", ["state"])
    op.create_index("conversions_account_idx", "conversions", ["account_id"])
    op.create_index("conversions_expected_close_idx", "conversions", ["expected_close_date"])
    # Recreate the per-lead index in its new single-column form (the original
    # (lead_id, occurred_at) index was implicitly dropped with the occurred_at
    # column above). Matches Opportunity.__table_args__.
    op.create_index("conversions_lead_idx", "conversions", ["lead_id"])


def downgrade() -> None:
    op.execute("TRUNCATE TABLE conversions")

    op.drop_index("conversions_expected_close_idx", table_name="conversions")
    op.drop_index("conversions_account_idx", table_name="conversions")
    op.drop_index("conversions_state_idx", table_name="conversions")
    # Drop the new single-column lead index; the original (lead_id, occurred_at)
    # form is recreated below once occurred_at is restored.
    op.drop_index("conversions_lead_idx", table_name="conversions")

    op.drop_constraint("conversions_loss_reason_check", "conversions", type_="check")
    op.drop_constraint("conversions_engagement_model_check", "conversions", type_="check")
    op.drop_constraint("conversions_state_check", "conversions", type_="check")
    op.drop_constraint("conversions_account_id_fkey", "conversions", type_="foreignkey")

    op.drop_column("conversions", "updated_at")
    op.drop_column("conversions", "loss_reason")
    op.drop_column("conversions", "expected_close_date")
    op.drop_column("conversions", "probability")
    op.drop_column("conversions", "engagement_model")
    op.drop_column("conversions", "roles_required")
    op.drop_column("conversions", "requirement_summary")
    op.drop_column("conversions", "account_id")
    op.drop_column("conversions", "state")

    op.alter_column("conversions", "estimated_value", new_column_name="value")

    op.add_column(
        "conversions",
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.add_column("conversions", sa.Column("conversion_type", sa.String(), nullable=False, server_default="custom"))

    # Restore ALL original (0007) indexes that the upgrade removed — directly
    # (conversions_type_idx) or implicitly when the occurred_at column was
    # dropped (conversions_lead_idx on (lead_id, occurred_at) and
    # conversions_occurred_at_idx). Without these, rolling further back to 0007
    # fails when it tries to drop them.
    op.create_index("conversions_lead_idx", "conversions", ["lead_id", "occurred_at"])
    op.create_index("conversions_type_idx", "conversions", ["conversion_type", "occurred_at"])
    op.create_index("conversions_occurred_at_idx", "conversions", ["occurred_at"])
