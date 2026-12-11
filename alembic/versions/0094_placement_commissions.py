"""One-time commissions owed to recruitment vendors.

The other half of the vendor split: a staffing vendor's placement is a
Deployment billed monthly, a recruitment vendor's is a single commission.

Not folded into deployments because a deployment is built around duration
(rate, billing window, extensions, an expiring SOW) and a commission has none
of that — half those columns would be permanently null and the expiry nudge
would have to learn to skip the rows.

The rate is snapshotted here rather than read live from the vendor, so changing
their standard commission later never rewrites what was owed on an earlier
hire.
"""
from alembic import op
import sqlalchemy as sa

revision = "0094_placement_commissions"
down_revision = "0093_deployments"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "placement_commissions",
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
        sa.Column("status", sa.String(), nullable=False, server_default="due"),
        sa.Column("rate_value", sa.Float(), nullable=True),
        sa.Column("rate_unit", sa.String(), nullable=True),
        sa.Column("annual_ctc", sa.Float(), nullable=True),
        sa.Column("amount", sa.Float(), nullable=True),
        sa.Column("currency", sa.String(), nullable=True, server_default="INR"),
        sa.Column("invoice_ref", sa.String(), nullable=True),
        sa.Column("invoiced_on", sa.Date(), nullable=True),
        sa.Column("paid_on", sa.Date(), nullable=True),
        sa.Column("due_on", sa.Date(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "created_by_id", sa.String(),
            sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index(
        "placement_commissions_vendor_idx", "placement_commissions",
        ["vendor_company_id", "status"],
    )
    op.create_index(
        "placement_commissions_candidate_idx", "placement_commissions", ["candidate_id"],
    )
    # "What is overdue?" is the question this table exists to answer.
    op.create_index(
        "placement_commissions_due_idx", "placement_commissions", ["due_on", "status"],
    )


def downgrade() -> None:
    for idx in (
        "placement_commissions_due_idx",
        "placement_commissions_candidate_idx",
        "placement_commissions_vendor_idx",
    ):
        op.drop_index(idx, table_name="placement_commissions")
    op.drop_table("placement_commissions")
