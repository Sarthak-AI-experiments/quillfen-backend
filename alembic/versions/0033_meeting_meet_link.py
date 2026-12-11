"""Add meet_link column to meetings.

Stores the Google Meet URL returned by the Calendar API when an event is
created with conferenceData.createRequest. Lets the FE render a Join button
without re-fetching the event from Google.
"""
from alembic import op
import sqlalchemy as sa


revision = "0033_meeting_meet_link"
down_revision = "0032_offer_bgv_signable"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("meetings", sa.Column("meet_link", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("meetings", "meet_link")
