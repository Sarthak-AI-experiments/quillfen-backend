"""Backfill lms_lessons.order for modules whose lessons all share one value.

The course builder created every lesson with order=0 (modules were correctly
given an incrementing order, lessons were not). With all orders equal, the
outline fell back to an arbitrary row order, so lessons displayed out of
sequence (1.1, 1.3, 1.2; assessments ahead of their content). Because the
learner player gates linearly on that sequence, learners could land on a lesson
that was locked behind one listed after it.

The builder now assigns order on create. This repairs existing data by
numbering each module's lessons 0..n-1 by created_at — the order the author
added them, which is the closest available proxy for intended sequence.

Only modules where every lesson currently shares the same order are touched, so
any course whose order was deliberately set (or fixed via drag-and-drop) is
left alone. Irreversible in the sense that the previous all-zero state carries
no information to restore; downgrade is a no-op.

Revision ID: 0068_backfill_lesson_order
Revises: 0067_member_action_least_priv
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0068_backfill_lesson_order"
down_revision: Union[str, None] = "0067_member_action_least_priv"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()

    # Modules whose lessons are all on the same order value (>1 lesson).
    ambiguous = conn.execute(
        sa.text(
            "SELECT module_id FROM lms_lessons "
            "GROUP BY module_id "
            "HAVING COUNT(*) > 1 AND COUNT(DISTINCT \"order\") = 1"
        )
    ).scalars().all()

    for module_id in ambiguous:
        rows = conn.execute(
            sa.text(
                "SELECT id FROM lms_lessons WHERE module_id = :mid "
                "ORDER BY created_at, id"
            ),
            {"mid": module_id},
        ).scalars().all()
        for idx, lesson_id in enumerate(rows):
            conn.execute(
                sa.text('UPDATE lms_lessons SET "order" = :o WHERE id = :id'),
                {"o": idx, "id": lesson_id},
            )


def downgrade() -> None:
    # The pre-migration state (every lesson at the same order) holds no
    # information worth restoring, and resetting to 0 would reintroduce the bug.
    pass
