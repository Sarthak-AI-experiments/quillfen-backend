"""Days become the first-class timesheet unit.

total_days = sum of day credits (full 1.0 / half 0.5). The even 8/4 hour split
across a day's engagements was fiction (2.67+2.67+2.67) — state-carrying rows
get hours zeroed; day-level 8/4 derives at read time where a display wants it.
"""
import sqlalchemy as sa
from alembic import op

revision = "0112_days_first"
down_revision = "0111_pl_opening_correction"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("timesheets", sa.Column("total_days", sa.Float(), nullable=False, server_default="0"))
    conn = op.get_bind()
    conn.execute(sa.text("UPDATE timesheet_entries SET hours = 0 WHERE day_type IS NOT NULL"))
    conn.execute(sa.text(
        """UPDATE timesheets t SET
             total_days = COALESCE(x.days, 0),
             total_hours = COALESCE(x.days, 0) * 8 + COALESCE(y.legacy_hours, 0)
           FROM (SELECT timesheet_id,
                        SUM(CASE WHEN day_type = 'half' THEN 0.5 ELSE 1.0 END) AS days
                 FROM (SELECT DISTINCT timesheet_id, date, day_type
                       FROM timesheet_entries WHERE day_type IS NOT NULL) q
                 GROUP BY timesheet_id) x,
                LATERAL (SELECT COALESCE(SUM(hours), 0) AS legacy_hours
                         FROM timesheet_entries e2
                         WHERE e2.timesheet_id = x.timesheet_id AND e2.day_type IS NULL) y
           WHERE t.id = x.timesheet_id"""
    ))


def downgrade() -> None:
    op.drop_column("timesheets", "total_days")
