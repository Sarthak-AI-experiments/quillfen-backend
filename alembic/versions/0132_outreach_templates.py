"""Three starter outreach templates for the lead-gen team.

Plain-text bodies with {{first_name}} / {{company}} / {{designation}} merge
fields, filled by bd_leads._fill at send time. Approved on insert so they show
up in the Compose picker straight away; the team edits them in Lead Settings.
Idempotent by name; fixed family ids so re-running never forks a family.
"""
from alembic import op
import sqlalchemy as sa

revision = "0132_outreach_templates"
down_revision = "0131_clear_sample_leads"
branch_labels = None
depends_on = None

_OWNER = "(SELECT id FROM users WHERE email = 'admin@example.com' LIMIT 1)"

TEMPLATES = [
    ("Intro — engineering capacity", "b1a6c0e1-0001-4c1a-9a1a-000000000001",
     "{{first_name}}, extra engineering hands for {{company}}?",
     """Hi {{first_name}},

I lead business development at Acme Software. We place vetted engineers — Java, Python/AI-ML, data, QA automation, mobile — with product and services teams, on contract or contract-to-hire, usually inside two weeks.

If {{company}} has a role that has been open too long or a delivery crunch coming up, I would be glad to share two or three profiles that fit, no commitment.

Would a 15-minute call this week or next suit you?"""),
    ("Follow-up — gentle nudge", "b1a6c0e1-0002-4c1a-9a1a-000000000002",
     "Re: engineering capacity for {{company}}",
     """Hi {{first_name}},

Following up on my note last week. I know inboxes are busy, so a one-line reply is plenty: is hiring or bench capacity a topic for {{company}} this quarter?

If not now, I am happy to check back in a couple of months."""),
    ("Re-connect — after a quiet spell", "b1a6c0e1-0003-4c1a-9a1a-000000000003",
     "Checking in from Acme Software",
     """Hi {{first_name}},

It has been a while since we last spoke. A quick update from our side: we have added ready-to-deploy engineers in Python/AI-ML, data engineering and QA automation, several with recent client deployments.

If {{company}} has anything coming up where an extra pair of experienced hands would help, I would love to hear about it. Otherwise, no action needed — I will keep this brief."""),
]


def upgrade() -> None:
    conn = op.get_bind()
    for name, fam, subject, body in TEMPLATES:
        conn.execute(sa.text(f"""
            INSERT INTO templates (id, name, kind, version, family_id, status, subject, body,
                                   created_by, approved_by, approved_at, created_at, updated_at)
            SELECT md5(random()::text || clock_timestamp()::text), :name, 'email', 1, :fam, 'approved',
                   :subject, :body, {_OWNER}, {_OWNER}, now(), now(), now()
            WHERE NOT EXISTS (
                SELECT 1 FROM templates WHERE family_id = :fam AND deleted_at IS NULL)
        """), {"name": name, "fam": fam, "subject": subject, "body": body})


def downgrade() -> None:
    conn = op.get_bind()
    for _, fam, _, _ in TEMPLATES:
        conn.execute(sa.text("DELETE FROM templates WHERE family_id = :fam"), {"fam": fam})
