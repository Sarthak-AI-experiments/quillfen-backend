"""Variable components carry their own letter sentence and default cadence.

HR feedback 2026-09-16: incentives are paid monthly subject to deployment, the
retention bonus runs over a 15/18-month period and is repayable — one generic
"linked to performance" sentence was wrong for all of them.
Placeholders: {name} {amount} {cadence} {months}.
"""
from alembic import op
import sqlalchemy as sa

revision = "0144_component_letter_text"
down_revision = "0143_letters"
branch_labels = None
depends_on = None


def _has_table(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def _has_column(table: str, column: str) -> bool:
    return any(c["name"] == column for c in sa.inspect(op.get_bind()).get_columns(table))

TEXTS = {
    "project_incentive": ("monthly", "The variable pay includes a Project Incentive of up to {amount} per year, paid {cadence}, subject to your deployment on a client project."),
    "onsite_incentive": ("monthly", "The variable pay includes an On-Site Project Incentive of up to {amount} per year, paid {cadence}, subject to the location of your client project deployment."),
    "retention_bonus": ("monthly", "The variable pay includes a Retention Bonus of up to {amount} per year, paid {cadence} over a retention period of {months} months from your date of joining. If you leave the company before completing that period, the Retention Bonus paid to you is repayable and may be recovered from your final settlement."),
    "contract_completion_bonus": ("on_completion", "The variable pay includes a Contract Completion Bonus of up to {amount}, paid on successful completion of your contract term. It is forfeited if you leave before the term ends."),
}


def upgrade():
    if not _has_column("salary_components", "default_cadence"):
        op.add_column("salary_components", sa.Column("default_cadence", sa.String(20)))
    if not _has_column("salary_components", "letter_text"):
        op.add_column("salary_components", sa.Column("letter_text", sa.Text()))
    conn = op.get_bind()
    for code, (cad, text) in TEXTS.items():
        conn.execute(sa.text("update salary_components set default_cadence=:c, letter_text=:t where code=:code"), {"c": cad, "t": text, "code": code})


def downgrade():
    op.drop_column("salary_components", "letter_text")
    op.drop_column("salary_components", "default_cadence")
