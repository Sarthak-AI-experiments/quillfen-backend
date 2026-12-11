"""Authoring: courses, modules, lessons, quizzes."""
from datetime import datetime, timezone
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.database import get_db
from app.auth.jwt import get_current_user
from app.auth.permissions import require, has_permission
from app.models.lms import (
    LmsCourse, LmsModule, LmsLesson, LmsQuiz, LmsQuizQuestion, LmsEnrollment,
)
from app.schemas.lms import (
    CourseCreate, CourseUpdate, CourseOut, CourseDetailOut,
    ModuleCreate, ModuleUpdate, ModuleOut,
    LessonCreate, LessonUpdate, LessonOut,
    QuizCreate, QuizUpdate, QuizOut, QuizListItem, QuizQuestionCreate, QuizQuestionOut,
)
from app.services.entity_settings import load_definitions
from app.schemas.custom_fields import (
    validate_custom_fields_payload, validate_partial_custom_fields,
)
from app.services.lms import MODULE_ORDER, lesson_sort_key, log_audit


router = APIRouter(prefix="/lms/courses", tags=["LMS Courses"])


# ─── Helpers ─────────────────────────────────────────────────────────
def _course_out(c: LmsCourse) -> CourseOut:
    return CourseOut(
        id=c.id, code=c.code, title=c.title, description=c.description,
        cover_image_s3_key=c.cover_image_s3_key, category_id=c.category_id,
        tags=c.tags or [], visibility=c.visibility, difficulty=c.difficulty,
        estimated_minutes=c.estimated_minutes,
        pass_threshold_pct=c.pass_threshold_pct, max_attempts=c.max_attempts,
        cooldown_hours=c.cooldown_hours, issues_certificate=c.issues_certificate,
        prerequisite_course_ids=c.prerequisite_course_ids or [],
        author_id=c.author_id, custom_fields=c.custom_fields or {},
        published_at=c.published_at, created_at=c.created_at, updated_at=c.updated_at,
    )


def _lesson_out(l: LmsLesson) -> LessonOut:
    return LessonOut(
        id=l.id, module_id=l.module_id, title=l.title, type=l.type, order=l.order,
        body=l.body, video_s3_key=l.video_s3_key, document_s3_key=l.document_s3_key,
        external_url=l.external_url, duration_seconds=l.duration_seconds, quiz_id=l.quiz_id,
        custom_fields=l.custom_fields or {},
    )


def _module_out(m: LmsModule, lessons: List[LmsLesson]) -> ModuleOut:
    return ModuleOut(
        id=m.id, course_id=m.course_id, title=m.title, description=m.description, order=m.order,
        lessons=[_lesson_out(l) for l in sorted(lessons, key=lesson_sort_key)],
    )


# ─── Course CRUD ─────────────────────────────────────────────────────
@router.get("", response_model=List[CourseOut])
def list_courses(
    visibility: Optional[str] = None,
    category_id: Optional[str] = None,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    q = db.query(LmsCourse).filter(LmsCourse.deleted_at.is_(None))
    if visibility:
        q = q.filter(LmsCourse.visibility == visibility)
    if category_id:
        q = q.filter(LmsCourse.category_id == category_id)
    # Learners see only published courses. Scope-driven rather than matching on
    # profile name, which fails open for any custom or renamed profile.
    if not has_permission(db, current["id"], "lms", "edit", "team"):
        q = q.filter(LmsCourse.visibility == "published")
    return [_course_out(c) for c in q.order_by(LmsCourse.title).all()]


@router.post("", response_model=CourseOut)
def create_course(
    data: CourseCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("lms", "create", "team")),
):
    if db.query(LmsCourse).filter(LmsCourse.code == data.code, LmsCourse.deleted_at.is_(None)).first():
        raise HTTPException(status_code=400, detail=f"Course code '{data.code}' already exists")
    defs = load_definitions(db, "lms_course")
    try:
        cf = validate_custom_fields_payload(defs, data.custom_fields or {}, enforce_required=True)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    payload = data.model_dump(exclude={"custom_fields"})
    c = LmsCourse(**payload, custom_fields=cf, author_id=current["id"])
    db.add(c)
    db.commit()
    db.refresh(c)
    log_audit(db, course_id=c.id, actor_id=current["id"], action="course_created")
    db.commit()
    return _course_out(c)


