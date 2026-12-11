"""A document can be awaiting review, or rejected.

Satish, 2026-08-29, after testing the vendor loop end to end: an agreement
that arrives by email should be checked by a human before it counts. Today
`handle_signed_agreement` stamps `signed_at` on whatever the vendor attached,
so replying to the NDA thread with a signed MSA files the MSA as an NDA, and
replying with the unsigned original marks it signed. Both produce a
confidently wrong legal record.

So `signed_at` changes meaning: it stops being "a file arrived" and becomes
"a human confirmed this is the signed agreement". That makes the two readers
correct without touching either of them — the drawer's warning and the SOW
gate both key off `signed_at`, so an unreviewed document keeps the warning up
and the gate shut on its own.

'rejected' is a distinct value rather than a reuse of 'declined': declined
means the other party would not sign, which is the opposite situation.

NO BACKFILL, deliberately. Widening a CHECK is additive — every existing row
already passes. Two real vendors have signed agreements in prod; moving them
to pending would re-raise their warnings and slam the SOW gate on live
paperwork that was genuinely verified by the person who received it.
"""
from alembic import op

revision = "0097_document_pending_review"
down_revision = "0096_template_draft_state"
branch_labels = None
depends_on = None

OLD = ("draft", "sent", "viewed", "signed", "declined")
NEW = ("draft", "sent", "viewed", "signed", "declined", "pending_review", "rejected")


def _swap(values):
    op.drop_constraint("documents_status_check", "documents", type_="check")
    op.create_check_constraint(
        "documents_status_check", "documents",
        "status IS NULL OR status IN (%s)" % ", ".join("'%s'" % v for v in values),
    )


def upgrade() -> None:
    _swap(NEW)


def downgrade() -> None:
    # The narrower constraint has nowhere to put these, and a row stuck in
    # review is not 'signed' — claiming it was would be the exact error this
    # migration exists to prevent. Blanking loses the review state, which is
    # the acceptable cost of going backwards.
    op.execute("UPDATE documents SET status = NULL WHERE status IN ('pending_review', 'rejected')")
    _swap(OLD)
