"""Add html_body + merge_vars to onboarding_doc_templates and seed 7 HR letters
from the Zoho People snapshot.

HR letters (relieving / experience / etc.) were previously `hr_uploaded` rows
where HR had to manually upload a PDF. With these columns, the same row carries
a Jinja-style HTML body that the backend renders to PDF on demand — keeping
template content version-controlled and editable from the existing admin UI.

Seed maps Zoho People mail-merge templates onto existing offboarding rows where
the names match, and creates new rows for the ones we don't have yet.

Idempotent: never overwrites a non-null html_body on an existing row.

Revision ID: 0045_letter_html
Revises: 0044_wfh_disable_auto_approve
"""
import json
import uuid
from pathlib import Path
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0045_letter_html"
down_revision: Union[str, None] = "0044_wfh_disable_auto_approve"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Map an existing `code` (or one we'll create) to (filename, display name,
# merge vars, kind, category, default order, description).
SEED_ROWS = [
    {
        # New row — Acme didn't have this before.
        "code": "offb_provisional_relieving_letter",
        "name": "Provisional Relieving Letter",
        "filename": "Provisional_Relieving_Letter.j2.html",
        "merge_vars": ["company_name", "current_date", "date_of_exit", "date_of_joining",
                       "date_of_resignation", "designation", "employee_id",
                       "first_name", "last_name", "permanent_address"],
        "kind": "offboarding", "category": "exit", "order": 49, "hr_uploaded": True,
        "description": "Issued while clearance is in progress, before the final Relieving Letter.",
    },
    {
        # Existing row from seed — just attach the html_body.
        "code": "offb_relieving_letter",
        "name": "Relieving letter",
        "filename": "Relieving_Letter.j2.html",
        "merge_vars": ["company_name", "current_date", "date_of_exit", "date_of_joining",
                       "designation", "employee_id", "first_name", "last_name",
                       "permanent_address"],
    },
    {
        "code": "offb_experience_letter",
        "name": "Experience letter",
        "filename": "Experience_Letter_Template.j2.html",
        "merge_vars": ["company_name", "date_of_exit", "date_of_joining", "date_of_request",
                       "designation", "employee_id", "first_name", "last_name"],
    },
    {
        # New row — combined experience + relieving variant.
        "code": "offb_experience_relieving_letter",
        "name": "Experience & Relieving Letter (combined)",
        "filename": "Experience_Relieving_Letter.j2.html",
        "merge_vars": ["company_name", "current_date", "date_of_exit", "date_of_joining",
                       "date_of_resignation", "designation", "employee_id",
                       "first_name", "last_name"],
        "kind": "offboarding", "category": "exit", "order": 52, "hr_uploaded": True,
        "description": "Single letter combining experience certificate and relieving acknowledgement.",
    },
    {
        # New row — alternative exit-form-driven variant.
        "code": "offb_relieving_letter_exit_variant",
        "name": "Relieving Letter (Exit form variant)",
        "filename": "Relieving_Letter_-_Exit.j2.html",
        "merge_vars": ["company_name", "date_of_exit", "date_of_joining", "designation",
                       "employee_id", "first_name", "last_name", "permanent_address",
                       "separation_date"],
        "kind": "offboarding", "category": "exit", "order": 50, "hr_uploaded": True,
        "description": "Alternate relieving letter wording, used when separation_date differs from date_of_exit.",
    },
    {
        # New row — alternative experience-letter-from-exit-flow variant.
        "code": "offb_experience_letter_exit_variant",
        "name": "Experience Letter (Exit form variant)",
        "filename": "Experience_Letter_Template_-_Exit2.j2.html",
        "merge_vars": ["company_name", "date_of_exit", "date_of_joining", "date_of_request",
                       "designation", "employee_id", "first_name", "last_name"],
        "kind": "offboarding", "category": "exit", "order": 51, "hr_uploaded": True,
        "description": "Alternate experience-letter wording.",
    },
    {
        # New row — a generic in-employment letter that doesn't fit offboarding.
        "code": "designation_change_letter",
        "name": "Designation Change Letter",
        "filename": "Designation_Change.j2.html",
        "merge_vars": ["company_name", "current_date", "designation", "employee_id",
                       "first_name", "last_name"],
        "kind": "onboarding", "category": "employment", "order": 99, "hr_uploaded": True,
        "description": "Issued when an employee's designation changes mid-employment.",
    },
]


# Templates ship in .zoho-snapshot/letters/ at the repo root.
SNAPSHOT_DIR = Path(__file__).resolve().parents[3] / ".zoho-snapshot" / "letters"


def upgrade() -> None:
    op.add_column("onboarding_doc_templates",
                  sa.Column("html_body", sa.Text(), nullable=True))
    op.add_column("onboarding_doc_templates",
                  sa.Column("merge_vars", postgresql.JSONB(), nullable=False,
                            server_default="[]"))

    bind = op.get_bind()
    for row in SEED_ROWS:
        path = SNAPSHOT_DIR / row["filename"]
        if not path.exists():
            # Snapshot files missing in this env — admin can paste content later.
            continue
        body = path.read_text(encoding="utf-8")

        existing_id = bind.execute(
            sa.text("SELECT id, html_body FROM onboarding_doc_templates WHERE code = :c"),
            {"c": row["code"]},
        ).fetchone()

        if existing_id and existing_id[1]:
            # Don't overwrite admin-edited content.
            continue

        if existing_id:
            bind.execute(
                sa.text(
                    "UPDATE onboarding_doc_templates "
                    "SET html_body = :body, merge_vars = CAST(:vars AS jsonb) "
                    "WHERE id = :id"
                ),
                {"id": existing_id[0], "body": body,
                 "vars": json.dumps(row["merge_vars"])},
            )
        else:
            # Build a full INSERT for the new rows.
            bind.execute(
                sa.text("""
                    INSERT INTO onboarding_doc_templates
                        (id, code, name, description, category, kind, required,
                         multi_file, hr_uploaded, outbound, inapp_signable,
                         "order", active, html_body, merge_vars)
                    VALUES
                        (:id, :code, :name, :desc, :cat, :kind, true,
                         false, :hr, false, false,
                         :ord, true, :body, CAST(:vars AS jsonb))
                """),
                {
                    "id": str(uuid.uuid4()),
                    "code": row["code"],
                    "name": row["name"],
                    "desc": row.get("description"),
                    "cat": row.get("category", "exit"),
                    "kind": row.get("kind", "offboarding"),
                    "hr": row.get("hr_uploaded", True),
                    "ord": row.get("order", 50),
                    "body": body,
                    "vars": json.dumps(row["merge_vars"]),
                },
            )


def downgrade() -> None:
    op.drop_column("onboarding_doc_templates", "merge_vars")
    op.drop_column("onboarding_doc_templates", "html_body")
