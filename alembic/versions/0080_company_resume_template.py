"""Per-client resume template preference.

companies.resume_template_code holds the analyser HTML template code used for
that client's resumes. The analyser auto-selects it when a requirement for the
client is linked, so recruiters stop picking a template by hand.

Backfilled two ways, because run→requirement attachment only began 2026-08-27
and the ~1,100 historical runs predate it:
  1. run history — for each client, the template its own requirements actually
     produced most often (resume_runs joined through jd_assignments);
  2. name match — a client whose name matches a registered template code
     (e.g. "Appinventiv" → `appinventiv`), for clients rule 1 cannot see.
Everything else stays NULL and falls back to the house template at run time.
"""
from alembic import op
import sqlalchemy as sa

revision = "0080_company_resume_template"
down_revision = "0079_screening_coding"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("companies", sa.Column("resume_template_code", sa.String(), nullable=True))
    # Derive each client's preference from what its requirements already
    # produced — the feature ships configured instead of empty.
    op.execute(
        """
        WITH usage AS (
            SELECT j.client_company_id AS company_id,
                   r.html_template_code AS code,
                   count(*) AS runs,
                   row_number() OVER (
                       PARTITION BY j.client_company_id
                       ORDER BY count(*) DESC, max(r.created_at) DESC
                   ) AS rn
            FROM resume_runs r
            JOIN jd_assignments a ON a.resume_run_id = r.id
            JOIN job_descriptions j ON j.id = a.jd_id
            WHERE r.html_template_code IS NOT NULL
              AND j.client_company_id IS NOT NULL
            GROUP BY j.client_company_id, r.html_template_code
        )
        UPDATE companies c
           SET resume_template_code = u.code
        FROM usage u
        WHERE u.company_id = c.id AND u.rn = 1
        """
    )
    # Rule 2: client name matches a template code actually used in runs
    # (case/space/punctuation-insensitive), for clients rule 1 can't see.
    op.execute(
        """
        WITH codes AS (
            SELECT DISTINCT html_template_code AS code
            FROM resume_runs WHERE html_template_code IS NOT NULL
        )
        UPDATE companies c
           SET resume_template_code = k.code
        FROM codes k
        WHERE c.resume_template_code IS NULL
          AND c.company_type = 'client'
          AND c.deleted_at IS NULL
          AND regexp_replace(lower(c.name), '[^a-z0-9]', '', 'g')
              = regexp_replace(lower(k.code), '[^a-z0-9]', '', 'g')
        """
    )


def downgrade() -> None:
    op.drop_column("companies", "resume_template_code")
