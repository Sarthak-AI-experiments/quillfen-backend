"""Soft-deactivate the legacy `gov_id` template now that `aadhaar` + `pan`
are seeded separately.

The Phase 4 face-match service used to fall back to `gov_id` when neither
`aadhaar` nor `pan` existed, but that caused both Aadhaar and PAN lookups
to resolve to the same multi-file document — the model effectively
compared the KYC frame to itself. The seed now ships two single-file
templates; this migration prevents the legacy `gov_id` row from being
offered to candidates going forward.

We deliberately don't delete the row — historical `OnboardingDocument`
rows still reference it and audit needs the join target. Marking it
`active=false` removes it from `/checklist` (which filters on active),
and that's the only place candidates encounter it.

Revision ID: 0029_split_gov_id
Revises: 0028_face_match_results

NOTE: revision id kept short to fit alembic_version.version_num (varchar(32)).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0029_split_gov_id"
down_revision: Union[str, None] = "0028_face_match_results"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Idempotent: this is a no-op on environments that were seeded after the
    # split (no `gov_id` row to find).
    op.execute(sa.text(
        "UPDATE onboarding_doc_templates "
        "SET active = false, updated_at = NOW() "
        "WHERE code = 'gov_id' AND active = true"
    ))


def downgrade() -> None:
    op.execute(sa.text(
        "UPDATE onboarding_doc_templates "
        "SET active = true, updated_at = NOW() "
        "WHERE code = 'gov_id'"
    ))
