"""LMS business logic: linear lesson advancement, quiz grading, completion, certificates.

Linear = a learner's "current lesson" advances only if they've completed every prior
lesson in the course's flat ordered sequence. Quiz lessons are completed when an
attempt passes. Course completion = every lesson completed.
"""
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional, List, Dict, Any, Tuple
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.models.user import User
from app.models.lms import (
    LmsCourse, LmsModule, LmsLesson, LmsQuiz, LmsQuizQuestion,
    LmsEnrollment, LmsLessonProgress, LmsQuizAttempt, LmsCertificate, LmsCourseAudit,
)


def log_audit(
    db: Session, *, course_id: Optional[str] = None, enrollment_id: Optional[str] = None,
    actor_id: Optional[str], action: str, note: Optional[str] = None,
    diff: Optional[Dict[str, Any]] = None,
) -> None:
    db.add(LmsCourseAudit(
        course_id=course_id, enrollment_id=enrollment_id,
        actor_id=actor_id, action=action, note=note, diff=diff or {},
    ))


# One ordering for modules and lessons, used by the course outline, the
# learner's linear gating and the reports. `order` alone isn't unique — a module
# deleted and another added share an index, and lessons created before
# positions were assigned all sit at 0 — and ties came back in whatever order
# Postgres chose, so the gate could demand a lesson the outline shows later
# (or one from the next module). Ties fall back to creation time, then id.
MODULE_ORDER = (LmsModule.order, LmsModule.created_at, LmsModule.id)
LESSON_ORDER = (LmsLesson.order, LmsLesson.created_at, LmsLesson.id)


def module_sort_key(m) -> tuple:
    return (m.order, m.created_at, m.id)


def lesson_sort_key(l) -> tuple:
    return (l.order, l.created_at, l.id)


def lesson_sequence(db: Session, course_id: str) -> List[LmsLesson]:
    """All lessons of a course in the order the learner sees them: modules in
    order, each module's lessons in order (MODULE_ORDER / LESSON_ORDER)."""
    return (
        db.query(LmsLesson)
        .join(LmsModule, LmsLesson.module_id == LmsModule.id)
        .filter(LmsModule.course_id == course_id)
        .order_by(*MODULE_ORDER, *LESSON_ORDER)
        .all()
    )


def first_uncompleted_lesson(db: Session, enrollment: LmsEnrollment) -> Optional[LmsLesson]:
    seq = lesson_sequence(db, enrollment.course_id)
    completed_ids = {
        p.lesson_id for p in db.query(LmsLessonProgress).filter(
            LmsLessonProgress.enrollment_id == enrollment.id,
            LmsLessonProgress.completed_at.isnot(None),
        ).all()
    }
    for l in seq:
        if l.id not in completed_ids:
            return l
    return None


def can_open_lesson(db: Session, enrollment: LmsEnrollment, lesson: LmsLesson) -> bool:
    """Linear gating: a lesson is reachable iff every earlier lesson is complete.
    A lesson the learner already completed always reopens — a lesson added
    earlier in the course later must not lock away finished work."""
    seq = lesson_sequence(db, enrollment.course_id)
    completed_ids = {
        p.lesson_id for p in db.query(LmsLessonProgress).filter(
            LmsLessonProgress.enrollment_id == enrollment.id,
            LmsLessonProgress.completed_at.isnot(None),
        ).all()
    }
    if lesson.id in completed_ids and any(l.id == lesson.id for l in seq):
        return True
    for l in seq:
        if l.id == lesson.id:
            return True
        if l.id not in completed_ids:
            return False
    return False  # lesson not in this course


def get_or_create_progress(db: Session, enrollment: LmsEnrollment, lesson: LmsLesson) -> LmsLessonProgress:
    p = (
        db.query(LmsLessonProgress)
        .filter(
            LmsLessonProgress.enrollment_id == enrollment.id,
            LmsLessonProgress.lesson_id == lesson.id,
        )
        .first()
    )
    if p:
        p.last_accessed_at = datetime.now(timezone.utc)
        return p
    p = LmsLessonProgress(enrollment_id=enrollment.id, lesson_id=lesson.id)
    db.add(p)
    db.flush()
    if enrollment.status == "not_started":
        enrollment.status = "in_progress"
        enrollment.started_at = datetime.now(timezone.utc)
        log_audit(db, course_id=enrollment.course_id, enrollment_id=enrollment.id,
                  actor_id=enrollment.user_id, action="enrollment_started")
    enrollment.current_lesson_id = lesson.id
    return p


