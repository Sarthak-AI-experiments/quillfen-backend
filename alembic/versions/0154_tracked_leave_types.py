"""Attendance audit follow-ups (Satish 2026-09-19).

1. users.attendance_tracked — roles that never write daily notes read as 'not tracked', not 'absent'.
2. Leave types collapse to the canonical four: Paid Leave (PL), Unpaid Leave (UNPAID), Work From Home (WFH),
   Compensatory Off (COMP_OFF). Extra rows of the same kind are retired; any request still pointing at a retired
   type moves to the canonical one. Balances/ledger of retired types are left in place (historical, hidden).

Idempotent: safe to re-run.
"""
from datetime import datetime, timezone

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0154_tracked_leave_types"
down_revision = "0153_drop_system_project"
branch_labels = None
depends_on = None


def _has_column(table, col):
    return col in {c["name"] for c in inspect(op.get_bind()).get_columns(table)}


def upgrade():
    if not _has_column("users", "attendance_tracked"):
        op.add_column("users", sa.Column("attendance_tracked", sa.Boolean(), nullable=False, server_default="true"))

    bind = op.get_bind()
    rows = bind.execute(sa.text("select id, code, kind, paid, active, deleted_at from leave_types")).mappings().all()
    by_code = {r["code"]: r for r in rows}

    def canonical(kind, paid):
        if kind == "wfh":
            return by_code.get("WFH")
        if kind == "comp_off":
            return by_code.get("COMP_OFF")
        if kind == "leave" and not paid:
            return by_code.get("UNPAID")
        # paid leave: the active monthly one (PL in production; PAID on a fresh seed)
        for code in ("PL", "PAID"):
            r = by_code.get(code)
            if r and r["deleted_at"] is None:
                return r
        return by_code.get("PL") or by_code.get("PAID")

    canon_ids = set()
    for code, name in (("PL", "Paid Leave"), ("PAID", "Paid Leave"), ("UNPAID", "Unpaid Leave"), ("WFH", "Work From Home"), ("COMP_OFF", "Compensatory Off")):
        r = by_code.get(code)
        if not r:
            continue
        target = canonical(r["kind"], r["paid"])
        if target and target["id"] == r["id"]:
            canon_ids.add(r["id"])
            bind.execute(sa.text("update leave_types set name=:n, active=true, deleted_at=null where id=:id"), {"n": name, "id": r["id"]})

    now = datetime.now(timezone.utc)
    for r in rows:
        if r["id"] in canon_ids:
            continue
        target = canonical(r["kind"], r["paid"])
        if not target or target["id"] == r["id"]:
            continue
        bind.execute(sa.text("update leave_requests set leave_type_id=:t where leave_type_id=:s"), {"t": target["id"], "s": r["id"]})
        bind.execute(sa.text("update leave_types set active=false, deleted_at=coalesce(deleted_at, :now) where id=:id"), {"now": now, "id": r["id"]})


def downgrade():
    op.drop_column("users", "attendance_tracked")
