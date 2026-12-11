"""Employee codes.

HR ran Zoho People with a 9-digit auto-number (…189001125 → 189001129, the last one issued, Satish 2026-09-17).
We continue that series: the next code is one more than the highest 9-digit code on file — on people or on letters —
never below the Zoho floor. Only 9-digit numeric codes take part, so a hand-typed legacy code cannot derail the series.
Assigned when an appointment letter is generated (drafts don't burn numbers); HR can always type one instead.
"""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

ZOHO_LAST = 189001129
_LOCK = 744100151  # advisory lock key: one code at a time

_MAX_SQL = text("""
select max(x) from (
  select employee_code::bigint as x from users where employee_code ~ '^[0-9]{9}$'
  union all
  select employee_code::bigint from letters where employee_code ~ '^[0-9]{9}$' and deleted_at is null
) t""")


def peek_employee_code(db: Session) -> str:
    """The code the next appointment letter would get (no lock; for display)."""
    m = db.execute(_MAX_SQL).scalar() or 0
    return str(max(int(m), ZOHO_LAST) + 1)


def next_employee_code(db: Session) -> str:
    """Allocate inside the caller's transaction; the advisory lock serialises concurrent generates."""
    db.execute(text("select pg_advisory_xact_lock(:k)"), {"k": _LOCK})
    return peek_employee_code(db)
