"""Flip candidate-uploadable doc templates to multi_file=true.

Aligns with the seed change: every doc the candidate uploads can now have
more than one file per row. The exceptions stay single-file:

  • nda_signed / msa_signed    — in-app signed; one canonical signed PDF
  • offer_letter_ours          — per-candidate outbound from HR
  • asset_acknowledgement      — outbound counter-sign
  • bgv_report                 — HR-uploaded
  • All HR-uploaded offboarding templates

We do this with a guarded UPDATE so it's safe to re-run on an environment
that's already been seeded post-Phase 4. Idempotent — no-ops on a fresh DB
that hasn't run the seed yet.

Revision ID: 0030_multi_candidate_docs
Revises: 0029_split_gov_id
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0030_multi_candidate_docs"
down_revision: Union[str, None] = "0029_split_gov_id"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


CODES_TO_FLIP = (
    "aadhaar", "pan", "address_proof", "photograph",
    "bank_details",
    "edu_10th", "edu_12th",
    "bgv_consent",
    "emergency_contact",
)

# Inlined as a SQL string so `alembic upgrade --sql` (offline mode) can
# render it. A parameterised list needs an explicit array type that the
# offline renderer can't resolve.
_IN_LIST = "(" + ", ".join(f"'{c}'" for c in CODES_TO_FLIP) + ")"


def upgrade() -> None:
    op.execute(
        "UPDATE onboarding_doc_templates "
        "SET multi_file = true, updated_at = NOW() "
        f"WHERE code IN {_IN_LIST} AND multi_file = false"
    )


def downgrade() -> None:
    op.execute(
        "UPDATE onboarding_doc_templates "
        "SET multi_file = false, updated_at = NOW() "
        f"WHERE code IN {_IN_LIST} AND multi_file = true"
    )
