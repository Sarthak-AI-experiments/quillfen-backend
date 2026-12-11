"""ai screener — sessions, turns, media.

The AI-interviewer module. There is no per-role kit or question bank: the
engine derives what to probe from the JD (required_skills, seniority, YOE) plus
the resume, and stores that derived plan on the session as `blueprint`.

Sessions snapshot the resume text, JD and blueprint they ran against so a score
stays reproducible after the CV or requirement is edited, and invite tokens are
stored hashed so a leaked row can't grant interview access.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0076_ai_screener"
down_revision = "0075_jd_positions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "screening_sessions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("candidate_id", sa.String(), sa.ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False),
        sa.Column("jd_id", sa.String(), sa.ForeignKey("job_descriptions.id", ondelete="SET NULL"), nullable=True),
        sa.Column("interview_report_id", sa.String(),
                  sa.ForeignKey("interview_reports.id", ondelete="SET NULL"), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="draft"),
        sa.Column("attempt_no", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("invite_token_hash", sa.String(), nullable=True, unique=True),
        sa.Column("invite_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("invite_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("invite_opened_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consent_given_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consent_text_version", sa.String(), nullable=True),
        sa.Column("consent_ip", sa.String(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_sec", sa.Integer(), nullable=True),
        sa.Column("resume_text", sa.Text(), nullable=True),
        sa.Column("resume_document_id", sa.String(),
                  sa.ForeignKey("documents.id", ondelete="SET NULL"), nullable=True),
        sa.Column("jd_snapshot", postgresql.JSONB(), nullable=True),
        sa.Column("blueprint", postgresql.JSONB(), nullable=True),
        sa.Column("max_duration_min", sa.Integer(), nullable=True),
        sa.Column("max_questions", sa.Integer(), nullable=True),
        sa.Column("overall_score", sa.Float(), nullable=True),
        sa.Column("recommendation", sa.String(), nullable=True),
        sa.Column("topic_scores", postgresql.JSONB(), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("outcome_reason", sa.Text(), nullable=True),
        sa.Column("engine_version", sa.String(), nullable=True),
        sa.Column("integrity_flags", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("llm_provider", sa.String(), nullable=True),
        sa.Column("llm_model", sa.String(), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("audio_in_sec", sa.Integer(), nullable=True),
        sa.Column("audio_out_sec", sa.Integer(), nullable=True),
        sa.Column("cost_usd", sa.Float(), nullable=True),
        sa.Column("created_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "overall_score IS NULL OR (overall_score >= 0 AND overall_score <= 10)",
            name="screening_sessions_score_chk",
        ),
    )
    # One live attempt per candidate per JD; terminal states excluded so a
    # deliberate re-screen can still be invited later.
    op.create_index(
        "screening_sessions_live_uniq", "screening_sessions",
        ["candidate_id", "jd_id"], unique=True,
        postgresql_where=sa.text(
            "deleted_at IS NULL AND status IN ('draft','invited','in_progress')"
        ),
    )
    op.create_index("screening_sessions_status_idx", "screening_sessions", ["status"])
    op.create_index("screening_sessions_candidate_idx", "screening_sessions",
                    ["candidate_id", "created_at"])
    op.create_index("screening_sessions_jd_idx", "screening_sessions", ["jd_id", "status"])
    op.create_index("screening_sessions_report_idx", "screening_sessions",
                    ["interview_report_id"])
    op.create_index("screening_sessions_integrity_gin_idx", "screening_sessions",
                    ["integrity_flags"], postgresql_using="gin")

    op.create_table(
        "screening_turns",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("session_id", sa.String(),
                  sa.ForeignKey("screening_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False, server_default="question"),
        sa.Column("topic_key", sa.String(), nullable=True),
        sa.Column("probe_depth", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("question_text", sa.Text(), nullable=True),
        sa.Column("answer_text", sa.Text(), nullable=True),
        sa.Column("audio_start_sec", sa.Float(), nullable=True),
        sa.Column("audio_end_sec", sa.Float(), nullable=True),
        sa.Column("answer_latency_ms", sa.Integer(), nullable=True),
        sa.Column("stt_confidence", sa.Float(), nullable=True),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("score_rationale", sa.Text(), nullable=True),
        sa.Column("flags", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.UniqueConstraint("session_id", "seq", name="screening_turns_seq_uniq"),
        sa.CheckConstraint("score IS NULL OR (score >= 0 AND score <= 10)",
                           name="screening_turns_score_chk"),
    )
    op.create_index("screening_turns_session_idx", "screening_turns", ["session_id", "seq"])
    op.create_index("screening_turns_topic_idx", "screening_turns",
                    ["session_id", "topic_key"])

    op.create_table(
        "screening_media",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("session_id", sa.String(),
                  sa.ForeignKey("screening_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("s3_key", sa.String(), nullable=False),
        sa.Column("chunk_seq", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("content_type", sa.String(), nullable=True),
        sa.Column("size_bytes", sa.Integer(), nullable=True),
        sa.Column("duration_sec", sa.Float(), nullable=True),
        sa.Column("offset_sec", sa.Float(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.UniqueConstraint("session_id", "kind", "chunk_seq",
                            name="screening_media_chunk_uniq"),
    )
    op.create_index("screening_media_session_idx", "screening_media",
                    ["session_id", "kind", "chunk_seq"])
    op.create_index("screening_media_expiry_idx", "screening_media", ["expires_at"])


def downgrade() -> None:
    op.drop_table("screening_media")
    op.drop_table("screening_turns")
    op.drop_table("screening_sessions")
