"""Seed the four canonical leave types: Paid Leave, Unpaid Leave, WFH, Comp Off.

Idempotent: inserts a row only when no row with the same `code` exists. Never
modifies, deactivates, or deletes existing leave types — tenants may have
customised them. The four canonical codes are intentionally short and stable
so payroll integrations + frontends can rely on them being present.

Why this migration exists: the LeaveType model + admin UI have shipped for
months but no seed step ever wrote the canonical four. New tenants come up
with an empty leave_types table; admins were creating them by hand, with
inconsistent names + colours. This migration fixes that without overwriting
anyone's manual work.

Revision ID: 0046_seed_canonical_leave_types
Revises: 0045_letter_html
"""
import uuid
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0046_seed_canonical_leave_types"
down_revision: Union[str, None] = "0045_letter_html"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# The four types every Acme One tenant should have on day 1.
# Colours mirror the People-module spec defaults so the UI looks consistent
# wherever a leave-type chip is rendered (Leaves tab, Team calendar, etc).
SEED_LEAVE_TYPES = [
    {
        "code": "PAID",
        "name": "Paid Leave",
        "color": "#5b8a52",          # green
        "paid": True,
        "kind": "leave",
        "default_annual_quota": 18,
        "accrual": "monthly",
        "carry_forward_cap": 6,
        "allow_half_day": True,
        "allow_negative": False,
    },
    {
        "code": "UNPAID",
        "name": "Unpaid Leave",
        "color": "#c25a3d",          # red
        "paid": False,
        "kind": "leave",
        "default_annual_quota": 0,
        "accrual": "upfront",
        "carry_forward_cap": 0,
        "allow_half_day": True,
        "allow_negative": True,      # by definition no balance to draw from
    },
    {
        "code": "WFH",
        "name": "Work from Home",
        "color": "#5d7a8a",          # blue
        "paid": True,
        "kind": "wfh",
        "default_annual_quota": 0,   # no quota — usage tracked but not capped
        "accrual": "upfront",
        "carry_forward_cap": 0,
        "allow_half_day": True,
        "allow_negative": False,
    },
    {
        "code": "COMP_OFF",
        "name": "Compensatory Off",
        "color": "#c89742",          # gold
        "paid": True,
        "kind": "comp_off",
        "default_annual_quota": 0,   # earned, not granted
        "accrual": "upfront",
        "carry_forward_cap": 0,
        "allow_half_day": True,
        "allow_negative": False,
    },
]


def upgrade() -> None:
    bind = op.get_bind()
    for row in SEED_LEAVE_TYPES:
        existing = bind.execute(
            sa.text("SELECT id FROM leave_types WHERE code = :c"),
            {"c": row["code"]},
        ).fetchone()
        if existing:
            # Don't touch tenant customisations.
            continue
        bind.execute(
            sa.text(
                """
                INSERT INTO leave_types
                    (id, code, name, color, paid, kind,
                     default_annual_quota, accrual, carry_forward_cap,
                     encashable, allow_half_day, allow_negative,
                     allow_backdate, active)
                VALUES
                    (:id, :code, :name, :color, :paid, :kind,
                     :quota, :accrual, :carry,
                     false, :half, :neg,
                     false, true)
                """
            ),
            {
                "id": str(uuid.uuid4()),
                "code": row["code"],
                "name": row["name"],
                "color": row["color"],
                "paid": row["paid"],
                "kind": row["kind"],
                "quota": row["default_annual_quota"],
                "accrual": row["accrual"],
                "carry": row["carry_forward_cap"],
                "half": row["allow_half_day"],
                "neg": row["allow_negative"],
            },
        )


def downgrade() -> None:
    # Only remove the canonical rows; preserve anything tenants added with
    # the same code by checking that `name` still matches the seed.
    bind = op.get_bind()
    for row in SEED_LEAVE_TYPES:
        bind.execute(
            sa.text(
                "DELETE FROM leave_types WHERE code = :c AND name = :n"
            ),
            {"c": row["code"], "n": row["name"]},
        )
