"""Fixed interview plan on a requirement.

`job_descriptions.interview_plan` — when set, the AI Screener does not plan the
interview from JD x resume; it asks exactly this plan (kind=knowledge_check:
sections of questions with an answer key) or plays exactly this practice call
(kind=practice: persona, facts, asks and a pool of objections to draw from).
First use: a client's Teal Kit — Level 1 direct questions, Level 2 objections.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0162_jd_interview_plan"
down_revision = "0161_report_activities_summaries"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("job_descriptions", sa.Column("interview_plan", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("job_descriptions", "interview_plan")
