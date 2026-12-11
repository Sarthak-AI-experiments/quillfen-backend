"""Provenance link: a candidate cloned from an employee remembers who.

candidates.user_id is what makes 'Add to Resources' idempotent — cloning the
same person twice gets 'already in Resources' instead of a duplicate — and
leaves the door open for showing bench state on the People profile later.
Unique where set; NULLs (ordinary candidates) are unconstrained.
"""
from alembic import op
import sqlalchemy as sa

revision = "0123_candidate_user_link"
down_revision = "0122_purge_empty_bd_rows"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("candidates", sa.Column(
        "user_id", sa.String(),
        sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True))
    op.create_index("candidates_user_id_uniq", "candidates", ["user_id"],
                    unique=True, postgresql_where=sa.text("user_id IS NOT NULL"))


def downgrade() -> None:
    op.drop_index("candidates_user_id_uniq", table_name="candidates")
    op.drop_column("candidates", "user_id")
