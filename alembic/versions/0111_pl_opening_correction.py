"""Compensate the legacy PL opening grants — 26 was 18 + 8.

0110 flipped PL to 12/yr accruing monthly and backfilled this year's monthly
grants. What it missed: 0099 had already written an opening adjustment equal
to the OLD entitlement (18) into the ledger when the ledger feature shipped,
and the recompute honestly summed both — so production showed 26.

A correction, not a delete: every non-monthly-accrual grant-side entry for PL
this year is offset by one negative adjustment per user, so the statement
tells the story (opening +18, policy correction -18, accruals +1/month) and a
re-run can never double-apply (dedupe key). Then entitled is recomputed.
"""
from alembic import op

revision = "0111_pl_opening_correction"
down_revision = "0110_pl_policy_cleanup"
branch_labels = None
depends_on = None

_RECOMPUTE = """
    UPDATE leave_balances b
       SET entitled = COALESCE((
               SELECT SUM(e.days) FROM leave_ledger e
                WHERE e.user_id = b.user_id
                  AND e.leave_type_id = b.leave_type_id
                  AND e.year = b.year
                  AND e.kind IN ('accrual','adjustment','reversal','encashment')
           ), 0),
           carried_forward = 0
     WHERE b.year = EXTRACT(YEAR FROM current_date)::int
       AND b.leave_type_id IN (SELECT id FROM leave_types WHERE code = 'PL')
"""


def upgrade() -> None:
    op.execute("""
        INSERT INTO leave_ledger
            (id, user_id, leave_type_id, year, kind, days, note, entry_date, dedupe_key, created_at)
        SELECT gen_random_uuid()::text, x.user_id, x.leave_type_id, x.year,
               'adjustment', -x.extra,
               'PL policy correction — 12/yr accruing monthly replaces the 18 upfront grant',
               current_date,
               'pl-policy-fix:' || x.user_id || ':' || x.leave_type_id || ':' || x.year,
               now()
          FROM (
            SELECT e.user_id, e.leave_type_id, e.year, SUM(e.days) AS extra
              FROM leave_ledger e
              JOIN leave_types lt ON lt.id = e.leave_type_id AND lt.code = 'PL'
             WHERE e.year = EXTRACT(YEAR FROM current_date)::int
               AND e.kind IN ('accrual','adjustment','reversal','encashment')
               AND (e.dedupe_key IS NULL OR e.dedupe_key NOT LIKE 'accrual:%')
               AND (e.dedupe_key IS NULL OR e.dedupe_key NOT LIKE 'pl-policy-fix:%')
             GROUP BY e.user_id, e.leave_type_id, e.year
            HAVING SUM(e.days) <> 0
          ) x
        ON CONFLICT (dedupe_key) DO NOTHING
    """)
    op.execute(_RECOMPUTE)


def downgrade() -> None:
    op.execute("""
        DELETE FROM leave_ledger WHERE dedupe_key LIKE 'pl-policy-fix:%'
    """)
    op.execute(_RECOMPUTE)