@router.get("/{course_id}", response_model=CourseDetailOut)
def get_course(course_id: str, db: Session = Depends(get_db), _: dict = Depends(get_current_user)):
    c = db.query(LmsCourse).filter(LmsCourse.id == course_id, LmsCourse.deleted_at.is_(None)).first()
    if not c:
        raise HTTPException(status_code=404, detail="Course not found")
    modules = db.query(LmsModule).filter(LmsModule.course_id == c.id).order_by(*MODULE_ORDER).all()
    lessons_by_module = {m.id: [] for m in modules}
    for l in db.query(LmsLesson).filter(LmsLesson.module_id.in_([m.id for m in modules])).all():
        lessons_by_module[l.module_id].append(l)
    enrolled_count = (
        db.query(func.count(LmsEnrollment.id))
        .filter(LmsEnrollment.course_id == c.id)
        .scalar() or 0
    )
    return CourseDetailOut(
        **_course_out(c).model_dump(),
        modules=[_module_out(m, lessons_by_module.get(m.id, [])) for m in modules],
        enrolled_count=enrolled_count,
    )


@router.patch("/{course_id}", response_model=CourseOut)
def update_course(
    course_id: str, data: CourseUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("lms", "edit", "team")),
):
    c = db.query(LmsCourse).filter(LmsCourse.id == course_id, LmsCourse.deleted_at.is_(None)).first()
    if not c:
        raise HTTPException(status_code=404, detail="Course not found")
    fields = data.model_dump(exclude_unset=True)
    cf_patch = fields.pop("custom_fields", None)
    diff = {}
    for k, v in fields.items():
        before = getattr(c, k)
        if before != v:
            diff[k] = {"before": before, "after": v}
        setattr(c, k, v)
    if "visibility" in diff and diff["visibility"]["after"] == "published" and not c.published_at:
        c.published_at = datetime.now(timezone.utc)
    if cf_patch is not None:
        defs = load_definitions(db, "lms_course")
        try:
            normalized = validate_partial_custom_fields(defs, cf_patch)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        existing = dict(c.custom_fields or {})
        for did, val in normalized.items():
            if val is None:
                existing.pop(did, None)
            else:
                existing[did] = val
        c.custom_fields = existing
        flag_modified(c, "custom_fields")
    if diff:
        log_audit(db, course_id=c.id, actor_id=current["id"], action="course_updated", diff=diff)
    db.commit()
    db.refresh(c)
    return _course_out(c)


@router.delete("/{course_id}")
def delete_course(course_id: str, db: Session = Depends(get_db), current: dict = Depends(require("lms", "delete", "team"))):
    c = db.query(LmsCourse).filter(LmsCourse.id == course_id, LmsCourse.deleted_at.is_(None)).first()
    if not c:
        raise HTTPException(status_code=404, detail="Course not found")
    c.deleted_at = datetime.now(timezone.utc)
    c.visibility = "archived"
    log_audit(db, course_id=c.id, actor_id=current["id"], action="course_archived")
    db.commit()
    return {"ok": True}


# ─── Modules ─────────────────────────────────────────────────────────
@router.post("/{course_id}/modules", response_model=ModuleOut)
def add_module(
    course_id: str, data: ModuleCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("lms", "edit", "team")),
):
    c = db.query(LmsCourse).filter(LmsCourse.id == course_id, LmsCourse.deleted_at.is_(None)).first()
    if not c:
        raise HTTPException(status_code=404, detail="Course not found")
    # Always appended after the last module: the client's index (its module
    # count) collides with an existing order after a delete.
    last = db.query(func.max(LmsModule.order)).filter(LmsModule.course_id == course_id).scalar()
    m = LmsModule(course_id=course_id, **{**data.model_dump(), "order": 0 if last is None else last + 1})
    db.add(m)
    db.commit()
    db.refresh(m)
    log_audit(db, course_id=course_id, actor_id=current["id"], action="module_added",
              diff={"module_id": m.id, "title": m.title})
    db.commit()
    return _module_out(m, [])


@router.patch("/modules/{module_id}", response_model=ModuleOut)
def update_module(
    module_id: str, data: ModuleUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("lms", "edit", "team")),
):
    m = db.query(LmsModule).filter(LmsModule.id == module_id).first()
    if not m:
        raise HTTPException(status_code=404, detail="Module not found")
    for k, v in data.model_dump(exclude_unset=True).items():
        setattr(m, k, v)
    db.commit()
    db.refresh(m)
    lessons = db.query(LmsLesson).filter(LmsLesson.module_id == m.id).all()
    return _module_out(m, lessons)


@router.post("/{course_id}/modules/reorder")
def reorder_modules(
    course_id: str,
    body: dict,
    db: Session = Depends(get_db),
    current: dict = Depends(require("lms", "edit", "team")),
):
    """Body: {ids: [module_id, ...]}. Sets `order` from index in the given list.
    Skips ids that don't belong to this course (defence in depth)."""
    ids = body.get("ids") or []
    rows = db.query(LmsModule).filter(LmsModule.id.in_(ids), LmsModule.course_id == course_id).all()
    by_id = {m.id: m for m in rows}
    for i, mid in enumerate(ids):
        m = by_id.get(mid)
        if m:
            m.order = i
    log_audit(db, course_id=course_id, actor_id=current["id"], action="modules_reordered",
              diff={"order": ids})
    db.commit()
    return {"ok": True, "updated": len(by_id)}


