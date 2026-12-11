"""Recruiter: no `companies` view — the Sales section disappears for HR.

Follow-up to 0140 (Satish, 2026-09-16): recruiters should not see Leads or
Companies at all; they only need client NAMES where they pick one. Names
now come from GET /companies/options (open to every signed-in employee), so
the Recruiter profile's `companies.view` drops from `all` to `none`. The
Companies page and its sidebar entry key off that grant and vanish on
their own. Manager and Administrator untouched.
"""
from alembic import op
import sqlalchemy as sa

revision = "0141_recruiter_no_companies_view"
down_revision = "0140_company_name_unique"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(sa.text(
        "UPDATE profile_permissions SET scope = 'none' "
        "WHERE module = 'companies' AND action = 'view' "
        "AND profile_id = (SELECT id FROM profiles WHERE name = 'Recruiter')"
    ))


def downgrade() -> None:
    op.execute(sa.text(
        "UPDATE profile_permissions SET scope = 'all' "
        "WHERE module = 'companies' AND action = 'view' "
        "AND profile_id = (SELECT id FROM profiles WHERE name = 'Recruiter')"
    ))
