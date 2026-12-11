from pydantic import BaseModel, Field, model_validator
from typing import Optional, List, Dict, Any, Literal
from datetime import datetime, date


CourseVisibility = Literal["draft", "published", "archived"]
Difficulty = Literal["beginner", "intermediate", "advanced"]
EnrollmentStatus = Literal["not_started", "in_progress", "completed", "failed"]
LessonType = Literal["video", "document", "text", "link", "quiz"]
QuestionType = Literal["single_choice", "multi_choice", "true_false", "short_answer"]
ShowFeedback = Literal["immediate", "end", "never"]


# ─── Category ────────────────────────────────────────────────────────────
class CategoryBase(BaseModel):
    name: str
    slug: str
    parent_id: Optional[str] = None
    description: Optional[str] = None
    icon: Optional[str] = None
    color: Optional[str] = None
    order: int = 0
    active: bool = True


class CategoryCreate(CategoryBase):
    pass


class CategoryUpdate(BaseModel):
    name: Optional[str] = None
    slug: Optional[str] = None
    parent_id: Optional[str] = None
    description: Optional[str] = None
    icon: Optional[str] = None
    color: Optional[str] = None
    order: Optional[int] = None
    active: Optional[bool] = None


class CategoryOut(CategoryBase):
    id: str
    created_at: datetime
    updated_at: datetime


# ─── Quiz / Question ─────────────────────────────────────────────────────
class QuizQuestionCreate(BaseModel):
    type: QuestionType
    prompt: str
    explanation: Optional[str] = None
    points: int = 1
    order: int = 0
    choices: Optional[List[Dict[str, Any]]] = None  # [{id, text, correct: bool}]
    correct_answers: Optional[List[str]] = None     # short_answer only

    @model_validator(mode="after")
    def _validate(self) -> "QuizQuestionCreate":
        # Allow questions to be saved in an "in-progress" state (no correct answer
        # yet, empty prompt) so the inline editor can autosave. Completeness is
        # enforced when a learner starts an attempt.
        if self.type == "single_choice" and self.choices:
            correct = [c for c in self.choices if c.get("correct")]
            if len(correct) > 1:
                raise ValueError("single_choice may have at most one correct choice")
        return self


class QuizQuestionOut(BaseModel):
    id: str
    quiz_id: str
    type: str
    prompt: str
    explanation: Optional[str] = None
    points: int
    order: int
    choices: Optional[List[Dict[str, Any]]] = None
    correct_answers: Optional[List[str]] = None  # hidden for learners — see learner_view variant


class QuizQuestionLearnerView(BaseModel):
    """Question payload for learner — no correct flags / answers leaked."""
    id: str
    type: str
    prompt: str
    points: int
    order: int
    choices: Optional[List[Dict[str, Any]]] = None  # only id+text (correct stripped)


class QuizCreate(BaseModel):
    title: str
    description: Optional[str] = None
    pass_threshold_pct: Optional[int] = Field(default=None, ge=0, le=100)
    time_limit_minutes: Optional[int] = Field(default=None, ge=1)
    randomize_questions: bool = False
    randomize_answers: bool = False
    show_feedback: ShowFeedback = "end"


class QuizUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    pass_threshold_pct: Optional[int] = None
    time_limit_minutes: Optional[int] = None
    randomize_questions: Optional[bool] = None
    randomize_answers: Optional[bool] = None
    show_feedback: Optional[ShowFeedback] = None


class QuizOut(BaseModel):
    id: str
    title: str
    description: Optional[str] = None
    pass_threshold_pct: Optional[int] = None
    time_limit_minutes: Optional[int] = None
    randomize_questions: bool
    randomize_answers: bool
    show_feedback: str
    questions: List[QuizQuestionOut] = []


class QuizListItem(BaseModel):
    id: str
    title: str
    description: Optional[str] = None
    pass_threshold_pct: Optional[int] = None
    time_limit_minutes: Optional[int] = None
    question_count: int
    updated_at: datetime


# ─── Lesson ──────────────────────────────────────────────────────────────
class LessonCreate(BaseModel):
    title: str
    type: LessonType
    order: int = 0
    body: Optional[str] = None
    video_s3_key: Optional[str] = None
    document_s3_key: Optional[str] = None
    external_url: Optional[str] = None
    duration_seconds: Optional[int] = None
    quiz_id: Optional[str] = None
    custom_fields: Optional[Dict[str, Any]] = None


class LessonUpdate(BaseModel):
    title: Optional[str] = None
    type: Optional[LessonType] = None
    order: Optional[int] = None
    body: Optional[str] = None
    video_s3_key: Optional[str] = None
    document_s3_key: Optional[str] = None
    external_url: Optional[str] = None
    duration_seconds: Optional[int] = None
    quiz_id: Optional[str] = None
    custom_fields: Optional[Dict[str, Any]] = None


class LessonOut(BaseModel):
    id: str
    module_id: str
    title: str
    type: str
    order: int
    body: Optional[str] = None
    video_s3_key: Optional[str] = None
    document_s3_key: Optional[str] = None
    external_url: Optional[str] = None
    duration_seconds: Optional[int] = None
    quiz_id: Optional[str] = None
    custom_fields: Dict[str, Any] = {}


# ─── Module ──────────────────────────────────────────────────────────────
class ModuleCreate(BaseModel):
    title: str
    description: Optional[str] = None
    order: int = 0


class ModuleUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    order: Optional[int] = None


class ModuleOut(BaseModel):
    id: str
    course_id: str
    title: str
    description: Optional[str] = None
    order: int
    lessons: List[LessonOut] = []


