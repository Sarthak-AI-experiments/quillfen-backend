"""Where a profile came from, and what the vendor asked for it.

Portal submissions wrote the quoted rate into `notes` as prose — "Via Sanjay ·
quoted INR 125,000/month". Readable, but not comparable against the requirement
budget and invisible to the vendor scorecard's margin figure.

These columns make the provenance real:
  vendor_share_id      — which float delivered this profile
  quoted_monthly_rate  — what the vendor asked, as a number
  quoted_currency

The backfill parses the rate out of the existing notes so the handful of live
rows aren't left behind. It is deliberately narrow: it only matches the exact
"quoted <CUR> <amount>/month" shape this app wrote.
"""
from alembic import op
import sqlalchemy as sa

revision = "0083_assignment_vendor_src"
down_revision = "0082_vendor_reply_token_expiry"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("jd_assignments", sa.Column("vendor_share_id", sa.String(), nullable=True))
    op.add_column("jd_assignments", sa.Column("quoted_monthly_rate", sa.Float(), nullable=True))
    op.add_column("jd_assignments", sa.Column("quoted_currency", sa.String(), nullable=True))
    op.create_foreign_key(
        "jd_assignments_vendor_share_fk", "jd_assignments", "jd_vendor_shares",
        ["vendor_share_id"], ["id"], ondelete="SET NULL",
    )
    op.create_index("jd_assignments_vendor_share_idx", "jd_assignments", ["vendor_share_id"])

    # Rescue the rate the portal wrote as prose: "quoted INR 125,000/month".
    op.execute(
        r"""
        UPDATE jd_assignments
           SET quoted_monthly_rate = NULLIF(
                   regexp_replace(
                       substring(notes from 'quoted\s+[A-Z]{3}\s+([0-9,]+)/month'),
                       ',', '', 'g'
                   ), ''
               )::float,
               quoted_currency = substring(notes from 'quoted\s+([A-Z]{3})\s+[0-9,]+/month')
         WHERE notes ~ 'quoted\s+[A-Z]{3}\s+[0-9,]+/month'
           AND quoted_monthly_rate IS NULL
        """
    )


def downgrade() -> None:
    op.drop_index("jd_assignments_vendor_share_idx", table_name="jd_assignments")
    op.drop_constraint("jd_assignments_vendor_share_fk", "jd_assignments", type_="foreignkey")
    op.drop_column("jd_assignments", "quoted_currency")
    op.drop_column("jd_assignments", "quoted_monthly_rate")
    op.drop_column("jd_assignments", "vendor_share_id")
