"""Rename "Project Incentive" → "Performance Variable".
Satish 2026-09-28: the component is used for both Developers and Business Developers, so the
name and the condition attached to it must not read as a developer-deployment incentive.
The code stays `project_incentive` (it is a key, not a label). Open offers store the name in
their variable rows, so the rename is carried into them as 0147 did; issued PDFs are untouched.
"""
import json
from alembic import op
import sqlalchemy as sa

revision = "0157_performance_variable"
down_revision = "0156_sow_access_codes"
branch_labels = None
depends_on = None

NAME = "Performance Variable"
TEXT = ("The variable pay includes a Performance Variable of up to {amount} a year, paid {cadence} "
        "against the performance targets agreed for your role.")


def upgrade():
    conn = op.get_bind()
    conn.execute(sa.text("update salary_components set name=:n, letter_text=:t where code='project_incentive'"), {"n": NAME, "t": TEXT})
    rows = conn.execute(sa.text("select id, variable_components from offers where variable_components::text ilike '%Project Incentive%'")).fetchall()
    for oid, vc in rows:
        items = vc if isinstance(vc, list) else json.loads(vc or "[]")
        changed = False
        for v in items:
            if (v.get("name") or "").strip().lower() == "project incentive" or v.get("code") == "project_incentive":
                if v.get("name") != NAME:
                    v["name"] = NAME; v.setdefault("code", "project_incentive"); changed = True
        if changed:
            conn.execute(sa.text("update offers set variable_components=cast(:v as jsonb) where id=:i"), {"v": json.dumps(items), "i": oid})


def downgrade():
    pass
