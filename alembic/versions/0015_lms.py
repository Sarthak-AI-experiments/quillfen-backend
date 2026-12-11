"""LMS: categories, courses, modules, lessons, quizzes, enrollments, progress, attempts, certs, audits

Revision ID: 0015_lms
Revises: 0014_offboarding_kind
Create Date: 2026-05-04
"""
from typing import Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0015_lms"
down_revision: Union[str, None] = "0014_offboarding_kind"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "lms_categories",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("slug", sa.String(), nullable=False, unique=True),
        sa.Column("parent_id", sa.String(), sa.ForeignKey("lms_categories.id", ondelete="CASCADE"), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("icon", sa.String(), nullable=True),
        sa.Column("color", sa.String(), nullable=True),
        sa.Column("order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("lms_categories_parent_idx", "lms_categories", ["parent_id"])
    op.create_index("lms_categories_slug_idx", "lms_categories", ["slug"])

    # Quizzes table is referenced by lessons, so create it before lessons.
    op.create_table(
        "lms_quizzes",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("pass_threshold_pct", sa.Integer(), nullable=True),
        sa.Column("time_limit_minutes", sa.Integer(), nullable=True),
        sa.Column("randomize_questions", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("randomize_answers", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("show_feedback", sa.String(), nullable=False, server_default="end"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "lms_quiz_questions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("quiz_id", sa.String(), sa.ForeignKey("lms_quizzes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("type", sa.String(), nullable=False),
        sa.Column("prompt", sa.Text(), nullable=False),
        sa.Column("explanation", sa.Text(), nullable=True),
        sa.Column("points", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("choices", postgresql.JSONB(), nullable=True),
        sa.Column("correct_answers", postgresql.JSONB(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("lms_quiz_questions_quiz_idx", "lms_quiz_questions", ["quiz_id"])

    op.create_table(
        "lms_courses",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("code", sa.String(), nullable=False, unique=True),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("cover_image_s3_key", sa.String(), nullable=True),
        sa.Column("category_id", sa.String(), sa.ForeignKey("lms_categories.id", ondelete="SET NULL"), nullable=True),
        sa.Column("tags", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("visibility", sa.String(), nullable=False, server_default="draft"),
        sa.Column("difficulty", sa.String(), nullable=True),
        sa.Column("estimated_minutes", sa.Integer(), nullable=True),
        sa.Column("pass_threshold_pct", sa.Integer(), nullable=False, server_default="70"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("cooldown_hours", sa.Integer(), nullable=False, server_default="24"),
        sa.Column("issues_certificate", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("prerequisite_course_ids", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("author_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("custom_fields", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("lms_courses_visibility_idx", "lms_courses", ["visibility"])
    op.create_index("lms_courses_category_idx", "lms_courses", ["category_id"])
    op.create_index("lms_courses_code_idx", "lms_courses", ["code"])
    op.create_index("lms_courses_custom_fields_gin_idx", "lms_courses", ["custom_fields"], postgresql_using="gin")

    op.create_table(
        "lms_modules",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("course_id", sa.String(), sa.ForeignKey("lms_courses.id", ondelete="CASCADE"), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("lms_modules_course_idx", "lms_modules", ["course_id"])

    op.create_table(
        "lms_lessons",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("module_id", sa.String(), sa.ForeignKey("lms_modules.id", ondelete="CASCADE"), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("type", sa.String(), nullable=False),
        sa.Column("order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("video_s3_key", sa.String(), nullable=True),
        sa.Column("document_s3_key", sa.String(), nullable=True),
        sa.Column("external_url", sa.String(), nullable=True),
        sa.Column("duration_seconds", sa.Integer(), nullable=True),
        sa.Column("quiz_id", sa.String(), sa.ForeignKey("lms_quizzes.id", ondelete="SET NULL"), nullable=True),
        sa.Column("custom_fields", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("lms_lessons_module_idx", "lms_lessons", ["module_id"])
    op.create_index("lms_lessons_type_idx", "lms_lessons", ["type"])
    op.create_index("lms_lessons_custom_fields_gin_idx", "lms_lessons", ["custom_fields"], postgresql_using="gin")

    op.create_table(
        "lms_enrollments",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("course_id", sa.String(), sa.ForeignKey("lms_courses.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="not_started"),
        sa.Column("assigned_by_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("self_enrolled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("score_pct", sa.Integer(), nullable=True),
        sa.Column("attempts_used", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("current_lesson_id", sa.String(), sa.ForeignKey("lms_lessons.id", ondelete="SET NULL"), nullable=True),
        sa.Column("custom_fields", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("lms_enrollments_user_course_uniq", "lms_enrollments", ["user_id", "course_id"], unique=True)
    op.create_index("lms_enrollments_status_idx", "lms_enrollments", ["status"])
    op.create_index("lms_enrollments_due_idx", "lms_enrollments", ["due_date"])
    op.create_index("lms_enrollments_custom_fields_gin_idx", "lms_enrollments", ["custom_fields"], postgresql_using="gin")

    op.create_table(
        "lms_lesson_progress",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("enrollment_id", sa.String(), sa.ForeignKey("lms_enrollments.id", ondelete="CASCADE"), nullable=False),
        sa.Column("lesson_id", sa.String(), sa.ForeignKey("lms_lessons.id", ondelete="CASCADE"), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("time_spent_seconds", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("video_position_seconds", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_accessed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("lms_lesson_progress_enroll_idx", "lms_lesson_progress", ["enrollment_id"])
    op.create_index("lms_lesson_progress_unique", "lms_lesson_progress", ["enrollment_id", "lesson_id"], unique=True)

    op.create_table(
        "lms_quiz_attempts",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("enrollment_id", sa.String(), sa.ForeignKey("lms_enrollments.id", ondelete="CASCADE"), nullable=False),
        sa.Column("quiz_id", sa.String(), sa.ForeignKey("lms_quizzes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("lesson_id", sa.String(), sa.ForeignKey("lms_lessons.id", ondelete="SET NULL"), nullable=True),
        sa.Column("attempt_number", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("answers", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("score_points", sa.Integer(), nullable=True),
        sa.Column("score_max_points", sa.Integer(), nullable=True),
        sa.Column("score_pct", sa.Integer(), nullable=True),
        sa.Column("passed", sa.Boolean(), nullable=True),
    )
    op.create_index("lms_quiz_attempts_enroll_idx", "lms_quiz_attempts", ["enrollment_id"])
    op.create_index("lms_quiz_attempts_quiz_idx", "lms_quiz_attempts", ["quiz_id"])

    op.create_table(
        "lms_certificates",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("enrollment_id", sa.String(), sa.ForeignKey("lms_enrollments.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("course_id", sa.String(), sa.ForeignKey("lms_courses.id", ondelete="CASCADE"), nullable=False),
        sa.Column("verification_code", sa.String(), nullable=False, unique=True),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("s3_key", sa.String(), nullable=True),
    )
    op.create_index("lms_certificates_user_idx", "lms_certificates", ["user_id"])
    op.create_index("lms_certificates_verify_idx", "lms_certificates", ["verification_code"])

    op.create_table(
        "lms_course_audits",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("course_id", sa.String(), sa.ForeignKey("lms_courses.id", ondelete="CASCADE"), nullable=True),
        sa.Column("enrollment_id", sa.String(), sa.ForeignKey("lms_enrollments.id", ondelete="CASCADE"), nullable=True),
        sa.Column("actor_id", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("diff", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("lms_course_audits_course_idx", "lms_course_audits", ["course_id"])
    op.create_index("lms_course_audits_enrollment_idx", "lms_course_audits", ["enrollment_id"])


def downgrade() -> None:
    for tbl in [
        "lms_course_audits", "lms_certificates", "lms_quiz_attempts",
        "lms_lesson_progress", "lms_enrollments",
        "lms_lessons", "lms_modules", "lms_courses",
        "lms_quiz_questions", "lms_quizzes", "lms_categories",
    ]:
        op.drop_table(tbl)
