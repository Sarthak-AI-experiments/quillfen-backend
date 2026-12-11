"""Learning Management System.

Course = Module[] = Lesson[]
Lesson types: video | document | text | link | quiz
Enrollment links a learner to a course; LessonProgress / QuizAttempt are per-attempt
audit rows. Certificate is auto-issued on completion of a course flagged for it.
"""
import uuid
from sqlalchemy import Column, String, Text, DateTime, Date, ForeignKey, Index, Boolean, Integer, Float
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


class LmsCategory(Base):
    """Hierarchical category tree (unbounded depth via parent_id self-FK)."""
    __tablename__ = "lms_categories"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String, nullable=False)
    slug = Column(String, nullable=False, unique=True)
    parent_id = Column(String, ForeignKey("lms_categories.id", ondelete="CASCADE"), nullable=True)
    description = Column(Text, nullable=True)
    icon = Column(String, nullable=True)
    color = Column(String, nullable=True)
    order = Column(Integer, nullable=False, default=0)
    active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("lms_categories_parent_idx", "parent_id"),
        Index("lms_categories_slug_idx", "slug"),
    )


class LmsCourse(Base):
    __tablename__ = "lms_courses"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    code = Column(String, nullable=False, unique=True)
    title = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    cover_image_s3_key = Column(String, nullable=True)
    category_id = Column(String, ForeignKey("lms_categories.id", ondelete="SET NULL"), nullable=True)
    tags = Column(JSONB, nullable=False, default=list, server_default="[]")  # list[str]

    visibility = Column(String, nullable=False, default="draft")  # draft | published | archived
    difficulty = Column(String, nullable=True)                    # beginner | intermediate | advanced
    estimated_minutes = Column(Integer, nullable=True)

    # Quiz / assessment config
    pass_threshold_pct = Column(Integer, nullable=False, default=70)
    max_attempts = Column(Integer, nullable=False, default=3)
    cooldown_hours = Column(Integer, nullable=False, default=24)

    # Certificate
    issues_certificate = Column(Boolean, nullable=False, default=False)

    # Prereqs: list of course_ids that must be completed first
    prerequisite_course_ids = Column(JSONB, nullable=False, default=list, server_default="[]")

    author_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    custom_fields = Column(JSONB, nullable=False, default=dict, server_default="{}")
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    published_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("lms_courses_visibility_idx", "visibility"),
        Index("lms_courses_category_idx", "category_id"),
        Index("lms_courses_code_idx", "code"),
        Index("lms_courses_custom_fields_gin_idx", "custom_fields", postgresql_using="gin"),
    )


class LmsModule(Base):
    """A section of a course."""
    __tablename__ = "lms_modules"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    course_id = Column(String, ForeignKey("lms_courses.id", ondelete="CASCADE"), nullable=False)
    title = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    order = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("lms_modules_course_idx", "course_id"),
    )


class LmsLesson(Base):
    """One unit within a module. Type drives the player UI."""
    __tablename__ = "lms_lessons"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    module_id = Column(String, ForeignKey("lms_modules.id", ondelete="CASCADE"), nullable=False)
    title = Column(String, nullable=False)
    type = Column(String, nullable=False)  # video | document | text | link | quiz
    order = Column(Integer, nullable=False, default=0)

    # Per-type content (sparsely used — only the fields relevant to `type`)
    body = Column(Text, nullable=True)               # text type: rich text/markdown
    video_s3_key = Column(String, nullable=True)     # video type: uploaded MP4
    document_s3_key = Column(String, nullable=True)  # document type: PDF
    external_url = Column(String, nullable=True)     # link type, or external video
    duration_seconds = Column(Integer, nullable=True)

    quiz_id = Column(String, ForeignKey("lms_quizzes.id", ondelete="SET NULL"), nullable=True)

    custom_fields = Column(JSONB, nullable=False, default=dict, server_default="{}")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("lms_lessons_module_idx", "module_id"),
        Index("lms_lessons_type_idx", "type"),
        Index("lms_lessons_custom_fields_gin_idx", "custom_fields", postgresql_using="gin"),
    )


class LmsQuiz(Base):
    """A set of questions. Settings live here; questions are separate rows."""
    __tablename__ = "lms_quizzes"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    title = Column(String, nullable=False)
    description = Column(Text, nullable=True)

    pass_threshold_pct = Column(Integer, nullable=True)   # nullable → fall back to course threshold
    time_limit_minutes = Column(Integer, nullable=True)
    randomize_questions = Column(Boolean, nullable=False, default=False)
    randomize_answers = Column(Boolean, nullable=False, default=False)
    show_feedback = Column(String, nullable=False, default="end")  # immediate | end | never

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class LmsQuizQuestion(Base):
    __tablename__ = "lms_quiz_questions"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    quiz_id = Column(String, ForeignKey("lms_quizzes.id", ondelete="CASCADE"), nullable=False)
    type = Column(String, nullable=False)  # single_choice | multi_choice | true_false | short_answer
    prompt = Column(Text, nullable=False)
    explanation = Column(Text, nullable=True)
    points = Column(Integer, nullable=False, default=1)
    order = Column(Integer, nullable=False, default=0)

    # Answer config
    # Choices stored as JSONB list of {id, text, correct: bool}.
    # short_answer: choices is null; correct_answers list is on the question itself.
    choices = Column(JSONB, nullable=True)
    correct_answers = Column(JSONB, nullable=True)  # list[str] for short_answer (case-insensitive exact match)

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("lms_quiz_questions_quiz_idx", "quiz_id"),
    )


