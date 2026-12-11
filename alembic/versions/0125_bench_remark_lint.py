"""Clear the import provenance out of bench remarks.

Every imported resource's remark read 'Imported from Notion bench board
(Active Current Bench), 2026-08-30.' — provenance masquerading as working
memory, four lines tall, in the column that should carry the freshest human
note. The event trail already records how each resource arrived; the remark
goes back to being the RM's space. Only exact import sentences are cleared —
anything a human appended stays.
"""
from alembic import op

revision = "0125_bench_remark_lint"
down_revision = "0124_bd_lead_source"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(r"""
        UPDATE candidates
           SET notes = NULL
         WHERE notes ~ '^Imported from Notion bench board \([^)]*\), \d{4}-\d{2}-\d{2}\.?\s*$'
    """)


def downgrade() -> None:
    pass
