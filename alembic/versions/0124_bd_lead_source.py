"""BD leads carry a source — which channel actually produces clients."""
import sqlalchemy as sa
from alembic import op

revision = "0124_bd_lead_source"
down_revision = "0123_candidate_user_link"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("bd_leads", sa.Column("source", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("bd_leads", "source")
