"""Variable components: On-Site Incentive rename, market wording, full repayment.

Satish 2026-09-17: keep "Project Incentive", adopt "On-Site Incentive"; both
bonuses repayable in full; incentives read as deployment conditions.
Also carries the rename into offers still open (their variable rows store the
name), so the letter finds the component sentence.
"""
import json

from alembic import op
import sqlalchemy as sa

revision = "0147_incentive_wording"
down_revision = "0146_deployment_payroll"
branch_labels = None
depends_on = None

TEXTS = {
    "project_incentive": ("Project Incentive", "The variable pay includes a Project Incentive of up to {amount} a year, paid {cadence} while you are deployed on a client or internal production project."),
    "onsite_incentive": ("On-Site Incentive", "The variable pay includes an On-Site Incentive of up to {amount} a year, paid {cadence} while you work from the client's location."),
    "retention_bonus": ("Retention Bonus", "The variable pay includes a Retention Bonus of up to {amount} a year, paid {cadence} over a retention period of {months} months from your date of joining. If you resign or are dismissed for cause before completing it, the full amount paid to you under the Retention Bonus is repayable and may be recovered from your final settlement."),
}


def upgrade():
    conn = op.get_bind()
    for code, (name, text) in TEXTS.items():
        conn.execute(sa.text("update salary_components set name=:n, letter_text=:t where code=:c"), {"n": name, "t": text, "c": code})
    rows = conn.execute(sa.text("select id, variable_components from offers where variable_components::text like '%Project Incentive%' or variable_components::text like '%Retention Bonus%'")).fetchall()
    for oid, vc in rows:
        items = vc if isinstance(vc, list) else json.loads(vc or "[]")
        changed = False
        for v in items:
            nm = (v.get("name") or "").strip().lower()
            if nm in ("on site project incentive", "on-site project incentive", "on-site incentive"):
                v["name"], v["code"] = "On-Site Incentive", "onsite_incentive"; changed = True
            elif nm == "project incentive" and not v.get("code"):
                v["code"] = "project_incentive"; changed = True
            elif nm == "retention bonus" and not v.get("code"):
                v["code"] = "retention_bonus"; changed = True
        if changed:
            conn.execute(sa.text("update offers set variable_components=cast(:v as jsonb) where id=:i"), {"v": json.dumps(items), "i": oid})


def downgrade():
    pass
