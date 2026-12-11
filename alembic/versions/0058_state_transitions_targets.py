"""Immutable state_transitions log + configurable kpi_targets (seeded).

`state_transitions`: every permitted state-machine transition (on a lead or an
opportunity) writes one immutable row here — the audit spine the dashboards
(M7) compute from. Follows the repo's append-only "step" table pattern.

`kpi_targets`: admin-configurable benchmark numbers used by the dashboards.
Seeded with the spec defaults so M7 has data on day one. Keyed by
(role_view, metric).

Revision ID: 0058_state_transitions_targets
Revises: 0057_documents_versioning
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0058_state_transitions_targets"
down_revision: Union[str, None] = "0057_documents_versioning"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# (role_view, metric, target_low, target_high, unit, period)
SEED_TARGETS = [
    ("LEAD_GEN", "leads_per_week", 20, 30, "count", "week"),
    ("LEAD_GEN", "emails_per_week", 60, 80, "count", "week"),
    ("LEAD_GEN", "reply_rate_pct", 5, 8, "percent", "week"),
    ("BDM", "dials_per_day", 15, 20, "count", "day"),
    ("BDM", "connect_rate_pct", 10, 15, "percent", "day"),
    ("BDM", "meetings_per_week", 3, 5, "count", "week"),
    ("BD_HEAD", "closures_per_month", 2, 4, "count", "month"),
    ("BD_HEAD", "proposal_to_close_pct", 25, 30, "percent", "month"),
]


def upgrade() -> None:
    op.create_table(
        "state_transitions",
        sa.Column("id", sa.String(), primary_key=True),
        # 'lead' | 'opportunity'
        sa.Column("entity_type", sa.String(), nullable=False),
        sa.Column("entity_id", sa.String(), nullable=False),
        sa.Column("from_state", sa.String(), nullable=True),   # null on creation
        sa.Column("to_state", sa.String(), nullable=False),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("reason", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index(
        "state_transitions_entity_idx", "state_transitions",
        ["entity_type", "entity_id", "created_at"],
    )
    op.create_index("state_transitions_to_state_idx", "state_transitions", ["to_state", "created_at"])
    op.create_index("state_transitions_user_idx", "state_transitions", ["user_id", "created_at"])

    op.create_table(
        "kpi_targets",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("role_view", sa.String(), nullable=False),   # LEAD_GEN | BDM | BD_HEAD
        sa.Column("metric", sa.String(), nullable=False),
        sa.Column("target_low", sa.Numeric(18, 2), nullable=True),
        sa.Column("target_high", sa.Numeric(18, 2), nullable=True),
        sa.Column("unit", sa.String(), nullable=False, server_default="count"),    # count | percent
        sa.Column("period", sa.String(), nullable=False, server_default="week"),   # day | week | month
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("role_view", "metric", name="kpi_targets_role_metric_uniq"),
    )

    kpi = sa.table(
        "kpi_targets",
        sa.column("id", sa.String),
        sa.column("role_view", sa.String),
        sa.column("metric", sa.String),
        sa.column("target_low", sa.Numeric),
        sa.column("target_high", sa.Numeric),
        sa.column("unit", sa.String),
        sa.column("period", sa.String),
    )
    op.bulk_insert(
        kpi,
        [
            {
                "id": f"seed-{role}-{metric}",
                "role_view": role, "metric": metric,
                "target_low": low, "target_high": high,
                "unit": unit, "period": period,
            }
            for (role, metric, low, high, unit, period) in SEED_TARGETS
        ],
    )


def downgrade() -> None:
    op.drop_table("kpi_targets")
    op.drop_index("state_transitions_user_idx", table_name="state_transitions")
    op.drop_index("state_transitions_to_state_idx", table_name="state_transitions")
    op.drop_index("state_transitions_entity_idx", table_name="state_transitions")
    op.drop_table("state_transitions")
