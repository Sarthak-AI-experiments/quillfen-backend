"""email_outbox.reply_to — preserve reply-to on queued mail (Rails phase 5).

Ticket notifications set reply-to to the ticket creator; moving them onto the
outbox must not lose that.

Revision ID: 0072_outbox_reply_to
Revises: 0071_email_suppressions
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0072_outbox_reply_to"
down_revision: Union[str, None] = "0071_email_suppressions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("email_outbox", sa.Column("reply_to", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("email_outbox", "reply_to")
