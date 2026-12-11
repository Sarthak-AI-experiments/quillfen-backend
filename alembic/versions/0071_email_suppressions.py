"""email_suppressions — bounce/complaint suppression list (Rails phase 4).

Fed by the SES→SNS events webhook; the outbox drain marks rows to suppressed
addresses `suppressed` instead of retrying dead mailboxes.

Revision ID: 0071_email_suppressions
Revises: 0070_timesheet_review_nudge
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0071_email_suppressions"
down_revision: Union[str, None] = "0070_timesheet_review_nudge"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "email_suppressions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("email", sa.String(), nullable=False, unique=True),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )


def downgrade() -> None:
    op.drop_table("email_suppressions")
