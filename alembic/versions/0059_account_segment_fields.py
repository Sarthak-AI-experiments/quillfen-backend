"""Extend `companies` (Accounts) with sales segment fields.

The sales Account entity reuses `companies` (EXTEND per discovery). Adds the
fields the spec puts on Account that don't already exist:
  - industry
  - segment   : MNC | GCC | Enterprise | MidMarket
  - hq_location

(name, website, status already exist on companies.)

Revision ID: 0059_account_segment_fields
Revises: 0058_state_transitions_targets
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0059_account_segment_fields"
down_revision: Union[str, None] = "0058_state_transitions_targets"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


SEGMENTS = ("MNC", "GCC", "Enterprise", "MidMarket")


def upgrade() -> None:
    op.add_column("companies", sa.Column("industry", sa.String(), nullable=True))
    op.add_column("companies", sa.Column("segment", sa.String(), nullable=True))
    op.add_column("companies", sa.Column("hq_location", sa.String(), nullable=True))

    op.create_check_constraint(
        "companies_segment_check", "companies",
        "segment IS NULL OR segment IN (%s)" % ", ".join("'%s'" % s for s in SEGMENTS),
    )
    op.create_index("companies_segment_idx", "companies", ["segment"])


def downgrade() -> None:
    op.drop_index("companies_segment_idx", table_name="companies")
    op.drop_constraint("companies_segment_check", "companies", type_="check")
    op.drop_column("companies", "hq_location")
    op.drop_column("companies", "segment")
    op.drop_column("companies", "industry")
