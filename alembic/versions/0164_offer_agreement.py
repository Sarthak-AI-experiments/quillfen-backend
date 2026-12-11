"""Offer letter: particulars for the Employment Agreement (Annexure A).

The offer letter now carries the company's standard Employment Agreement as
Annexure A. Its wording is fixed in the template; `offers.agreement` holds the
few particulars HR fills in for the person — father's name, date of birth,
address, phone, onboarding months, lock-in months. All optional: anything left
empty prints as a rule to fill by hand.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0164_offer_agreement"
down_revision = "0163_practice_links"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("offers", sa.Column("agreement", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("offers", "agreement")
