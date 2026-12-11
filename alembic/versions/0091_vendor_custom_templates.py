"""A vendor can have its own NDA / MSA / SOW template.

Resolution is two-level and deliberately shallow (Satish, 2026-08-29: "a system
default and a single custom is fine"): a vendor-specific template if one
exists, otherwise the system default.

NULL vendor_company_id means the system default. Existing rows are all
defaults, so no backfill is needed — NULL is already correct for every one of
them.

"Reset to standard" is just deleting the custom row: the default is never
touched by customising, so it is always there to fall back to.
"""
from alembic import op
import sqlalchemy as sa

revision = "0091_vendor_custom_templates"
down_revision = "0090_agreement_templates"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "agreement_templates",
        sa.Column("vendor_company_id", sa.String(), nullable=True),
    )
    op.create_foreign_key(
        "agreement_templates_vendor_fk", "agreement_templates", "companies",
        ["vendor_company_id"], ["id"], ondelete="CASCADE",
    )
    op.create_index(
        "agreement_templates_vendor_idx", "agreement_templates",
        ["vendor_company_id", "kind"],
    )


def downgrade() -> None:
    op.drop_index("agreement_templates_vendor_idx", table_name="agreement_templates")
    op.drop_constraint("agreement_templates_vendor_fk", "agreement_templates", type_="foreignkey")
    op.drop_column("agreement_templates", "vendor_company_id")
