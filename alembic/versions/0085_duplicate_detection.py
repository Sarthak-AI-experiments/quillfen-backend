"""Duplicate-profile detection: normalised phone, CV hash, dismissals.

Three vendors (and our own team) send the same person under different
spellings. Matching needs stable keys:

  * candidates.phone_norm — last 10 digits of primary_phone. Phones are stored
    as written ("+91 98765 43210" vs "9876543210"), so the raw column can't
    match. Backfilled here for existing rows.
  * documents.content_sha256 — a byte-identical resume is a strong signal.
    Filled going forward; existing rows stay NULL (no S3 read in a migration).
  * candidate_duplicate_dismissals — "not the same person" has to stick, or
    the warning cries wolf and the team learns to click through it.
"""
from alembic import op
import sqlalchemy as sa

revision = "0085_duplicate_detection"
down_revision = "0084_vendors_perm_module"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("candidates", sa.Column("phone_norm", sa.String(), nullable=True))
    # Last 10 digits: tolerates +91 / 0 / spacing differences without a
    # country-code guess. regexp_replace strips every non-digit.
    op.execute(
        """
        UPDATE candidates
           SET phone_norm = RIGHT(regexp_replace(primary_phone, '\\D', '', 'g'), 10)
         WHERE primary_phone IS NOT NULL
           AND LENGTH(regexp_replace(primary_phone, '\\D', '', 'g')) >= 10
        """
    )
    op.create_index("candidates_phone_norm_idx", "candidates", ["phone_norm"])

    op.add_column("documents", sa.Column("content_sha256", sa.String(length=64), nullable=True))
    op.create_index("documents_content_sha256_idx", "documents", ["content_sha256"])

    op.create_table(
        "candidate_duplicate_dismissals",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("candidate_id", sa.String(), sa.ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False),
        sa.Column("other_candidate_id", sa.String(), sa.ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False),
        sa.Column("dismissed_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        # Stored with the lower id first so a pair is dismissed once, not twice.
        sa.UniqueConstraint("candidate_id", "other_candidate_id", name="cand_dup_dismissal_pair_uniq"),
    )
    op.create_index("cand_dup_dismissal_candidate_idx", "candidate_duplicate_dismissals", ["candidate_id"])


def downgrade() -> None:
    op.drop_index("cand_dup_dismissal_candidate_idx", table_name="candidate_duplicate_dismissals")
    op.drop_table("candidate_duplicate_dismissals")
    op.drop_index("documents_content_sha256_idx", table_name="documents")
    op.drop_column("documents", "content_sha256")
    op.drop_index("candidates_phone_norm_idx", table_name="candidates")
    op.drop_column("candidates", "phone_norm")
