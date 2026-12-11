"""google calendar events for mocks + scheduled AI screenings.

Both flows now push a real Google Calendar invite (organizer = the scheduler's
connected Google account, attendees get the standard Google invite email).
The event id is stored so a reschedule updates the same event and a
cancel/delete removes it instead of leaving a ghost on people's calendars.
"""
from alembic import op
import sqlalchemy as sa

revision = "0114_interview_gcal_events"
down_revision = "0113_candidate_feedback"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("mock_interviews", sa.Column("gcal_event_id", sa.String(), nullable=True))
    op.add_column("mock_interviews", sa.Column("meet_link", sa.String(), nullable=True))
    op.add_column("screening_sessions", sa.Column("gcal_event_id", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("screening_sessions", "gcal_event_id")
    op.drop_column("mock_interviews", "meet_link")
    op.drop_column("mock_interviews", "gcal_event_id")