# ─── Course ──────────────────────────────────────────────────────────────
class CourseCreate(BaseModel):
    code: str = Field(min_length=1, max_length=60)
    title: str = Field(min_length=1, max_length=200)
    description: Optional[str] = None
    cover_image_s3_key: Optional[str] = None
    category_id: Optional[str] = None
    tags: List[str] = []
    difficulty: Optional[Difficulty] = None
    estimated_minutes: Optional[int] = None
    pass_threshold_pct: int = 70
    max_attempts: int = 3
    cooldown_hours: int = 24
    issues_certificate: bool = False
    prerequisite_course_ids: List[str] = []
    custom_fields: Optional[Dict[str, Any]] = None


class CourseUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    cover_image_s3_key: Optional[str] = None
    category_id: Optional[str] = None
    tags: Optional[List[str]] = None
    visibility: Optional[CourseVisibility] = None
    difficulty: Optional[Difficulty] = None
    estimated_minutes: Optional[int] = None
    pass_threshold_pct: Optional[int] = None
    max_attempts: Optional[int] = None
    cooldown_hours: Optional[int] = None
    issues_certificate: Optional[bool] = None
    prerequisite_course_ids: Optional[List[str]] = None
    custom_fields: Optional[Dict[str, Any]] = None


class CourseOut(BaseModel):
    id: str
    code: str
    title: str
    description: Optional[str] = None
    cover_image_s3_key: Optional[str] = None
    category_id: Optional[str] = None
    tags: List[str] = []
    visibility: str
    difficulty: Optional[str] = None
    estimated_minutes: Optional[int] = None
    pass_threshold_pct: int
    max_attempts: int
    cooldown_hours: int
    issues_certificate: bool
    prerequisite_course_ids: List[str] = []
    author_id: Optional[str] = None
    custom_fields: Dict[str, Any] = {}
    published_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


class CourseDetailOut(CourseOut):
    """Course + nested modules + nested lessons (flat structure for the player)."""
    modules: List[ModuleOut] = []
    enrolled_count: int = 0


# ─── Enrollment ──────────────────────────────────────────────────────────
class EnrollmentAssign(BaseModel):
    """Bulk-assign a course to one or more users."""
    user_ids: List[str]
    course_id: str
    due_date: Optional[date] = None


class EnrollmentSelfEnroll(BaseModel):
    course_id: str


class EnrollmentOut(BaseModel):
    id: str
    user_id: str
    user_name: Optional[str] = None
    course_id: str
    course_title: Optional[str] = None
    course_code: Optional[str] = None
    status: str
    assigned_by_id: Optional[str] = None
    self_enrolled: bool
    assigned_at: datetime
    due_date: Optional[date] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    score_pct: Optional[int] = None
    attempts_used: int
    last_attempt_at: Optional[datetime] = None
    current_lesson_id: Optional[str] = None
    custom_fields: Dict[str, Any] = {}


class EnrollmentListRequest(BaseModel):
    user_id: Optional[str] = None         # "me" -> self
    course_id: Optional[str] = None
    status: Optional[List[EnrollmentStatus]] = None
    team: bool = False
    only_overdue: bool = False
    limit: int = 100
    offset: int = 0


# ─── Lesson progress ─────────────────────────────────────────────────────
class LessonProgressUpdate(BaseModel):
    time_spent_seconds: Optional[int] = None
    video_position_seconds: Optional[int] = None
    mark_complete: bool = False


class LessonProgressOut(BaseModel):
    id: str
    enrollment_id: str
    lesson_id: str
    completed_at: Optional[datetime] = None
    time_spent_seconds: int
    video_position_seconds: int
    last_accessed_at: datetime
    # Quiz lessons only: this quiz's own attempts (limits apply per quiz).
    quiz_attempts_used: Optional[int] = None
    quiz_next_attempt_at: Optional[datetime] = None
    quiz_available: Optional[bool] = None   # False: quiz deleted/empty → completes like a normal lesson


# ─── Quiz attempt ────────────────────────────────────────────────────────
class QuizAttemptStart(BaseModel):
    enrollment_id: str
    quiz_id: str
    lesson_id: Optional[str] = None


class QuizAttemptStartOut(BaseModel):
    attempt_id: str
    questions: List["QuizQuestionLearnerView"]


class QuizAttemptSubmit(BaseModel):
    answers: Dict[str, Any]  # {question_id: answer (str | list[str])}


class QuizAttemptOut(BaseModel):
    id: str
    enrollment_id: str
    quiz_id: str
    lesson_id: Optional[str] = None
    attempt_number: int
    started_at: datetime
    submitted_at: Optional[datetime] = None
    score_points: Optional[int] = None
    score_max_points: Optional[int] = None
    score_pct: Optional[int] = None
    passed: Optional[bool] = None


class QuizAttemptResultOut(QuizAttemptOut):
    """Full attempt + per-question feedback (only after submission)."""
    answers: Dict[str, Any] = {}
    per_question: List[Dict[str, Any]] = []  # [{question_id, correct: bool, your_answer, correct_answer, explanation}]


# ─── Certificate ─────────────────────────────────────────────────────────
class CertificateOut(BaseModel):
    id: str
    enrollment_id: str
    user_id: str
    user_name: Optional[str] = None
    course_id: str
    course_title: Optional[str] = None
    verification_code: str
    issued_at: datetime
    s3_key: Optional[str] = None


class CertVerifyOut(BaseModel):
    valid: bool
    user_name: Optional[str] = None
    course_title: Optional[str] = None
    issued_at: Optional[datetime] = None


# ─── Audit ───────────────────────────────────────────────────────────────
class CourseAuditOut(BaseModel):
    id: str
    course_id: Optional[str] = None
    enrollment_id: Optional[str] = None
    actor_id: Optional[str] = None
    action: str
    note: Optional[str] = None
    diff: Dict[str, Any] = {}
    created_at: datetime
