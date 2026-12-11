"""HR letters (appointment, increment, relieving, experience) + compensation records."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0143_letters"
down_revision = "0142_offers_send"
branch_labels = None
depends_on = None


def _has_table(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def _has_column(table: str, column: str) -> bool:
    return any(c["name"] == column for c in sa.inspect(op.get_bind()).get_columns(table))


def upgrade():
    if _has_table("letters") and _has_table("compensation_records"):
        return  # idempotent: an aborted deploy may already have applied this
    op.create_table(
        "letters",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("ref_no", sa.String(40), unique=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("entity_id", sa.String(), sa.ForeignKey("legal_entities.id"), nullable=False),
        sa.Column("subject_user_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("subject_candidate_id", sa.String(), sa.ForeignKey("candidates.id", ondelete="SET NULL")),
        sa.Column("subject_name", sa.String(200), nullable=False),
        sa.Column("subject_email", sa.String(200)),
        sa.Column("employee_code", sa.String(40)),
        sa.Column("offer_id", sa.String(), sa.ForeignKey("offers.id", ondelete="SET NULL")),
        sa.Column("letter_date", sa.Date()),
        sa.Column("payload", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("annexure", postgresql.JSONB()),
        sa.Column("template_snapshot", postgresql.JSONB()),
        sa.Column("pdf_s3_key", sa.String()),
        sa.Column("generated_at", sa.DateTime(timezone=True)),
        sa.Column("created_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("letters_kind_created_idx", "letters", ["kind", "created_at"])
    op.create_index("letters_subject_user_idx", "letters", ["subject_user_id"])
    op.create_table(
        "compensation_records",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("entity_id", sa.String(), sa.ForeignKey("legal_entities.id"), nullable=False),
        sa.Column("subject_user_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("subject_candidate_id", sa.String(), sa.ForeignKey("candidates.id", ondelete="SET NULL")),
        sa.Column("subject_name", sa.String(200), nullable=False),
        sa.Column("effective_date", sa.Date(), nullable=False),
        sa.Column("designation", sa.String(120)),
        sa.Column("ctc_annual", sa.Integer(), nullable=False),
        sa.Column("variable_annual", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("epf", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("annexure", postgresql.JSONB()),
        sa.Column("template_snapshot", postgresql.JSONB()),
        sa.Column("source_kind", sa.String(20), nullable=False),
        sa.Column("letter_id", sa.String(), sa.ForeignKey("letters.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("comp_records_user_eff_idx", "compensation_records", ["subject_user_id", "effective_date"])
    op.create_index("comp_records_cand_eff_idx", "compensation_records", ["subject_candidate_id", "effective_date"])


def downgrade():
    op.drop_table("compensation_records")
    op.drop_table("letters")
