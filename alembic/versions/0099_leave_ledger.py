"""leave_ledger + sandwich/LOP columns on leave_requests.

Phase 2 of the leave rebuild (spec: "Attendance on Autopilot", the product owner
2026-08-30). Balances become events: every grant/consumption/adjustment is a
ledger row and balance = sum — the Zoho-style statement becomes producible and
January's encashment computable. For monthly-accrual paid leave types the
ledger is authoritative; LeaveBalance stays in sync as a cache.

Backfill: existing balances for monthly-accrual paid leave types get one
opening `adjustment` ledger entry equal to entitled + carried_forward, so the
ledger equals the legacy numbers from day one and the accrual engine can't
double-count (those rows were seeded with the full prorated year upfront).
"""
import uuid
from datetime import date

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0099_leave_ledger"
down_revision = "0098_attendance_days"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "leave_ledger",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("leave_type_id", sa.String(), sa.ForeignKey("leave_types.id", ondelete="CASCADE"), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("days", sa.Float(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("request_id", sa.String(), sa.ForeignKey("leave_requests.id", ondelete="SET NULL"), nullable=True),
        sa.Column("actor_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("entry_date", sa.Date(), nullable=False),
        sa.Column("dedupe_key", sa.String(), nullable=True, unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("leave_ledger_user_type_year_idx", "leave_ledger", ["user_id", "leave_type_id", "year"])

    op.add_column("leave_requests", sa.Column("sandwich_days", sa.Float(), nullable=False, server_default="0"))
    op.add_column("leave_requests", sa.Column("lop_days", sa.Float(), nullable=False, server_default="0"))
    op.add_column("leave_requests", sa.Column("day_breakdown", JSONB(), nullable=True))

    # Opening backfill: legacy entitlements become the ledger's opening rows.
    conn = op.get_bind()
    rows = conn.execute(sa.text(
        """
        SELECT b.user_id, b.leave_type_id, b.year,
               COALESCE(b.entitled, 0) + COALESCE(b.carried_forward, 0) AS opening
        FROM leave_balances b
        JOIN leave_types t ON t.id = b.leave_type_id
        WHERE t.accrual = 'monthly' AND t.kind = 'leave' AND t.paid = true
          AND COALESCE(b.entitled, 0) + COALESCE(b.carried_forward, 0) <> 0
        """
    )).fetchall()
    for r in rows:
        conn.execute(sa.text(
            """
            INSERT INTO leave_ledger (id, user_id, leave_type_id, year, kind, days,
                                      note, entry_date, dedupe_key)
            VALUES (:id, :uid, :tid, :yr, 'adjustment', :days,
                    'Opening balance (migrated from legacy entitlement)', :ed, :dk)
            """
        ), {
            "id": str(uuid.uuid4()), "uid": r.user_id, "tid": r.leave_type_id,
            "yr": r.year, "days": float(r.opening),
            "ed": date(r.year, 1, 1),
            "dk": f"opening:{r.user_id}:{r.leave_type_id}:{r.year}",
        })


def downgrade() -> None:
    # Lossy: drops the event history (grants, adjustments, reversal notes).
    op.drop_column("leave_requests", "day_breakdown")
    op.drop_column("leave_requests", "lop_days")
    op.drop_column("leave_requests", "sandwich_days")
    op.drop_index("leave_ledger_user_type_year_idx", table_name="leave_ledger")
    op.drop_table("leave_ledger")
