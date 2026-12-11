"""vendor profile: company SPOC/linkedin/priority + company_contacts; candidate vendor link

Revision ID: 0050_vendor_profile
Revises: 0049_ats_smoothing
Create Date: 2026-06-08

- companies: spoc_name/email/phone, linkedin_url, priority (A/B/C) + index
- company_contacts: L1-L3 escalation matrix per company
- candidates: vendor_company_id (FK companies SET NULL) + index
"""
from typing import Union
from alembic import op
import sqlalchemy as sa


revision: str = "0050_vendor_profile"
down_revision: Union[str, None] = "0049_ats_smoothing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Vendor profile fields on companies
    op.add_column("companies", sa.Column("spoc_name", sa.String(), nullable=True))
    op.add_column("companies", sa.Column("spoc_email", sa.String(), nullable=True))
    op.add_column("companies", sa.Column("spoc_phone", sa.String(), nullable=True))
    op.add_column("companies", sa.Column("linkedin_url", sa.String(), nullable=True))
    op.add_column("companies", sa.Column("priority", sa.String(), nullable=True))
    op.create_index("companies_priority_idx", "companies", ["priority"])

    # L1-L3 contact matrix
    op.create_table(
        "company_contacts",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("company_id", sa.String(), sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),
        sa.Column("level", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=True),
        sa.Column("email", sa.String(), nullable=True),
        sa.Column("phone", sa.String(), nullable=True),
        sa.Column("title", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("company_contacts_company_idx", "company_contacts", ["company_id"])
    op.create_index("company_contacts_company_level_uniq", "company_contacts", ["company_id", "level"], unique=True)

    # Candidate → vendor link
    op.add_column(
        "candidates",
        sa.Column("vendor_company_id", sa.String(),
                  sa.ForeignKey("companies.id", ondelete="SET NULL"), nullable=True),
    )
    op.create_index("candidates_vendor_company_idx", "candidates", ["vendor_company_id"])


def downgrade() -> None:
    op.drop_index("candidates_vendor_company_idx", table_name="candidates")
    op.drop_column("candidates", "vendor_company_id")

    op.drop_table("company_contacts")

    op.drop_index("companies_priority_idx", table_name="companies")
    op.drop_column("companies", "priority")
    op.drop_column("companies", "linkedin_url")
    op.drop_column("companies", "spoc_phone")
    op.drop_column("companies", "spoc_email")
    op.drop_column("companies", "spoc_name")
