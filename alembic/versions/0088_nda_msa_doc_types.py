"""Allow 'nda' and 'msa' as document types.

Vendor agreements are Document rows with doc_type set, reusing the
status/sent_at/signed_at columns the opportunity documents already use — an
agreement IS a document, and a separate table would mean two places that store
files.

`documents_doc_type_check` (added in 0057) allowed only proposal / sow /
profile_pack / agreement, so an NDA insert failed the constraint. 'agreement'
was too coarse: the vendor drawer has to tell an NDA from an MSA to stage its
warnings, and squeezing both into one value would need a second field to say
which.

'sow' is deliberately left as-is — it already exists and will carry the
per-deployment Statements of Work in a later step.
"""
from alembic import op

revision = "0088_nda_msa_doc_types"
down_revision = "0087_vendor_commercial_terms"
branch_labels = None
depends_on = None

OLD = ("proposal", "sow", "profile_pack", "agreement")
NEW = ("proposal", "sow", "profile_pack", "agreement", "nda", "msa")


def _swap(values):
    op.drop_constraint("documents_doc_type_check", "documents", type_="check")
    op.create_check_constraint(
        "documents_doc_type_check", "documents",
        "doc_type IS NULL OR doc_type IN (%s)" % ", ".join("'%s'" % d for d in values),
    )


def upgrade() -> None:
    _swap(NEW)


def downgrade() -> None:
    # Clear the rows the narrower constraint would reject, or the swap fails.
    op.execute("UPDATE documents SET doc_type = NULL WHERE doc_type IN ('nda', 'msa')")
    _swap(OLD)