def mark_lesson_complete(db: Session, enrollment: LmsEnrollment, lesson: LmsLesson, actor_id: str) -> None:
    p = get_or_create_progress(db, enrollment, lesson)
    if p.completed_at:
        return
    p.completed_at = datetime.now(timezone.utc)
    # The session doesn't autoflush: without this the "next lesson" query below
    # still sees this lesson as unfinished — current_lesson stayed on it and the
    # last lesson never completed the course (no certificate).
    db.flush()
    log_audit(db, course_id=enrollment.course_id, enrollment_id=enrollment.id,
              actor_id=actor_id, action="lesson_completed",
              diff={"lesson_id": lesson.id})
    # Advance current_lesson to next uncompleted
    nxt = first_uncompleted_lesson(db, enrollment)
    enrollment.current_lesson_id = nxt.id if nxt else None
    if nxt is None:
        complete_enrollment(db, enrollment, actor_id)


def grade_attempt(
    db: Session, attempt: LmsQuizAttempt, answers: Dict[str, Any],
) -> Tuple[int, int, int, bool, List[Dict[str, Any]]]:
    """Returns (points, max_points, pct, passed, per_question_feedback)."""
    questions = db.query(LmsQuizQuestion).filter(LmsQuizQuestion.quiz_id == attempt.quiz_id).all()
    quiz = db.query(LmsQuiz).filter(LmsQuiz.id == attempt.quiz_id).first()
    enrollment = db.query(LmsEnrollment).filter(LmsEnrollment.id == attempt.enrollment_id).first()
    course = db.query(LmsCourse).filter(LmsCourse.id == enrollment.course_id).first() if enrollment else None

    pass_pct = quiz.pass_threshold_pct if quiz and quiz.pass_threshold_pct is not None else (course.pass_threshold_pct if course else 70)

    points = 0
    max_points = 0
    per_q: List[Dict[str, Any]] = []

    for q in questions:
        max_points += q.points
        ans = answers.get(q.id)
        correct = False
        correct_repr: Any = None

        if q.type == "single_choice":
            correct_id = next((c["id"] for c in (q.choices or []) if c.get("correct")), None)
            correct_repr = correct_id
            correct = ans == correct_id
        elif q.type == "true_false":
            correct_id = next((c["id"] for c in (q.choices or []) if c.get("correct")), None)
            correct_repr = correct_id
            correct = ans == correct_id
        elif q.type == "multi_choice":
            correct_ids = sorted([c["id"] for c in (q.choices or []) if c.get("correct")])
            correct_repr = correct_ids
            given = sorted(ans) if isinstance(ans, list) else []
            correct = given == correct_ids
        elif q.type == "short_answer":
            valid = [a.strip().lower() for a in (q.correct_answers or []) if a]
            correct_repr = q.correct_answers
            correct = isinstance(ans, str) and ans.strip().lower() in valid

        if correct:
            points += q.points
        per_q.append({
            "question_id": q.id,
            "correct": correct,
            "your_answer": ans,
            "correct_answer": correct_repr,
            "explanation": q.explanation,
            "points": q.points,
        })

    pct = int(round((points / max_points) * 100)) if max_points > 0 else 0
    passed = pct >= pass_pct
    return points, max_points, pct, passed, per_q


def complete_enrollment(db: Session, enrollment: LmsEnrollment, actor_id: str) -> None:
    enrollment.status = "completed"
    enrollment.completed_at = datetime.now(timezone.utc)
    log_audit(db, course_id=enrollment.course_id, enrollment_id=enrollment.id,
              actor_id=actor_id, action="enrollment_completed")

    course = db.query(LmsCourse).filter(LmsCourse.id == enrollment.course_id).first()
    if course and course.issues_certificate:
        existing = db.query(LmsCertificate).filter(LmsCertificate.enrollment_id == enrollment.id).first()
        if not existing:
            cert = LmsCertificate(
                enrollment_id=enrollment.id,
                user_id=enrollment.user_id,
                course_id=enrollment.course_id,
                verification_code=_make_verification_code(),
            )
            db.add(cert)
            db.flush()  # need cert.id for S3 key
            # Best-effort PDF render. If it fails (e.g. ReportLab not installed in dev),
            # the cert row still exists and verification still works — PDF can be regenerated.
            try:
                from app.services.lms_cert import render_certificate_pdf, upload_certificate_pdf
                from app.models.user import User
                u = db.query(User).filter(User.id == enrollment.user_id).first()
                pdf_bytes = render_certificate_pdf(
                    learner_name=u.name if u else "",
                    course_title=course.title,
                    issued_at=cert.issued_at or datetime.now(timezone.utc),
                    verification_code=cert.verification_code,
                )
                cert.s3_key = upload_certificate_pdf(cert_id=cert.id, pdf_bytes=pdf_bytes)
            except Exception as e:
                # Don't break the user flow if PDF gen fails. Audit it.
                log_audit(db, course_id=course.id, enrollment_id=enrollment.id,
                          actor_id=actor_id, action="certificate_pdf_failed",
                          note=str(e)[:500])
            log_audit(db, course_id=course.id, enrollment_id=enrollment.id,
                      actor_id=actor_id, action="certificate_issued",
                      diff={"verification_code": cert.verification_code})


