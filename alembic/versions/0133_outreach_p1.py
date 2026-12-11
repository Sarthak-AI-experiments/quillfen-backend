"""Outreach P1 — stages and the opener slot on templates, BD signatures, CC.

templates.stage groups the Compose picker (cold | followup | warm | dormant);
templates.requires_opener marks the ones that need a personal line per
recipient. users.linkedin_url completes a BD's signature (name, designation
and phone already exist). email_outbox.cc carries the bd@ copy. The three
templates seeded by 0132 get their stages; five more join them.
"""
from alembic import op
import sqlalchemy as sa

revision = "0133_outreach_p1"
down_revision = "0132_outreach_templates"
branch_labels = None
depends_on = None

_OWNER = "(SELECT id FROM users WHERE email = 'admin@example.com' LIMIT 1)"

NEW = [
    ("Trigger — news & congrats", "b1a6c0e1-0004-4c1a-9a1a-000000000004", "cold", True,
     "Congratulations, {{first_name}} — and a quick hello from Acme",
     """Hi {{first_name}},

{{opener}}

I'm {{sender_first_name}} with Acme — we partner with growing technology teams when they need experienced IT talent for specific projects or periods of increased demand.

I'd love to learn what the team is building next and see if there's a way we could support as things ramp up.

Do you have 10 minutes this week for a quick call?"""),
    ("Follow-up 2 — last note", "b1a6c0e1-0005-4c1a-9a1a-000000000005", "followup", False,
     "Closing the loop, {{first_name}}",
     """Hi {{first_name}},

I'll stop here so I'm not adding noise to your inbox. If engineering capacity ever becomes a question at {{company}}, my details are below and I'll be glad to help.

Wishing you and the team a strong quarter."""),
    ("Meeting request", "b1a6c0e1-0006-4c1a-9a1a-000000000006", "warm", False,
     "15 minutes this week, {{first_name}}?",
     """Hi {{first_name}},

Thanks for the reply. A short call is the quickest way to see whether we fit — I'll bring two or three profiles that match what {{company}} is hiring for and you can tell me if I'm close.

Would any of these work for you? Tuesday 11:00, Wednesday 16:00 or Thursday 10:30 IST. If not, send a slot and I'll take it."""),
    ("Post-call thank-you", "b1a6c0e1-0007-4c1a-9a1a-000000000007", "warm", False,
     "Thanks for the time today, {{first_name}}",
     """Hi {{first_name}},

Thank you for the conversation today — it was useful to hear how {{company}} is planning the next phase.

As discussed, I'll come back with profiles that match the brief, along with rates and availability. If anything changes on your side in the meantime, just reply here.

Speak soon."""),
    ("Profiles share", "b1a6c0e1-0008-4c1a-9a1a-000000000008", "warm", True,
     "Profiles for {{company}}",
     """Hi {{first_name}},

{{opener}}

Each profile is available to start within two weeks and has been through our internal mock interview. Happy to set up conversations with any of them this week.

Which two or three would you like to meet first?"""),
]

STAGES = {
    "b1a6c0e1-0001-4c1a-9a1a-000000000001": "cold",
    "b1a6c0e1-0002-4c1a-9a1a-000000000002": "followup",
    "b1a6c0e1-0003-4c1a-9a1a-000000000003": "dormant",
}


def upgrade() -> None:
    op.add_column("users", sa.Column("linkedin_url", sa.String(300), nullable=True))
    op.add_column("templates", sa.Column("stage", sa.String(24), nullable=False, server_default="cold"))
    op.add_column("templates", sa.Column("requires_opener", sa.Boolean(), nullable=False, server_default=sa.text("false")))
    op.add_column("email_outbox", sa.Column("cc", sa.String(), nullable=True))
    conn = op.get_bind()
    for fam, stage in STAGES.items():
        conn.execute(sa.text("UPDATE templates SET stage = :s WHERE family_id = :f"), {"s": stage, "f": fam})
    for name, fam, stage, opener, subject, body in NEW:
        conn.execute(sa.text(f"""
            INSERT INTO templates (id, name, kind, version, family_id, status, subject, body, stage, requires_opener,
                                   created_by, approved_by, approved_at, created_at, updated_at)
            SELECT md5(random()::text || clock_timestamp()::text), :name, 'email', 1, :fam, 'approved',
                   :subject, :body, :stage, :opener, {_OWNER}, {_OWNER}, now(), now(), now()
            WHERE NOT EXISTS (SELECT 1 FROM templates WHERE family_id = :fam AND deleted_at IS NULL)
        """), {"name": name, "fam": fam, "subject": subject, "body": body, "stage": stage, "opener": opener})


def downgrade() -> None:
    conn = op.get_bind()
    for _, fam, *_rest in NEW:
        conn.execute(sa.text("DELETE FROM templates WHERE family_id = :fam"), {"fam": fam})
    op.drop_column("email_outbox", "cc")
    op.drop_column("templates", "requires_opener")
    op.drop_column("templates", "stage")
    op.drop_column("users", "linkedin_url")
