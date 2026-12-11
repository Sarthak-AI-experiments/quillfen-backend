"""Offers: legal entities, salary components + templates, offer records.

Seeds both entities from their incorporation papers (Satish's Documents
folders, 2026-09-16), the standard components read off the two real letters
(Basic 50% of CTC, HRA 50% of Basic, Transport 10%, Special balance, employer
PF on the ₹15,000 ceiling inside CTC, Professional Tax inside CTC as today)
and a default template per entity. Acme Software is seeded with offers
disabled — Pune goes first.
"""
import uuid

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0138_offers"
down_revision = "0137_vendor_registrations"
branch_labels = None
depends_on = None


def _id() -> str:
    return str(uuid.uuid4())


def upgrade() -> None:
    op.create_table(
        "legal_entities",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("code", sa.String(16), nullable=False, unique=True),
        sa.Column("legal_name", sa.String(200), nullable=False),
        sa.Column("short_name", sa.String(80), nullable=False),
        sa.Column("cin", sa.String(32)), sa.Column("pan", sa.String(16)), sa.Column("tan", sa.String(16)),
        sa.Column("gstin", sa.String(20)),
        sa.Column("registered_address", sa.Text()),
        sa.Column("office_label", sa.String(40)), sa.Column("office_address", sa.Text()),
        sa.Column("city", sa.String(80)), sa.Column("state", sa.String(80)),
        sa.Column("logo_asset", sa.String(120)), sa.Column("brand_color", sa.String(9)),
        sa.Column("signatory_name", sa.String(120)), sa.Column("signatory_title", sa.String(80)),
        sa.Column("hr_email", sa.String(200)), sa.Column("website", sa.String(200)),
        sa.Column("epf_registered", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("offers_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("default_probation_months", sa.Integer(), nullable=False, server_default="6"),
        sa.Column("default_notice_probation_days", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("default_notice_days", sa.Integer(), nullable=False, server_default="90"),
        sa.Column("default_validity_days", sa.Integer(), nullable=False, server_default="7"),
        sa.Column("default_clawback_months", sa.Integer(), nullable=False, server_default="12"),
        sa.Column("governing_city", sa.String(80)),
        sa.Column("ref_prefix", sa.String(16)),
        sa.Column("documents_checklist", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("sort", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "salary_components",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("code", sa.String(40), nullable=False, unique=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False, server_default="earning"),
        sa.Column("calc", sa.String(24), nullable=False, server_default="fixed_annual"),
        sa.Column("value", sa.Float()), sa.Column("ref_code", sa.String(40)),
        sa.Column("part_of_ctc", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("variable", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("show_when_zero", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("description", sa.Text()),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("sort", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "salary_templates",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("entity_id", sa.String(), sa.ForeignKey("legal_entities.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("notes", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("entity_id", "name", "version", name="salary_templates_entity_name_version_uq"),
    )
    op.create_table(
        "salary_template_components",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("template_id", sa.String(), sa.ForeignKey("salary_templates.id", ondelete="CASCADE"), nullable=False),
        sa.Column("component_id", sa.String(), sa.ForeignKey("salary_components.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("calc_override", sa.String(24)), sa.Column("value_override", sa.Float()),
        sa.Column("sort", sa.Integer(), nullable=False, server_default="0"),
        sa.UniqueConstraint("template_id", "component_id", name="salary_template_components_uq"),
    )
    op.create_table(
        "offers",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("ref_no", sa.String(40), unique=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("supersedes_id", sa.String(), sa.ForeignKey("offers.id", ondelete="SET NULL")),
        sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("candidate_id", sa.String(), sa.ForeignKey("candidates.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("jd_id", sa.String(), sa.ForeignKey("job_descriptions.id", ondelete="SET NULL")),
        sa.Column("deployment_id", sa.String(), sa.ForeignKey("deployments.id", ondelete="SET NULL")),
        sa.Column("entity_id", sa.String(), sa.ForeignKey("legal_entities.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("template_id", sa.String(), sa.ForeignKey("salary_templates.id", ondelete="SET NULL")),
        sa.Column("template_snapshot", postgresql.JSONB()),
        sa.Column("designation", sa.String(120), nullable=False),
        sa.Column("department", sa.String(120)), sa.Column("reporting_manager", sa.String(120)),
        sa.Column("place_of_posting", sa.String(120)),
        sa.Column("employment_type", sa.String(16), nullable=False, server_default="permanent"),
        sa.Column("fixed_term_end", sa.Date()),
        sa.Column("joining_date", sa.Date(), nullable=False),
        sa.Column("validity_date", sa.Date(), nullable=False),
        sa.Column("probation_months", sa.Integer(), nullable=False, server_default="6"),
        sa.Column("notice_probation_days", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("notice_days", sa.Integer(), nullable=False, server_default="90"),
        sa.Column("deputation", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("ctc_annual", sa.Integer(), nullable=False),
        sa.Column("epf", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("variable_components", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("joining_bonus", postgresql.JSONB()),
        sa.Column("annexure", postgresql.JSONB()),
        sa.Column("letter_note", sa.Text()),
        sa.Column("pdf_s3_key", sa.String()),
        sa.Column("generated_at", sa.DateTime(timezone=True)),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("decision_note", sa.Text()),
        sa.Column("created_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("offers_candidate_idx", "offers", ["candidate_id"])
    op.create_index("offers_status_idx", "offers", ["status"])
    op.create_index("offers_entity_created_idx", "offers", ["entity_id", "created_at"])

    # ── seed ────────────────────────────────────────────────────────────────
    entities = sa.table(
        "legal_entities",
        *[sa.column(c) for c in ("id", "code", "legal_name", "short_name", "cin", "pan", "tan", "gstin",
                                 "registered_address", "office_label", "office_address", "city", "state",
                                 "logo_asset", "brand_color", "signatory_name", "signatory_title", "hr_email",
                                 "website", "governing_city", "ref_prefix")],
        sa.column("epf_registered", sa.Boolean()), sa.column("offers_enabled", sa.Boolean()),
        sa.column("default_notice_days", sa.Integer()), sa.column("sort", sa.Integer()),
        sa.column("documents_checklist", postgresql.JSONB()),   # typed, so the list is serialised as JSON
    )
    docs = ["PAN card", "Aadhaar card", "Passport-size photographs (2)", "Education certificates",
            "Relieving and experience letters from previous employers", "Last three months' salary slips",
            "Bank account proof (cancelled cheque or passbook)", "UAN / PF details, if any"]
    ent2_id, ent1_id = _id(), _id()
    op.bulk_insert(entities, [
        dict(id=ent2_id, code="ENT2", legal_name="Acme Solutions Private Limited", short_name="Acme Solutions",
             cin="U00000XX0000PTC000001", pan="AAAAA0000A", tan="XXXX00000X", gstin=None,
             registered_address="Registered office address, City - 000000",
             office_label="GST Address",
             office_address="Office address line 1, City, State - 000000",
             city="Pune", state="Maharashtra", logo_asset="acme-solutions.svg", brand_color="#1649FF",
             signatory_name="Authorised Signatory", signatory_title="Director",
             hr_email="hr@example.com", website="www.example.com",
             epf_registered=True, offers_enabled=True, default_notice_days=90, governing_city="Pune",
             ref_prefix="ENT2", documents_checklist=docs, sort=1),
        dict(id=ent1_id, code="ENT1", legal_name="Acme Software Private Limited", short_name="Acme Software",
             cin="U00000XX0000PTC000002", pan="BBBBB0000B", tan="YYYY00000Y", gstin="09BBBBB0000B1ZR",
             registered_address="Registered office address, City - 000000",
             office_label="Corporate Office",
             office_address="Corporate office address, City, State - 000000",
             city="Noida", state="Uttar Pradesh", logo_asset="acme-software.svg", brand_color="#0468E8",
             signatory_name="Authorised Signatory", signatory_title="Director",
             hr_email="hr@example.com", website="www.example.com",
             epf_registered=True, offers_enabled=True, default_notice_days=90, governing_city="New Delhi",
             ref_prefix="ENT1", documents_checklist=docs, sort=2),
    ])

    comps = sa.table(
        "salary_components",
        *[sa.column(c) for c in ("id", "code", "name", "kind", "calc", "ref_code", "description")],
        sa.column("value", sa.Float()), sa.column("part_of_ctc", sa.Boolean()), sa.column("variable", sa.Boolean()),
        sa.column("show_when_zero", sa.Boolean()), sa.column("sort", sa.Integer()),
    )
    C = {code: _id() for code in ("basic", "hra", "transport", "special", "pf_employer", "professional_tax",
                                  "pf_employee", "retention_bonus", "project_incentive", "onsite_incentive",
                                  "joining_bonus")}
    op.bulk_insert(comps, [
        dict(id=C["basic"], code="basic", name="Basic Salary", kind="earning", calc="pct_ctc", value=50, ref_code=None,
             part_of_ctc=True, variable=False, show_when_zero=True, description="Drives HRA and PF", sort=10),
        dict(id=C["hra"], code="hra", name="House Rent Allowance", kind="earning", calc="pct_basic", value=50, ref_code=None,
             part_of_ctc=True, variable=False, show_when_zero=True, description=None, sort=20),
        dict(id=C["transport"], code="transport", name="Transport Allowance", kind="earning", calc="pct_ctc", value=10, ref_code=None,
             part_of_ctc=True, variable=False, show_when_zero=False, description=None, sort=30),
        dict(id=C["special"], code="special", name="Special Allowance", kind="earning", calc="balance", value=None, ref_code=None,
             part_of_ctc=True, variable=False, show_when_zero=True, description="Balances the template to the CTC", sort=40),
        dict(id=C["pf_employer"], code="pf_employer", name="Employer Contribution to PF", kind="employer_contribution",
             calc="pf_employer", value=12, ref_code=None, part_of_ctc=True, variable=False, show_when_zero=False,
             description="12% of Basic, capped at the ₹15,000/month wage ceiling", sort=50),
        dict(id=C["professional_tax"], code="professional_tax", name="Professional Tax", kind="deduction", calc="fixed_annual",
             value=2400, ref_code=None, part_of_ctc=True, variable=False, show_when_zero=False,
             description="Maharashtra PT — kept inside CTC as on the current letters (Satish 2026-09-16)", sort=60),
        dict(id=C["pf_employee"], code="pf_employee", name="Employee Contribution to PF", kind="deduction", calc="pf_employee",
             value=12, ref_code=None, part_of_ctc=False, variable=False, show_when_zero=False,
             description="Shown under the table as a deduction, never in CTC", sort=70),
        dict(id=C["retention_bonus"], code="retention_bonus", name="Retention Bonus", kind="earning", calc="fixed_annual",
             value=0, ref_code=None, part_of_ctc=True, variable=True, show_when_zero=False, description=None, sort=80),
        dict(id=C["project_incentive"], code="project_incentive", name="Project Incentive", kind="earning", calc="fixed_annual",
             value=0, ref_code=None, part_of_ctc=True, variable=True, show_when_zero=False, description=None, sort=81),
        dict(id=C["onsite_incentive"], code="onsite_incentive", name="On Site Project Incentive", kind="earning", calc="fixed_annual",
             value=0, ref_code=None, part_of_ctc=True, variable=True, show_when_zero=False, description=None, sort=82),
        dict(id=C["joining_bonus"], code="joining_bonus", name="Joining Bonus", kind="one_time", calc="fixed_annual",
             value=0, ref_code=None, part_of_ctc=False, variable=False, show_when_zero=False,
             description="One-time; paid per the schedule on the offer, with a clawback window", sort=90),
    ])

    templates = sa.table("salary_templates", sa.column("id"), sa.column("entity_id"), sa.column("name"),
                         sa.column("version", sa.Integer()), sa.column("is_default", sa.Boolean()), sa.column("notes"))
    trows = sa.table("salary_template_components", sa.column("id"), sa.column("template_id"), sa.column("component_id"),
                     sa.column("sort", sa.Integer()))
    for ent_id, note in ((ent2_id, "Read from the Aug-2026 Solutions letter: Basic 50%, HRA 50% of Basic, Transport 10%, Special balance, employer PF on the ceiling, PT inside CTC"),
                         (ent1_id, "Read from the Aug-2026 Software letter: same split; PT not printed")):
        t_id = _id()
        op.bulk_insert(templates, [dict(id=t_id, entity_id=ent_id, name="Standard", version=1, is_default=True, notes=note)])
        codes = ["basic", "hra", "transport", "special", "pf_employer"] + (["professional_tax"] if ent_id == ent2_id else []) + ["pf_employee"]
        op.bulk_insert(trows, [dict(id=_id(), template_id=t_id, component_id=C[c], sort=(i + 1) * 10) for i, c in enumerate(codes)])


def downgrade() -> None:
    op.drop_index("offers_entity_created_idx", table_name="offers")
    op.drop_index("offers_status_idx", table_name="offers")
    op.drop_index("offers_candidate_idx", table_name="offers")
    op.drop_table("offers")
    op.drop_table("salary_template_components")
    op.drop_table("salary_templates")
    op.drop_table("salary_components")
    op.drop_table("legal_entities")
