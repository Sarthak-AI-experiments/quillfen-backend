"""jd positions — how many openings a requirement carries.

Feeds the "filled / total" number the team plans around at standup. Default 1
keeps every existing requirement meaningful (one opening, as assumed so far).
"""
from alembic import op
import sqlalchemy as sa

revision = "0075_jd_positions"
down_revision = "0074_jd_recruiters"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "job_descriptions",
        sa.Column("positions", sa.Integer(), nullable=False, server_default="1"),
    )


def downgrade() -> None:
    op.drop_column("job_descriptions", "positions")
