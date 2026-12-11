"""Extend company_contacts with sales-contact fields.

Per the discovery decision (Q3), the sales Contact entity reuses the existing
`company_contacts` table rather than a new table. The table previously modelled
only a fixed L1/L2/L3 vendor escalation matrix (level NOT NULL, unique per
company+level). Sales contacts are free-form, so:

  - `level` becomes NULLABLE (sales contacts have no escalation level).
  - The (company_id, level) unique index is rebuilt as a PARTIAL unique index
    that only applies when level IS NOT NULL — so the escalation matrix keeps
    its one-per-level guarantee while many level-less sales contacts can exist.
  - Email is unique per company (partial unique on lower(email) where present),
    satisfying the spec's "email unique per account".

Columns added:
  - full_name      : sales contact name (the existing `name` stays as alias/legacy)
  - designation    : required at the API layer for sales contacts
  - linkedin_url
  - timezone       : IANA tz string, e.g. "Asia/Kolkata"
  - role_in_deal   : decision_maker | influencer | gatekeeper

Revision ID: 0054_contacts_sales_fields
Revises: 0053_lead_state_machine
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0054_contacts_sales_fields"
down_revision: Union[str, None] = "0053_lead_state_machine"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("company_contacts", sa.Column("full_name", sa.String(), nullable=True))
    op.add_column("company_contacts", sa.Column("designation", sa.String(), nullable=True))
    op.add_column("company_contacts", sa.Column("linkedin_url", sa.String(), nullable=True))
    op.add_column("company_contacts", sa.Column("timezone", sa.String(), nullable=True))
    op.add_column("company_contacts", sa.Column("role_in_deal", sa.String(), nullable=True))

    op.create_check_constraint(
        "company_contacts_role_in_deal_check", "company_contacts",
        "role_in_deal IS NULL OR role_in_deal IN "
        "('decision_maker','influencer','gatekeeper')",
    )

    # level becomes optional (sales contacts carry no escalation level)
    op.alter_column("company_contacts", "level", nullable=True)

    # Rebuild the (company_id, level) unique guarantee as a PARTIAL index so it
    # only constrains rows that actually have a level (the escalation matrix).
    op.drop_index("company_contacts_company_level_uniq", table_name="company_contacts")
    op.create_index(
        "company_contacts_company_level_uniq",
        "company_contacts", ["company_id", "level"],
        unique=True,
        postgresql_where=sa.text("level IS NOT NULL"),
    )

    # Email unique per company (case-insensitive), only when email present.
    op.create_index(
        "company_contacts_company_email_uniq",
        "company_contacts", ["company_id", sa.text("lower(email)")],
        unique=True,
        postgresql_where=sa.text("email IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("company_contacts_company_email_uniq", table_name="company_contacts")

    # Restore the original full unique index (will fail if level-less rows exist;
    # those are sales contacts created after this migration — acceptable for a
    # reversible dev migration since downgrade implies discarding the feature).
    op.drop_index("company_contacts_company_level_uniq", table_name="company_contacts")
    op.execute("DELETE FROM company_contacts WHERE level IS NULL")
    op.alter_column("company_contacts", "level", nullable=False)
    op.create_index(
        "company_contacts_company_level_uniq",
        "company_contacts", ["company_id", "level"], unique=True,
    )

    op.drop_constraint("company_contacts_role_in_deal_check", "company_contacts", type_="check")
    op.drop_column("company_contacts", "role_in_deal")
    op.drop_column("company_contacts", "timezone")
    op.drop_column("company_contacts", "linkedin_url")
    op.drop_column("company_contacts", "designation")
    op.drop_column("company_contacts", "full_name")
