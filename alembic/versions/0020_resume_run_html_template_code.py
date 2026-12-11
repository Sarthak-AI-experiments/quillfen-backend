"""Add html_template_code to resume_runs so async polling can re-render
preview HTML from the stored structured_resume without the client passing
the template again.

Revision ID: 0020_run_html_tpl
Revises: 0019_user_invite_tokens
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0020_run_html_tpl"
down_revision: Union[str, None] = "0019_user_invite_tokens"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "resume_runs",
        sa.Column("html_template_code", sa.String(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("resume_runs", "html_template_code")