@router.post("/modules/{module_id}/lessons/reorder")
def reorder_lessons(
    module_id: str,
    body: dict,
    db: Session = Depends(get_db),
    current: dict = Depends(require("lms", "edit", "team")),
):
    """Body: {ids: [lesson_id, ...]}."""
    m = db.query(LmsModule).filter(LmsModule.id == module_id).first()
    if not m:
        raise HTTPException(status_code=404, detail="Module not found")
    ids = body.get("ids") or []
    rows = db.query(LmsLesson).filter(LmsLesson.id.in_(ids), LmsLesson.module_id == module_id).all()
    by_id = {l.id: l for l in rows}
    for i, lid in enumerate(ids):
        l = by_id.get(lid)
        if l:
            l.order = i
    log_audit(db, course_id=m.course_id, actor_id=current["id"], action="lessons_reordered",
              diff={"module_id": module_id, "order": ids})
    db.commit()
    return {"ok": True, "updated": len(by_id)}


@router.delete("/modules/{module_id}")
def delete_module(module_id: str, db: Session = Depends(get_db), current: dict = Depends(require("lms", "delete", "team"))):
    m = db.query(LmsModule).filter(LmsModule.id == module_id).first()
    if not m:
        raise HTTPException(status_code=404, detail="Module not found")
    course_id = m.course_id
    db.delete(m)
    log_audit(db, course_id=course_id, actor_id=current["id"], action="module_deleted",
              diff={"module_id": module_id})
    db.commit()
    return {"ok": True}


# ─── Lessons ─────────────────────────────────────────────────────────
@router.post("/modules/{module_id}/lessons", response_model=LessonOut)
def add_lesson(
    module_id: str, data: LessonCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("lms", "edit", "team")),
):
    m = db.query(LmsModule).filter(LmsModule.id == module_id).first()
    if not m:
        raise HTTPException(status_code=404, detail="Module not found")
    if data.type == "quiz" and not data.quiz_id:
        raise HTTPException(status_code=400, detail="quiz lesson requires quiz_id")
    # Always appended after the module's last lesson (see add_module).
    last = db.query(func.max(LmsLesson.order)).filter(LmsLesson.module_id == module_id).scalar()
    l = LmsLesson(module_id=module_id, **{**data.model_dump(exclude={"custom_fields"}),
                                          "order": 0 if last is None else last + 1},
                  custom_fields=data.custom_fields or {})
    db.add(l)
    db.commit()
    db.refresh(l)
    log_audit(db, course_id=m.course_id, actor_id=current["id"], action="lesson_added",
              diff={"module_id": module_id, "lesson_id": l.id, "type": l.type})
    db.commit()
    return _lesson_out(l)


@router.patch("/lessons/{lesson_id}", response_model=LessonOut)
def update_lesson(
    lesson_id: str, data: LessonUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("lms", "edit", "team")),
):
    l = db.query(LmsLesson).filter(LmsLesson.id == lesson_id).first()
    if not l:
        raise HTTPException(status_code=404, detail="Lesson not found")
    fields = data.model_dump(exclude_unset=True)
    cf_patch = fields.pop("custom_fields", None)
    for k, v in fields.items():
        setattr(l, k, v)
    if cf_patch is not None:
        l.custom_fields = cf_patch
        flag_modified(l, "custom_fields")
    db.commit()
    db.refresh(l)
    return _lesson_out(l)


@router.delete("/lessons/{lesson_id}")
def delete_lesson(lesson_id: str, db: Session = Depends(get_db), current: dict = Depends(require("lms", "delete", "team"))):
    l = db.query(LmsLesson).filter(LmsLesson.id == lesson_id).first()
    if not l:
        raise HTTPException(status_code=404, detail="Lesson not found")
    m = db.query(LmsModule).filter(LmsModule.id == l.module_id).first()
    db.delete(l)
    if m:
        log_audit(db, course_id=m.course_id, actor_id=current["id"], action="lesson_deleted",
                  diff={"lesson_id": lesson_id})
    db.commit()
    return {"ok": True}


# ─── Quizzes ─────────────────────────────────────────────────────────
def _q_out(q: LmsQuizQuestion) -> QuizQuestionOut:
    return QuizQuestionOut(
        id=q.id, quiz_id=q.quiz_id, type=q.type, prompt=q.prompt,
        explanation=q.explanation, points=q.points, order=q.order,
        choices=q.choices, correct_answers=q.correct_answers,
    )


