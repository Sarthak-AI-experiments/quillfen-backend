"""onboarding kind discriminator + user.exit_date + last_working_day

Revision ID: 0014_offboarding_kind
Revises: 0013_onboarding
Create Date: 2026-05-04
"""
from typing import Union
from alembic import op
import sqlalchemy as sa


revision: str = "0014_offboarding_kind"
down_revision: Union[str, None] = "0013_onboarding"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # User: exit_date
    op.add_column("users", sa.Column("exit_date", sa.Date(), nullable=True))

    # Templates: kind
    op.add_column(
        "onboarding_doc_templates",
        sa.Column("kind", sa.String(), nullable=False, server_default="onboarding"),
    )
    op.create_index("onboarding_doc_templates_kind_idx", "onboarding_doc_templates", ["kind"])

    # Onboardings: kind + last_working_day, swap unique index
    op.add_column(
        "onboardings",
        sa.Column("kind", sa.String(), nullable=False, server_default="onboarding"),
    )
    op.add_column("onboardings", sa.Column("last_working_day", sa.Date(), nullable=True))

    op.drop_index("onboardings_candidate_uniq", table_name="onboardings")
    op.create_index("onboardings_candidate_kind_uniq", "onboardings", ["candidate_user_id", "kind"], unique=True)
    op.create_index("onboardings_kind_idx", "onboardings", ["kind"])


def downgrade() -> None:
    op.drop_index("onboardings_kind_idx", table_name="onboardings")
    op.drop_index("onboardings_candidate_kind_uniq", table_name="onboardings")
    op.create_index("onboardings_candidate_uniq", "onboardings", ["candidate_user_id"], unique=True)
    op.drop_column("onboardings", "last_working_day")
    op.drop_column("onboardings", "kind")

    op.drop_index("onboarding_doc_templates_kind_idx", table_name="onboarding_doc_templates")
    op.drop_column("onboarding_doc_templates", "kind")

    op.drop_column("users", "exit_date")