def _make_verification_code() -> str:
    # 12 chars, URL-safe, ~71 bits of entropy. Cheap, prefixed for grep-ability.
    return "BLMS-" + secrets.token_urlsafe(9).upper().replace("_", "").replace("-", "")[:9]


def assign_courses(
    db: Session, *, user_ids: List[str], course_id: str, assigned_by_id: str,
    due_date=None,
) -> Tuple[int, int]:
    """Idempotent: existing enrollments are skipped. Returns (created, skipped)."""
    course = db.query(LmsCourse).filter(LmsCourse.id == course_id, LmsCourse.deleted_at.is_(None)).first()
    if not course:
        raise ValueError("Course not found")
    if course.visibility != "published":
        raise ValueError("Course is not published")

    created = 0
    skipped = 0
    for uid in set(user_ids):
        existing = db.query(LmsEnrollment).filter(
            LmsEnrollment.user_id == uid, LmsEnrollment.course_id == course_id,
            LmsEnrollment.deleted_at.is_(None),
        ).first()
        if existing:
            skipped += 1
            continue
        # Pre-seed current_lesson_id so the learner has a "Start" target immediately.
        seq = lesson_sequence(db, course_id)
        first_lesson_id = seq[0].id if seq else None
        e = LmsEnrollment(
            user_id=uid, course_id=course_id,
            assigned_by_id=assigned_by_id, due_date=due_date,
            current_lesson_id=first_lesson_id,
        )
        db.add(e)
        db.flush()
        log_audit(db, course_id=course_id, enrollment_id=e.id,
                  actor_id=assigned_by_id, action="enrollment_assigned",
                  diff={"user_id": uid, "due_date": due_date.isoformat() if due_date else None})
        created += 1
    return created, skipped


def quiz_is_takeable(db: Session, lesson: LmsLesson) -> bool:
    """A quiz lesson whose quiz was deleted (quiz_id set NULL) or has no
    questions can never be passed — it is completed like any other lesson
    instead of locking everything after it for good."""
    return bool(lesson.quiz_id) and db.query(LmsQuizQuestion.id).filter(
        LmsQuizQuestion.quiz_id == lesson.quiz_id).first() is not None


def quiz_attempt_state(
    db: Session, enrollment: LmsEnrollment, course: LmsCourse,
    quiz_id: Optional[str], lesson_id: Optional[str],
) -> Tuple[int, Optional[datetime]]:
    """(attempts used, next attempt allowed at | None) for ONE quiz of an enrollment.

    The course's max_attempts and cooldown_hours apply to each quiz on its own.
    They used to be counted across the whole course (enrollment.attempts_used /
    last_attempt_at), so passing one assessment started a 24 h wait before the
    next, and a course with more assessments than max_attempts could never be
    finished. The cooldown follows a FAILED attempt only — passing never makes
    anyone wait.
    """
    q = db.query(LmsQuizAttempt).filter(LmsQuizAttempt.enrollment_id == enrollment.id)
    if lesson_id:
        q = q.filter(LmsQuizAttempt.lesson_id == lesson_id)
    else:
        q = q.filter(LmsQuizAttempt.quiz_id == quiz_id, LmsQuizAttempt.lesson_id.is_(None))
    attempts = q.all()
    last_failed = max((a.submitted_at for a in attempts if a.submitted_at and a.passed is False), default=None)
    next_at = last_failed + timedelta(hours=course.cooldown_hours) if last_failed and course.cooldown_hours else None
    return len(attempts), next_at


def can_start_attempt(
    db: Session, enrollment: LmsEnrollment, course: LmsCourse,
    quiz_id: Optional[str], lesson_id: Optional[str],
) -> Tuple[bool, Optional[str]]:
    """Returns (allowed, reason_if_blocked) for one quiz (see quiz_attempt_state)."""
    if enrollment.status == "completed":
        return True, None  # allow re-take after completion if course allows
    if lesson_id and db.query(LmsLessonProgress.id).filter(
        LmsLessonProgress.enrollment_id == enrollment.id,
        LmsLessonProgress.lesson_id == lesson_id,
        LmsLessonProgress.completed_at.isnot(None),
    ).first():
        return True, None  # already passed — a practice re-take never locks anything
    used, next_at = quiz_attempt_state(db, enrollment, course, quiz_id, lesson_id)
    if used >= course.max_attempts:
        return False, f"Maximum {course.max_attempts} attempts reached for this assessment"
    if next_at and next_at > datetime.now(timezone.utc):
        return False, f"Try again after {next_at.isoformat()}"
    return True, None
