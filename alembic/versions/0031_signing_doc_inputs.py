"""onboardings.signing_doc_inputs JSONB column.

Holds per-template HR-filled fields used to render per-candidate signable
PDFs (offer letter, NDA, MSA, BGV consent). Keyed by template `code`.
Empty by default — the candidate's signing modal blocks on "Waiting on HR"
until the relevant key is filled.

Revision ID: 0031_signing_inputs
Revises: 0030_multi_candidate_docs
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0031_signing_inputs"
down_revision: Union[str, None] = "0030_multi_candidate_docs"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "onboardings",
        sa.Column(
            "signing_doc_inputs",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )


def downgrade() -> None:
    op.drop_column("onboardings", "signing_doc_inputs")
