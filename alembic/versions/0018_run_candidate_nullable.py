"""resume_runs.candidate_id nullable to support ad-hoc analyser runs.

Revision ID: 0018_run_cand_nullable
Revises: 0017_jds
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0018_run_cand_nullable"
down_revision: Union[str, None] = "0017_jds"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Stateless analyser runs (uploaded CV + JD, no candidate persisted) need
    # to write a ResumeRun row for usage tracking. Drop the NOT NULL.
    op.alter_column(
        "resume_runs", "candidate_id",
        existing_type=sa.String(),
        nullable=True,
    )


def downgrade() -> None:
    op.alter_column(
        "resume_runs", "candidate_id",
        existing_type=sa.String(),
        nullable=False,
    )
