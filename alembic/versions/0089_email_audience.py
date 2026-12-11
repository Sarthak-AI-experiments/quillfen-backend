"""Remember whether a queued email is external.

The unsubscribe header is decided when the mail is queued (the sender knows
who it's for) but applied when the drain sends it, so the audience has to
survive the wait. External mail also becomes eligible for List-Unsubscribe.
"""
from alembic import op
import sqlalchemy as sa

revision = "0089_email_audience"
down_revision = "0088_nda_msa_doc_types"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "email_outbox",
        sa.Column("audience", sa.String(), nullable=False,
                  server_default="internal"),
    )


def downgrade() -> None:
    op.drop_column("email_outbox", "audience")
