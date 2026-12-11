"""PL policy: 12 a year, one a month — and retire the legacy leave types.

The PL type was configured 18/year granted upfront-yearly with a carry cap of
30; the actual policy (confirmed by the product owner) is 12/year accruing one per month,
with the remainder encashed each January. Team members were seeing "18
entitled" and asking why.

Three moves:
- PL becomes quota 12, accrual monthly.
- Because monthly paid types are ledger-authoritative (entitled := grant-side
  sum), flipping the accrual WITHOUT grant rows would zero everyone's balance
  on the next recompute. So this backfills one 1.0-day accrual row per elapsed
  month of the current year per eligible user — same dedupe key the beat job
  uses, so past or future runs can never double-grant — then recomputes
  entitled from the ledger. A full-year employee lands on months-elapsed (the
  policy), not 18.
- CL and PAID were already inactive but their balance rows still leaked into
  the admin/team balance list. The types are soft-deleted (history keeps its
  FKs) and their balance rows removed.
"""
from alembic import op

revision = "0110_pl_policy_cleanup"
down_revision = "0109_proctor_stats"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. The policy, on the type.
    op.execute("""
        UPDATE leave_types
           SET default_annual_quota = 12, accrual = 'monthly'
         WHERE code = 'PL' AND deleted_at IS NULL
    """)

    # 2. Retire the legacy types; drop their derived balance rows. Ledger and
    #    request history stay — the FKs still resolve for old statements.
    op.execute("""
        DELETE FROM leave_balances
         WHERE leave_type_id IN (SELECT id FROM leave_types WHERE code IN ('CL','PAID'))
    """)
    op.execute("""
        UPDATE leave_types
           SET deleted_at = now(), active = false
         WHERE code IN ('CL','PAID') AND deleted_at IS NULL
    """)

    # 3. Backfill this year's monthly grants for PL. Mirrors
    #    leave_ledger._eligible_for_grant: hired by month-end, not after the
    #    7th of that same month, not exited before month-end.
    op.execute("""
        INSERT INTO leave_ledger
            (id, user_id, leave_type_id, year, kind, days, note, entry_date, dedupe_key, created_at)
        SELECT gen_random_uuid()::text, u.id, lt.id,
               EXTRACT(YEAR FROM m.month_start)::int,
               'accrual', 1.0,
               'Monthly grant — ' || to_char(m.month_start, 'FMMonth YYYY'),
               m.month_start,
               'accrual:' || u.id || ':' || lt.id || ':' || to_char(m.month_start, 'YYYY-MM'),
               now()
          FROM leave_types lt
         CROSS JOIN generate_series(
                 date_trunc('year', current_date),
                 date_trunc('month', current_date),
                 interval '1 month') AS m(month_start)
         CROSS JOIN users u
         WHERE lt.code = 'PL' AND lt.deleted_at IS NULL
           AND u.active = true
           AND (u.hire_date IS NULL OR (
                u.hire_date <= (m.month_start + interval '1 month - 1 day')::date
                AND NOT (date_trunc('month', u.hire_date) = m.month_start
                         AND EXTRACT(DAY FROM u.hire_date) > 7)))
           AND (u.exit_date IS NULL
                OR u.exit_date >= (m.month_start + interval '1 month - 1 day')::date)
        ON CONFLICT (dedupe_key) DO NOTHING
    """)

    # 4. Entitled := grant-side sum, the same recompute the app does. Only PL,
    #    only the current year — history years keep whatever they closed on.
    op.execute("""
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
    """)


def downgrade() -> None:
    # Restores the old TYPE configuration only. The deleted CL/PAID balance
    # rows were derived caches and are not resurrected; the backfilled accrual
    # rows are removed so a re-upgrade recreates them identically.
    op.execute("""
        UPDATE leave_types
           SET default_annual_quota = 18, accrual = 'yearly'
         WHERE code = 'PL' AND deleted_at IS NULL
    """)
    op.execute("""
        UPDATE leave_types SET deleted_at = NULL WHERE code IN ('CL','PAID')
    """)
    op.execute("""
        DELETE FROM leave_ledger
         WHERE kind = 'accrual'
           AND dedupe_key LIKE 'accrual:%'
           AND year = EXTRACT(YEAR FROM current_date)::int
           AND leave_type_id IN (SELECT id FROM leave_types WHERE code = 'PL')
    """)