def _quiz_out(quiz: LmsQuiz, questions: List[LmsQuizQuestion]) -> QuizOut:
    return QuizOut(
        id=quiz.id, title=quiz.title, description=quiz.description,
        pass_threshold_pct=quiz.pass_threshold_pct, time_limit_minutes=quiz.time_limit_minutes,
        randomize_questions=quiz.randomize_questions, randomize_answers=quiz.randomize_answers,
        show_feedback=quiz.show_feedback,
        questions=[_q_out(q) for q in sorted(questions, key=lambda x: x.order)],
    )


@router.get("/quizzes", response_model=List[QuizListItem])
def list_quizzes(db: Session = Depends(get_db), _: dict = Depends(require("lms", "view", "team"))):
    counts = dict(
        db.query(LmsQuizQuestion.quiz_id, func.count(LmsQuizQuestion.id))
        .group_by(LmsQuizQuestion.quiz_id).all()
    )
    quizzes = db.query(LmsQuiz).order_by(LmsQuiz.updated_at.desc()).all()
    return [
        QuizListItem(
            id=q.id, title=q.title, description=q.description,
            pass_threshold_pct=q.pass_threshold_pct, time_limit_minutes=q.time_limit_minutes,
            question_count=counts.get(q.id, 0), updated_at=q.updated_at,
        )
        for q in quizzes
    ]


@router.post("/quizzes", response_model=QuizOut)
def create_quiz(data: QuizCreate, db: Session = Depends(get_db), _: dict = Depends(require("lms", "create", "team"))):
    quiz = LmsQuiz(**data.model_dump())
    db.add(quiz)
    db.commit()
    db.refresh(quiz)
    return _quiz_out(quiz, [])


@router.get("/quizzes/{quiz_id}", response_model=QuizOut)
def get_quiz(quiz_id: str, db: Session = Depends(get_db), _: dict = Depends(require("lms", "view", "team"))):
    quiz = db.query(LmsQuiz).filter(LmsQuiz.id == quiz_id).first()
    if not quiz:
        raise HTTPException(status_code=404, detail="Quiz not found")
    questions = db.query(LmsQuizQuestion).filter(LmsQuizQuestion.quiz_id == quiz.id).all()
    return _quiz_out(quiz, questions)


@router.patch("/quizzes/{quiz_id}", response_model=QuizOut)
def update_quiz(quiz_id: str, data: QuizUpdate, db: Session = Depends(get_db), _: dict = Depends(require("lms", "edit", "team"))):
    quiz = db.query(LmsQuiz).filter(LmsQuiz.id == quiz_id).first()
    if not quiz:
        raise HTTPException(status_code=404, detail="Quiz not found")
    for k, v in data.model_dump(exclude_unset=True).items():
        setattr(quiz, k, v)
    db.commit()
    db.refresh(quiz)
    questions = db.query(LmsQuizQuestion).filter(LmsQuizQuestion.quiz_id == quiz.id).all()
    return _quiz_out(quiz, questions)


@router.delete("/quizzes/{quiz_id}")
def delete_quiz(quiz_id: str, db: Session = Depends(get_db), _: dict = Depends(require("lms", "delete", "team"))):
    quiz = db.query(LmsQuiz).filter(LmsQuiz.id == quiz_id).first()
    if not quiz:
        raise HTTPException(status_code=404, detail="Quiz not found")
    db.delete(quiz)
    db.commit()
    return {"ok": True}


@router.post("/quizzes/{quiz_id}/questions", response_model=QuizQuestionOut)
def add_question(quiz_id: str, data: QuizQuestionCreate, db: Session = Depends(get_db), current: dict = Depends(require("lms", "edit", "team"))):
    quiz = db.query(LmsQuiz).filter(LmsQuiz.id == quiz_id).first()
    if not quiz:
        raise HTTPException(status_code=404, detail="Quiz not found")
    q = LmsQuizQuestion(quiz_id=quiz_id, **data.model_dump())
    db.add(q)
    db.commit()
    db.refresh(q)
    return _q_out(q)


@router.patch("/quizzes/questions/{question_id}", response_model=QuizQuestionOut)
def update_question(
    question_id: str, data: QuizQuestionCreate,
    db: Session = Depends(get_db), _: dict = Depends(require("lms", "edit", "team")),
):
    q = db.query(LmsQuizQuestion).filter(LmsQuizQuestion.id == question_id).first()
    if not q:
        raise HTTPException(status_code=404, detail="Question not found")
    for k, v in data.model_dump().items():
        setattr(q, k, v)
    db.commit()
    db.refresh(q)
    return _q_out(q)


@router.delete("/quizzes/questions/{question_id}")
def delete_question(question_id: str, db: Session = Depends(get_db), _: dict = Depends(require("lms", "delete", "team"))):
    q = db.query(LmsQuizQuestion).filter(LmsQuizQuestion.id == question_id).first()
    if not q:
        raise HTTPException(status_code=404, detail="Question not found")
    db.delete(q)
    db.commit()
    return {"ok": True}
