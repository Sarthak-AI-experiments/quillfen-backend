"""Coding exercise + per-answer suspicion.

sessions.coding JSONB:
  {challenge:{prompt,languages,starter_code}, language, code, runs:[...],
   telemetry:{keystrokes,paste_events,pasted_chars,time_spent_sec,tab_switches},
   submitted_at, verdict:{suspicion, reasons}}
turns.suspicion: clean|suspect|flagged (+ reason) — deterministic, from the
integrity signals recorded while that answer was being given.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0079_screening_coding"
down_revision = "0078_screening_identity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("screening_sessions", sa.Column("coding", postgresql.JSONB(), nullable=True))
    op.add_column("screening_turns", sa.Column("suspicion", sa.String(), nullable=True))
    op.add_column("screening_turns", sa.Column("suspicion_reason", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("screening_turns", "suspicion_reason")
    op.drop_column("screening_turns", "suspicion")
    op.drop_column("screening_sessions", "coding")