class LmsEnrollment(Base):
    __tablename__ = "lms_enrollments"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    course_id = Column(String, ForeignKey("lms_courses.id", ondelete="CASCADE"), nullable=False)

    status = Column(String, nullable=False, default="not_started")
    # not_started | in_progress | completed | failed

    assigned_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    self_enrolled = Column(Boolean, nullable=False, default=False)
    assigned_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    due_date = Column(Date, nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)

    score_pct = Column(Integer, nullable=True)
    attempts_used = Column(Integer, nullable=False, default=0)
    last_attempt_at = Column(DateTime(timezone=True), nullable=True)
    current_lesson_id = Column(String, ForeignKey("lms_lessons.id", ondelete="SET NULL"), nullable=True)

    custom_fields = Column(JSONB, nullable=False, default=dict, server_default="{}")
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("lms_enrollments_user_course_uniq", "user_id", "course_id", unique=True),
        Index("lms_enrollments_status_idx", "status"),
        Index("lms_enrollments_due_idx", "due_date"),
        Index("lms_enrollments_custom_fields_gin_idx", "custom_fields", postgresql_using="gin"),
    )


class LmsLessonProgress(Base):
    """Per (enrollment, lesson) progress row. Created lazily when learner opens lesson."""
    __tablename__ = "lms_lesson_progress"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    enrollment_id = Column(String, ForeignKey("lms_enrollments.id", ondelete="CASCADE"), nullable=False)
    lesson_id = Column(String, ForeignKey("lms_lessons.id", ondelete="CASCADE"), nullable=False)

    completed_at = Column(DateTime(timezone=True), nullable=True)
    time_spent_seconds = Column(Integer, nullable=False, default=0)
    video_position_seconds = Column(Integer, nullable=False, default=0)
    last_accessed_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("lms_lesson_progress_enroll_idx", "enrollment_id"),
        Index("lms_lesson_progress_unique", "enrollment_id", "lesson_id", unique=True),
    )


class LmsQuizAttempt(Base):
    __tablename__ = "lms_quiz_attempts"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    enrollment_id = Column(String, ForeignKey("lms_enrollments.id", ondelete="CASCADE"), nullable=False)
    quiz_id = Column(String, ForeignKey("lms_quizzes.id", ondelete="CASCADE"), nullable=False)
    lesson_id = Column(String, ForeignKey("lms_lessons.id", ondelete="SET NULL"), nullable=True)

    attempt_number = Column(Integer, nullable=False, default=1)
    started_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    submitted_at = Column(DateTime(timezone=True), nullable=True)

    answers = Column(JSONB, nullable=False, default=dict, server_default="{}")  # {question_id: answer}
    score_points = Column(Integer, nullable=True)
    score_max_points = Column(Integer, nullable=True)
    score_pct = Column(Integer, nullable=True)
    passed = Column(Boolean, nullable=True)

    __table_args__ = (
        Index("lms_quiz_attempts_enroll_idx", "enrollment_id"),
        Index("lms_quiz_attempts_quiz_idx", "quiz_id"),
    )


class LmsCertificate(Base):
    __tablename__ = "lms_certificates"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    enrollment_id = Column(String, ForeignKey("lms_enrollments.id", ondelete="CASCADE"), nullable=False, unique=True)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    course_id = Column(String, ForeignKey("lms_courses.id", ondelete="CASCADE"), nullable=False)
    verification_code = Column(String, nullable=False, unique=True)
    issued_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    s3_key = Column(String, nullable=True)  # PDF location once generated

    __table_args__ = (
        Index("lms_certificates_user_idx", "user_id"),
        Index("lms_certificates_verify_idx", "verification_code"),
    )


class LmsCourseAudit(Base):
    """Append-only audit log of course-authoring changes and enrollment state changes."""
    __tablename__ = "lms_course_audits"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    course_id = Column(String, ForeignKey("lms_courses.id", ondelete="CASCADE"), nullable=True)
    enrollment_id = Column(String, ForeignKey("lms_enrollments.id", ondelete="CASCADE"), nullable=True)
    actor_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    action = Column(String, nullable=False)
    note = Column(Text, nullable=True)
    diff = Column(JSONB, nullable=False, default=dict, server_default="{}")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("lms_course_audits_course_idx", "course_id"),
        Index("lms_course_audits_enrollment_idx", "enrollment_id"),
    )
