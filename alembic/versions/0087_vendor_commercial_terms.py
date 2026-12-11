"""Vendor commercial terms: type, payment window, commission.

Two vendor models with different economics (Satish, 2026-08-29):

  staffing    — supplies their own employee as a contractor, billed MONTHLY
                for as long as the deployment runs. Needs a SOW per deployment.
  recruitment — places a candidate onto Acme payroll for a ONE-TIME
                commission. No SOW, no ongoing billing.

`payment_terms_days` varies per vendor; 45 is the house norm and is the figure
the SOW template states. Backfilled to 45 for existing vendors so the field
starts truthful rather than empty — clients and leads are left null, since the
terms are a vendor-side concept.

Commission is ONE value plus a unit, not two fields, so a vendor quoting "8.33%"
and one quoting "a flat 75,000" use the same column.
"""
from alembic import op
import sqlalchemy as sa

revision = "0087_vendor_commercial_terms"
down_revision = "0086_inbound_tokens"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("companies", sa.Column("vendor_type", sa.String(), nullable=True))
    op.add_column("companies", sa.Column("payment_terms_days", sa.Integer(), nullable=True))
    op.add_column("companies", sa.Column("commission_value", sa.Float(), nullable=True))
    op.add_column("companies", sa.Column("commission_unit", sa.String(), nullable=True))

    # Existing vendors are all staffing-style today (the vendor feature was
    # built for floating requirements and receiving contractor profiles), and
    # 45 days is the standing term. Set both so the new fields are immediately
    # meaningful instead of a wall of blanks someone has to fill in.
    op.execute(
        """
        UPDATE companies
           SET payment_terms_days = 45,
               vendor_type = 'staffing'
         WHERE company_type = 'vendor'
           AND deleted_at IS NULL
           AND payment_terms_days IS NULL
        """
    )


def downgrade() -> None:
    op.drop_column("companies", "commission_unit")
    op.drop_column("companies", "commission_value")
    op.drop_column("companies", "payment_terms_days")
    op.drop_column("companies", "vendor_type")
