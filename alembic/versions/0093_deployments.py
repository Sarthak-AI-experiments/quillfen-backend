"""Vendor deployments — one row per person per deployment.

The object the app never had. Selection stamped decided_at, filled the
requirement and notified the team; nothing recorded that a person is now
working, from when, at what rate, or when it ends. Bench/Deployed reads
users.is_on_bench, which covers only Acme's own employees, so vendor
contractors were invisible.

previous_deployment_id is what makes an extension a NEW deployment rather than
an edit: a signed SOW must never be amended, so every change of circumstances
produces a fresh row linked to the one it follows.
"""
from alembic import op
import sqlalchemy as sa

revision = "0093_deployments"
down_revision = "0092_outbox_attachments"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "deployments",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "vendor_company_id", sa.String(),
            sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column(
            "candidate_id", sa.String(),
            sa.ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column(
            "jd_id", sa.String(),
            sa.ForeignKey("job_descriptions.id", ondelete="SET NULL"), nullable=True,
        ),
        sa.Column(
            "assignment_id", sa.String(),
            sa.ForeignKey("jd_assignments.id", ondelete="SET NULL"), nullable=True,
        ),
        sa.Column("status", sa.String(), nullable=False, server_default="pending"),
        sa.Column("origin", sa.String(), nullable=False, server_default="new"),
        sa.Column(
            "previous_deployment_id", sa.String(),
            sa.ForeignKey("deployments.id", ondelete="SET NULL"), nullable=True,
        ),
        sa.Column("monthly_rate", sa.Float(), nullable=True),
        sa.Column("rate_currency", sa.String(), nullable=True, server_default="INR"),
        sa.Column("role", sa.String(), nullable=True),
        sa.Column("work_location", sa.String(), nullable=True),
        sa.Column("onboarding_date", sa.Date(), nullable=True),
        sa.Column("billing_start", sa.Date(), nullable=True),
        sa.Column("billing_end", sa.Date(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "created_by_id", sa.String(),
            sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("deployments_vendor_idx", "deployments", ["vendor_company_id", "status"])
    op.create_index("deployments_candidate_idx", "deployments", ["candidate_id"])
    op.create_index("deployments_jd_idx", "deployments", ["jd_id"])
    # The end-date nudge asks "whose deployment ends soon?" — this is that.
    op.create_index("deployments_billing_end_idx", "deployments", ["billing_end", "status"])
    op.create_index("deployments_previous_idx", "deployments", ["previous_deployment_id"])


def downgrade() -> None:
    for idx in (
        "deployments_previous_idx", "deployments_billing_end_idx",
        "deployments_jd_idx", "deployments_candidate_idx", "deployments_vendor_idx",
    ):
        op.drop_index(idx, table_name="deployments")
    op.drop_table("deployments")
