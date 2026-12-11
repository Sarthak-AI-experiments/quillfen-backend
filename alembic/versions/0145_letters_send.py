"""Letters: manual email to the employee (sent_at / sent_to)."""
from alembic import op
import sqlalchemy as sa

revision = "0145_letters_send"
down_revision = "0144_component_letter_text"
branch_labels = None
depends_on = None


def _has_table(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def _has_column(table: str, column: str) -> bool:
    return any(c["name"] == column for c in sa.inspect(op.get_bind()).get_columns(table))


def upgrade():
    if not _has_column("letters", "sent_at"):
        op.add_column("letters", sa.Column("sent_at", sa.DateTime(timezone=True)))
    if not _has_column("letters", "sent_to"):
        op.add_column("letters", sa.Column("sent_to", sa.String(200)))


def downgrade():
    op.drop_column("letters", "sent_to")
    op.drop_column("letters", "sent_at")
