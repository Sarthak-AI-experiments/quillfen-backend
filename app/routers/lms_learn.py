"""Learner-facing + assignment + reports + cert verification."""
from datetime import datetime, timezone
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import or_
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.database import get_db
from app.services.notification_text import status_label, fmt_date, fmt_date_range, fmt_time_range, days_label, person, excerpt
from app.auth.jwt import (
    get_current_user, require_admin,
)
from app.auth.permissions import require
from app.models.user import User
from app.models.lms import (
    LmsCourse, LmsModule, LmsLesson, LmsQuiz, LmsQuizQuestion,
    LmsEnrollment, LmsLessonProgress, LmsQuizAttempt, LmsCertificate,
)
from app.schemas.lms import (
    EnrollmentAssign, EnrollmentSelfEnroll, EnrollmentOut, EnrollmentListRequest,
    LessonProgressUpdate, LessonProgressOut,
    QuizAttemptStart, QuizAttemptStartOut, QuizAttemptSubmit, QuizAttemptOut, QuizAttemptResultOut,
    QuizQuestionLearnerView, CertificateOut, CertVerifyOut,
)
from app.services.lms import (
    assign_courses, get_or_create_progress, mark_lesson_complete,
    can_open_lesson, can_start_attempt, grade_attempt, log_audit, complete_enrollment,
    MODULE_ORDER, LESSON_ORDER, quiz_attempt_state, quiz_is_takeable,
)
from app.services.notifications import notify
from app.services import s3 as s3svc


router = APIRouter(prefix="/lms", tags=["LMS Learner"])


# ─── Helpers ─────────────────────────────────────────────────────────
def _enroll_out(db: Session, e: LmsEnrollment) -> EnrollmentOut:
    u = db.query(User).filter(User.id == e.user_id).first()
    c = db.query(LmsCourse).filter(LmsCourse.id == e.course_id).first()
    return EnrollmentOut(
        id=e.id, user_id=e.user_id, user_name=u.name if u else None,
        course_id=e.course_id, course_title=c.title if c else None, course_code=c.code if c else None,
        status=e.status, assigned_by_id=e.assigned_by_id, self_enrolled=e.self_enrolled,
        assigned_at=e.assigned_at, due_date=e.due_date,
        started_at=e.started_at, completed_at=e.completed_at,
        score_pct=e.score_pct, attempts_used=e.attempts_used, last_attempt_at=e.last_attempt_at,
        current_lesson_id=e.current_lesson_id, custom_fields=e.custom_fields or {},
    )


def _can_view_enrollment(current: dict, e: LmsEnrollment, db: Session) -> bool:
    if current["is_admin"]:
        return True
    if current["id"] == e.user_id:
        return True
    if current["profile_name"] == "Manager":
        u = db.query(User).filter(User.id == e.user_id).first()
        if u and current["id"] in (u.manager_id, u.secondary_manager_id):
            return True
    return False


# ─── Assign / self-enroll ────────────────────────────────────────────
@router.post("/enrollments/assign")
def assign(
    data: EnrollmentAssign,
    db: Session = Depends(get_db),
    current: dict = Depends(require("lms", "edit", min_scope="team")),
):
    try:
        created, skipped = assign_courses(
            db, user_ids=data.user_ids, course_id=data.course_id,
            assigned_by_id=current["id"], due_date=data.due_date,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    db.commit()
    course = db.query(LmsCourse).filter(LmsCourse.id == data.course_id).first()
    for uid in data.user_ids:
        notify(
            db, user_ids=[uid], actor_id=current["id"],
            kind="lms_assigned",
            title=f"Course assigned: {course.title if course else 'a course'}",
            body=f"Due {fmt_date(data.due_date)}" if data.due_date else f"Assigned by {person(current.get('name'))}",
            email_context={"course_title": course.title if course else "a course", "actor_name": person(current.get("name")),
                           "due": fmt_date(data.due_date) if data.due_date else ""},
            entity_type="lms_course", entity_id=data.course_id,
            also_email=True, email_link_path=f"/admin/learn/courses?id={data.course_id}",
        )
    return {"created": created, "skipped": skipped}


@router.post("/enrollments/self-enroll", response_model=EnrollmentOut)
def self_enroll(
    data: EnrollmentSelfEnroll,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    course = db.query(LmsCourse).filter(LmsCourse.id == data.course_id, LmsCourse.deleted_at.is_(None)).first()
    if not course or course.visibility != "published":
        raise HTTPException(status_code=400, detail="Course is not available")
    existing = db.query(LmsEnrollment).filter(
        LmsEnrollment.user_id == current["id"], LmsEnrollment.course_id == course.id,
        LmsEnrollment.deleted_at.is_(None),
    ).first()
    if existing:
        return _enroll_out(db, existing)
    from app.services.lms import lesson_sequence
    seq = lesson_sequence(db, course.id)
    e = LmsEnrollment(
        user_id=current["id"], course_id=course.id,
        self_enrolled=True, assigned_by_id=current["id"],
        current_lesson_id=seq[0].id if seq else None,
    )
    db.add(e)
    db.flush()
    log_audit(db, course_id=course.id, enrollment_id=e.id, actor_id=current["id"],
              action="enrollment_assigned", note="self-enrolled")
    db.commit()
    db.refresh(e)
    return _enroll_out(db, e)


@router.post("/enrollments/list", response_model=List[EnrollmentOut])
def list_enrollments(
    body: EnrollmentListRequest,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    q = db.query(LmsEnrollment).filter(LmsEnrollment.deleted_at.is_(None))
    user_id = current["id"] if body.user_id == "me" else body.user_id
    if body.team and current["profile_name"] == "Manager":
        report_ids = [
            u.id for u in db.query(User).filter(
                or_(User.manager_id == current["id"], User.secondary_manager_id == current["id"])
            ).all()
        ]
        if not report_ids:
            return []
        q = q.filter(LmsEnrollment.user_id.in_(report_ids))
    elif user_id:
        q = q.filter(LmsEnrollment.user_id == user_id)
    elif current["profile_name"] not in ("Administrator", "Manager"):
        # Members default to their own list.
        q = q.filter(LmsEnrollment.user_id == current["id"])

    if body.course_id:
        q = q.filter(LmsEnrollment.course_id == body.course_id)
    if body.status:
        q = q.filter(LmsEnrollment.status.in_(body.status))
    if body.only_overdue:
        from datetime import date as date_cls
        q = q.filter(
            LmsEnrollment.due_date.isnot(None),
            LmsEnrollment.due_date < date_cls.today(),
            ~LmsEnrollment.status.in_(("completed",)),
        )
    rows = q.order_by(LmsEnrollment.assigned_at.desc()).offset(body.offset).limit(body.limit).all()
    return [_enroll_out(db, e) for e in rows]


@router.delete("/enrollments/{enrollment_id}")
def remove_enrollment(
    enrollment_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("lms", "edit", min_scope="team")),
):
    e = db.query(LmsEnrollment).filter(LmsEnrollment.id == enrollment_id, LmsEnrollment.deleted_at.is_(None)).first()
    if not e:
        raise HTTPException(status_code=404, detail="Enrollment not found")
    e.deleted_at = datetime.now(timezone.utc)
    log_audit(db, course_id=e.course_id, enrollment_id=e.id, actor_id=current["id"],
              action="enrollment_removed")
    db.commit()
    return {"ok": True}


# ─── Lesson progress (bulk read for outline/sidebar) ─────────────────
@router.get("/enrollments/{enrollment_id}/progress", response_model=List[LessonProgressOut])
def list_progress(
    enrollment_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    """All lesson_progress rows for an enrollment. Lets the UI show checkmarks
    on the course outline + player sidebar without N round-trips."""
    e = db.query(LmsEnrollment).filter(LmsEnrollment.id == enrollment_id, LmsEnrollment.deleted_at.is_(None)).first()
    if not e:
        raise HTTPException(status_code=404, detail="Enrollment not found")
    if not _can_view_enrollment(current, e, db):
        raise HTTPException(status_code=403, detail="Forbidden")
    rows = db.query(LmsLessonProgress).filter(LmsLessonProgress.enrollment_id == enrollment_id).all()
    return [
        LessonProgressOut(
            id=p.id, enrollment_id=p.enrollment_id, lesson_id=p.lesson_id,
            completed_at=p.completed_at, time_spent_seconds=p.time_spent_seconds,
            video_position_seconds=p.video_position_seconds, last_accessed_at=p.last_accessed_at,
        )
        for p in rows
    ]


# ─── Lesson player (learner) ─────────────────────────────────────────
@router.get("/enrollments/{enrollment_id}/lessons/{lesson_id}", response_model=LessonProgressOut)
def open_lesson(
    enrollment_id: str, lesson_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    e = db.query(LmsEnrollment).filter(LmsEnrollment.id == enrollment_id, LmsEnrollment.deleted_at.is_(None)).first()
    if not e:
        raise HTTPException(status_code=404, detail="Enrollment not found")
    if not _can_view_enrollment(current, e, db):
        raise HTTPException(status_code=403, detail="Forbidden")
    if e.user_id != current["id"]:
        # Managers/admins can view but not progress through someone else's enrollment
        raise HTTPException(status_code=403, detail="Cannot open another user's lesson on their behalf")
    lesson = db.query(LmsLesson).filter(LmsLesson.id == lesson_id).first()
    if not lesson:
        raise HTTPException(status_code=404, detail="Lesson not found")
    if not can_open_lesson(db, e, lesson):
        raise HTTPException(status_code=400, detail="Complete the previous lesson first")
    p = get_or_create_progress(db, e, lesson)
    db.commit()
    db.refresh(p)
    quiz_state = {}
    if lesson.type == "quiz":
        course = db.query(LmsCourse).filter(LmsCourse.id == e.course_id).first()
        used, next_at = quiz_attempt_state(db, e, course, lesson.quiz_id, lesson.id)
        quiz_state = {"quiz_attempts_used": used, "quiz_next_attempt_at": next_at,
                      "quiz_available": quiz_is_takeable(db, lesson)}
    return LessonProgressOut(
        id=p.id, enrollment_id=p.enrollment_id, lesson_id=p.lesson_id,
        completed_at=p.completed_at, time_spent_seconds=p.time_spent_seconds,
        video_position_seconds=p.video_position_seconds, last_accessed_at=p.last_accessed_at,
        **quiz_state,
    )


@router.patch("/enrollments/{enrollment_id}/lessons/{lesson_id}", response_model=LessonProgressOut)
def update_lesson_progress(
    enrollment_id: str, lesson_id: str, data: LessonProgressUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    e = db.query(LmsEnrollment).filter(LmsEnrollment.id == enrollment_id, LmsEnrollment.deleted_at.is_(None)).first()
    if not e or e.user_id != current["id"]:
        raise HTTPException(status_code=403, detail="Forbidden")
    lesson = db.query(LmsLesson).filter(LmsLesson.id == lesson_id).first()
    if not lesson:
        raise HTTPException(status_code=404, detail="Lesson not found")
    p = get_or_create_progress(db, e, lesson)
    if data.time_spent_seconds is not None:
        p.time_spent_seconds = max(p.time_spent_seconds, data.time_spent_seconds)
    if data.video_position_seconds is not None:
        p.video_position_seconds = max(p.video_position_seconds, data.video_position_seconds)
    if data.mark_complete and (lesson.type != "quiz" or not quiz_is_takeable(db, lesson)):
        # Quiz lessons complete via a passing attempt, not a manual click —
        # unless the quiz is gone or empty and could never be passed.
        mark_lesson_complete(db, e, lesson, current["id"])
    db.commit()
    db.refresh(p)
    return LessonProgressOut(
        id=p.id, enrollment_id=p.enrollment_id, lesson_id=p.lesson_id,
        completed_at=p.completed_at, time_spent_seconds=p.time_spent_seconds,
        video_position_seconds=p.video_position_seconds, last_accessed_at=p.last_accessed_at,
    )


# ─── Quiz attempts ───────────────────────────────────────────────────
@router.post("/quiz-attempts/start", response_model=QuizAttemptStartOut)
def start_attempt(
    data: QuizAttemptStart,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    e = db.query(LmsEnrollment).filter(LmsEnrollment.id == data.enrollment_id, LmsEnrollment.deleted_at.is_(None)).first()
    if not e or e.user_id != current["id"]:
        raise HTTPException(status_code=403, detail="Forbidden")
    course = db.query(LmsCourse).filter(LmsCourse.id == e.course_id).first()
    quiz = db.query(LmsQuiz).filter(LmsQuiz.id == data.quiz_id).first()
    if not (course and quiz):
        raise HTTPException(status_code=404, detail="Quiz or course not found")
    ok, reason = can_start_attempt(db, e, course, quiz.id, data.lesson_id)
    if not ok:
        raise HTTPException(status_code=400, detail=reason)
    used, _ = quiz_attempt_state(db, e, course, quiz.id, data.lesson_id)
    if e.status == "failed":
        e.status = "in_progress"   # a fresh allowance on this quiz — not failed any more

    questions = db.query(LmsQuizQuestion).filter(LmsQuizQuestion.quiz_id == quiz.id).order_by(LmsQuizQuestion.order).all()
    # Strip correctness + answers before sending to learner
    learner_qs = [
        QuizQuestionLearnerView(
            id=q.id, type=q.type, prompt=q.prompt, points=q.points, order=q.order,
            choices=[{"id": c.get("id"), "text": c.get("text")} for c in (q.choices or [])] if q.choices else None,
        )
        for q in questions
    ]
    # Optional shuffle
    if quiz.randomize_questions:
        import random
        random.shuffle(learner_qs)
    if quiz.randomize_answers:
        import random
        for lq in learner_qs:
            if lq.choices:
                random.shuffle(lq.choices)

    # Create attempt now; submit fills in the rest.
    attempt = LmsQuizAttempt(
        enrollment_id=e.id, quiz_id=quiz.id, lesson_id=data.lesson_id,
        attempt_number=used + 1,
    )
    db.add(attempt)
    # Course-wide tallies stay for the reports; gating is per quiz.
    e.attempts_used = (e.attempts_used or 0) + 1
    e.last_attempt_at = datetime.now(timezone.utc)
    log_audit(db, course_id=e.course_id, enrollment_id=e.id, actor_id=current["id"],
              action="attempt_started", diff={"attempt_id": attempt.id, "quiz_id": quiz.id})
    db.commit()
    return QuizAttemptStartOut(attempt_id=attempt.id, questions=learner_qs)


@router.post("/quiz-attempts/{attempt_id}/submit", response_model=QuizAttemptResultOut)
def submit_attempt(
    attempt_id: str, data: QuizAttemptSubmit,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    attempt = db.query(LmsQuizAttempt).filter(LmsQuizAttempt.id == attempt_id).first()
    if not attempt:
        raise HTTPException(status_code=404, detail="Attempt not found")
    e = db.query(LmsEnrollment).filter(LmsEnrollment.id == attempt.enrollment_id).first()
    if not e or e.user_id != current["id"]:
        raise HTTPException(status_code=403, detail="Forbidden")
    if attempt.submitted_at:
        raise HTTPException(status_code=400, detail="Attempt already submitted")

    points, max_points, pct, passed, per_q = grade_attempt(db, attempt, data.answers)
    attempt.answers = data.answers
    flag_modified(attempt, "answers")
    attempt.submitted_at = datetime.now(timezone.utc)
    attempt.score_points = points
    attempt.score_max_points = max_points
    attempt.score_pct = pct
    attempt.passed = passed

    e.score_pct = max(e.score_pct or 0, pct)
    log_audit(db, course_id=e.course_id, enrollment_id=e.id, actor_id=current["id"],
              action="attempt_submitted",
              diff={"attempt_id": attempt.id, "score_pct": pct, "passed": passed})

    # If quiz is bound to a lesson and passed → mark that lesson complete and advance
    if passed and attempt.lesson_id:
        lesson = db.query(LmsLesson).filter(LmsLesson.id == attempt.lesson_id).first()
        if lesson:
            mark_lesson_complete(db, e, lesson, current["id"])
    # If quiz is the final assessment (no lesson_id) and passed → complete enrollment
    elif passed and not attempt.lesson_id:
        complete_enrollment(db, e, current["id"])

    if not passed:
        course = db.query(LmsCourse).filter(LmsCourse.id == e.course_id).first()
        db.flush()
        used, _ = quiz_attempt_state(db, e, course, attempt.quiz_id, attempt.lesson_id) if course else (0, None)
        if course and used >= course.max_attempts:
            e.status = "failed"
            log_audit(db, course_id=e.course_id, enrollment_id=e.id, actor_id=current["id"],
                      action="enrollment_failed")

    db.commit()
    db.refresh(attempt)

    quiz = db.query(LmsQuiz).filter(LmsQuiz.id == attempt.quiz_id).first()
    return QuizAttemptResultOut(
        id=attempt.id, enrollment_id=attempt.enrollment_id, quiz_id=attempt.quiz_id,
        lesson_id=attempt.lesson_id, attempt_number=attempt.attempt_number,
        started_at=attempt.started_at, submitted_at=attempt.submitted_at,
        score_points=points, score_max_points=max_points, score_pct=pct, passed=passed,
        answers=attempt.answers or {},
        per_question=per_q if (quiz and quiz.show_feedback != "never") else [],
    )


# ─── Lesson asset GET (presigned URL) ────────────────────────────────
def _user_has_course_access(db: Session, user_id: str, course_id: str, profile_name: str | None) -> bool:
    if profile_name in ("Administrator", "Manager"):
        return True
    return db.query(LmsEnrollment).filter(
        LmsEnrollment.user_id == user_id, LmsEnrollment.course_id == course_id,
        LmsEnrollment.deleted_at.is_(None),
    ).first() is not None


@router.get("/lessons/{lesson_id}/asset-url")
def lesson_asset_url(
    lesson_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    """Presigned-GET for the video / document file on a lesson.
    Server resolves the S3 key (never trusts the client) and enforces enrollment
    or admin/manager role before returning a short-lived URL."""
    lesson = db.query(LmsLesson).filter(LmsLesson.id == lesson_id).first()
    if not lesson:
        raise HTTPException(status_code=404, detail="Lesson not found")
    module = db.query(LmsModule).filter(LmsModule.id == lesson.module_id).first()
    if not module:
        raise HTTPException(status_code=404, detail="Module not found")
    if not _user_has_course_access(db, current["id"], module.course_id, current["profile_name"]):
        raise HTTPException(status_code=403, detail="Forbidden")
    s3_key = lesson.video_s3_key or lesson.document_s3_key
    if not s3_key:
        raise HTTPException(status_code=404, detail="No file on this lesson")
    filename = (s3_key.split("/")[-1])
    url = s3svc.presign_get(s3_key, filename)
    return {"url": url, "content_type": lesson.type}


# ─── Certificates ────────────────────────────────────────────────────
@router.get("/certificates/me", response_model=List[CertificateOut])
def my_certificates(db: Session = Depends(get_db), current: dict = Depends(get_current_user)):
    rows = db.query(LmsCertificate).filter(LmsCertificate.user_id == current["id"]).order_by(LmsCertificate.issued_at.desc()).all()
    out: List[CertificateOut] = []
    for cert in rows:
        u = db.query(User).filter(User.id == cert.user_id).first()
        c = db.query(LmsCourse).filter(LmsCourse.id == cert.course_id).first()
        out.append(CertificateOut(
            id=cert.id, enrollment_id=cert.enrollment_id, user_id=cert.user_id,
            user_name=u.name if u else None,
            course_id=cert.course_id, course_title=c.title if c else None,
            verification_code=cert.verification_code, issued_at=cert.issued_at,
            s3_key=cert.s3_key,
        ))
    return out


@router.get("/certificates/{cert_id}/download")
def download_certificate(
    cert_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    """Presigned-GET for the cert PDF. Owner or admin/manager only.

    If the PDF wasn't generated yet (e.g. server crashed), we re-render it now
    on the fly and persist the S3 key — no extra round-trip from the client."""
    cert = db.query(LmsCertificate).filter(LmsCertificate.id == cert_id).first()
    if not cert:
        raise HTTPException(status_code=404, detail="Certificate not found")
    if cert.user_id != current["id"] and current["profile_name"] not in ("Administrator", "Manager"):
        raise HTTPException(status_code=403, detail="Forbidden")
    if not cert.s3_key:
        # Lazy regenerate
        try:
            from app.services.lms_cert import render_certificate_pdf, upload_certificate_pdf
            u = db.query(User).filter(User.id == cert.user_id).first()
            c = db.query(LmsCourse).filter(LmsCourse.id == cert.course_id).first()
            pdf_bytes = render_certificate_pdf(
                learner_name=u.name if u else "",
                course_title=c.title if c else "",
                issued_at=cert.issued_at,
                verification_code=cert.verification_code,
            )
            cert.s3_key = upload_certificate_pdf(cert_id=cert.id, pdf_bytes=pdf_bytes)
            db.commit()
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Could not generate certificate: {e}")
    url = s3svc.presign_get(cert.s3_key, f"certificate-{cert.verification_code}.pdf")
    return {"url": url}


@router.get("/certificates/verify/{code}", response_model=CertVerifyOut)
def verify_certificate(code: str, db: Session = Depends(get_db)):
    """PUBLIC endpoint — no auth. Anyone with a verification code can confirm
    a cert is real. Returns minimal PII (just name + course title)."""
    cert = db.query(LmsCertificate).filter(LmsCertificate.verification_code == code).first()
    if not cert:
        return CertVerifyOut(valid=False)
    u = db.query(User).filter(User.id == cert.user_id).first()
    c = db.query(LmsCourse).filter(LmsCourse.id == cert.course_id).first()
    return CertVerifyOut(
        valid=True,
        user_name=u.name if u else None,
        course_title=c.title if c else None,
        issued_at=cert.issued_at,
    )


# ─── Reports ─────────────────────────────────────────────────────────
def _manager_report_ids(db: Session, current: dict) -> Optional[List[str]]:
    """For managers, return their direct-report user ids (possibly empty).
    For admins, return None (no scoping). Used by report endpoints."""
    if current["is_admin"]:
        return None
    return [
        u.id for u in db.query(User.id).filter(
            or_(User.manager_id == current["id"], User.secondary_manager_id == current["id"])
        ).all()
    ]


@router.get("/reports/funnel")
def report_funnel(db: Session = Depends(get_db), current: dict = Depends(require("lms", "view", min_scope="team"))):
    from sqlalchemy import func
    q = db.query(LmsEnrollment.status, func.count(LmsEnrollment.id)).filter(LmsEnrollment.deleted_at.is_(None))
    scope = _manager_report_ids(db, current)
    if scope is not None:
        if not scope:
            return []
        q = q.filter(LmsEnrollment.user_id.in_(scope))
    rows = q.group_by(LmsEnrollment.status).all()
    return [{"status": s, "count": c} for s, c in rows]


@router.get("/reports/per-course")
def report_per_course(db: Session = Depends(get_db), current: dict = Depends(require("lms", "view", min_scope="team"))):
    from sqlalchemy import func
    q = db.query(LmsEnrollment.course_id, LmsEnrollment.status, func.count(LmsEnrollment.id)).filter(LmsEnrollment.deleted_at.is_(None))
    scope = _manager_report_ids(db, current)
    if scope is not None:
        if not scope:
            return []
        q = q.filter(LmsEnrollment.user_id.in_(scope))
    rows = q.group_by(LmsEnrollment.course_id, LmsEnrollment.status).all()
    return [{"course_id": cid, "status": s, "count": c} for cid, s, c in rows]


@router.get("/reports/overdue", response_model=List[EnrollmentOut])
def report_overdue(db: Session = Depends(get_db), current: dict = Depends(require("lms", "view", min_scope="team"))):
    from datetime import date as date_cls
    q = db.query(LmsEnrollment).filter(
        LmsEnrollment.deleted_at.is_(None),
        LmsEnrollment.due_date.isnot(None),
        LmsEnrollment.due_date < date_cls.today(),
        ~LmsEnrollment.status.in_(("completed",)),
    )
    scope = _manager_report_ids(db, current)
    if scope is not None:
        if not scope:
            return []
        q = q.filter(LmsEnrollment.user_id.in_(scope))
    rows = q.all()
    return [_enroll_out(db, e) for e in rows]


@router.get("/reports/courses/{course_id}/detail")
def report_course_detail(
    course_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("lms", "edit", min_scope="team")),
):
    """Granular per-course report: every learner × every lesson, with completion,
    time spent, quiz attempts and best score. Used by the LMS Reports page.

    Manager scope: only their direct reports. Admin: everyone."""
    from app.models.user import User
    course = db.query(LmsCourse).filter(LmsCourse.id == course_id, LmsCourse.deleted_at.is_(None)).first()
    if not course:
        raise HTTPException(status_code=404, detail="Course not found")

    modules = db.query(LmsModule).filter(LmsModule.course_id == course_id).order_by(*MODULE_ORDER).all()
    lessons_by_module: dict[str, list[LmsLesson]] = {m.id: [] for m in modules}
    for l in db.query(LmsLesson).filter(LmsLesson.module_id.in_([m.id for m in modules])).order_by(*LESSON_ORDER).all():
        lessons_by_module[l.module_id].append(l)

    flat_lessons: list[LmsLesson] = []
    for m in modules:
        for l in lessons_by_module.get(m.id, []):
            flat_lessons.append(l)

    # Enrollments (with manager scoping for non-admins)
    enroll_q = db.query(LmsEnrollment).filter(
        LmsEnrollment.course_id == course_id,
        LmsEnrollment.deleted_at.is_(None),
    )
    if not current["is_admin"]:
        report_ids = [
            u.id for u in db.query(User).filter(
                or_(User.manager_id == current["id"], User.secondary_manager_id == current["id"])
            ).all()
        ]
        if not report_ids:
            return {
                "course": {"id": course.id, "code": course.code, "title": course.title},
                "lessons": [
                    {"id": l.id, "module_id": l.module_id, "module_title": next((m.title for m in modules if m.id == l.module_id), ""),
                     "title": l.title, "type": l.type, "order": l.order}
                    for l in flat_lessons
                ],
                "rows": [],
                "summary": {"enrolled": 0, "completed": 0, "in_progress": 0, "not_started": 0, "failed": 0,
                            "avg_score": None, "avg_time_min": None},
            }
        enroll_q = enroll_q.filter(LmsEnrollment.user_id.in_(report_ids))

    enrollments = enroll_q.all()
    user_ids = [e.user_id for e in enrollments]
    users_by_id = {u.id: u for u in db.query(User).filter(User.id.in_(user_ids)).all()} if user_ids else {}

    # Bulk-load progress + attempts in 2 queries
    enrollment_ids = [e.id for e in enrollments]
    progress_rows = (
        db.query(LmsLessonProgress)
        .filter(LmsLessonProgress.enrollment_id.in_(enrollment_ids)).all()
        if enrollment_ids else []
    )
    progress_by_enroll: dict[str, dict[str, LmsLessonProgress]] = {}
    for p in progress_rows:
        progress_by_enroll.setdefault(p.enrollment_id, {})[p.lesson_id] = p

    attempts_rows = (
        db.query(LmsQuizAttempt)
        .filter(LmsQuizAttempt.enrollment_id.in_(enrollment_ids)).all()
        if enrollment_ids else []
    )
    # group attempts by (enrollment_id, lesson_id)
    attempts_by_key: dict[tuple[str, str | None], list[LmsQuizAttempt]] = {}
    for a in attempts_rows:
        attempts_by_key.setdefault((a.enrollment_id, a.lesson_id), []).append(a)

    rows = []
    total_score = 0
    total_score_n = 0
    total_time = 0
    total_time_n = 0

    for e in enrollments:
        u = users_by_id.get(e.user_id)
        prog_map = progress_by_enroll.get(e.id, {})
        completed_count = sum(1 for p in prog_map.values() if p.completed_at)
        time_total = sum((p.time_spent_seconds or 0) for p in prog_map.values())
        if e.score_pct is not None:
            total_score += e.score_pct
            total_score_n += 1
        if time_total:
            total_time += time_total
            total_time_n += 1

        per_lesson = []
        for l in flat_lessons:
            p = prog_map.get(l.id)
            attempts = attempts_by_key.get((e.id, l.id), [])
            best = max((a.score_pct for a in attempts if a.score_pct is not None), default=None)
            per_lesson.append({
                "lesson_id": l.id,
                "completed_at": p.completed_at.isoformat() if p and p.completed_at else None,
                "time_spent_seconds": p.time_spent_seconds if p else 0,
                "video_position_seconds": p.video_position_seconds if p else 0,
                "last_accessed_at": p.last_accessed_at.isoformat() if p and p.last_accessed_at else None,
                "attempts": len(attempts),
                "best_score_pct": best,
            })

        rows.append({
            "enrollment_id": e.id,
            "user_id": e.user_id,
            "user_name": u.name if u else None,
            "user_email": u.email if u else None,
            "status": e.status,
            "assigned_at": e.assigned_at.isoformat() if e.assigned_at else None,
            "due_date": e.due_date.isoformat() if e.due_date else None,
            "started_at": e.started_at.isoformat() if e.started_at else None,
            "completed_at": e.completed_at.isoformat() if e.completed_at else None,
            "score_pct": e.score_pct,
            "attempts_used": e.attempts_used,
            "lessons_completed": completed_count,
            "lessons_total": len(flat_lessons),
            "completion_pct": int(round((completed_count / len(flat_lessons)) * 100)) if flat_lessons else 0,
            "time_spent_seconds": time_total,
            "per_lesson": per_lesson,
        })

    by_status = {"completed": 0, "in_progress": 0, "not_started": 0, "failed": 0}
    for e in enrollments:
        by_status[e.status] = by_status.get(e.status, 0) + 1

    return {
        "course": {"id": course.id, "code": course.code, "title": course.title,
                   "issues_certificate": course.issues_certificate,
                   "pass_threshold_pct": course.pass_threshold_pct,
                   "max_attempts": course.max_attempts},
        "lessons": [
            {"id": l.id, "module_id": l.module_id,
             "module_title": next((m.title for m in modules if m.id == l.module_id), ""),
             "title": l.title, "type": l.type, "order": l.order}
            for l in flat_lessons
        ],
        "rows": rows,
        "summary": {
            "enrolled": len(enrollments),
            **by_status,
            "avg_score_pct": int(round(total_score / total_score_n)) if total_score_n else None,
            "avg_time_min": int(round((total_time / total_time_n) / 60)) if total_time_n else None,
        },
    }


@router.get("/reports/learner/{user_id}")
def report_learner_detail(
    user_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("lms", "edit", min_scope="team")),
):
    """All courses a single learner is enrolled in, with progress per course.
    Manager: only if `user_id` is a direct report. Admin: anyone."""
    from app.models.user import User
    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    if not current["is_admin"] and current["id"] not in (target.manager_id, target.secondary_manager_id):
        raise HTTPException(status_code=403, detail="Not your direct report")

    enrollments = db.query(LmsEnrollment).filter(
        LmsEnrollment.user_id == user_id, LmsEnrollment.deleted_at.is_(None),
    ).all()
    enrollment_ids = [e.id for e in enrollments]
    course_ids = list({e.course_id for e in enrollments})
    courses_by_id = {c.id: c for c in db.query(LmsCourse).filter(LmsCourse.id.in_(course_ids)).all()} if course_ids else {}
    progress_rows = (
        db.query(LmsLessonProgress).filter(LmsLessonProgress.enrollment_id.in_(enrollment_ids)).all()
        if enrollment_ids else []
    )
    progress_by_enroll: dict[str, list[LmsLessonProgress]] = {}
    for p in progress_rows:
        progress_by_enroll.setdefault(p.enrollment_id, []).append(p)

    # Lessons per course (for ratio)
    course_lesson_count: dict[str, int] = {}
    if course_ids:
        rows = (
            db.query(LmsModule.course_id, LmsLesson.id)
            .join(LmsLesson, LmsLesson.module_id == LmsModule.id)
            .filter(LmsModule.course_id.in_(course_ids)).all()
        )
        for cid, _ in rows:
            course_lesson_count[cid] = course_lesson_count.get(cid, 0) + 1

    out = []
    for e in enrollments:
        c = courses_by_id.get(e.course_id)
        ps = progress_by_enroll.get(e.id, [])
        completed = sum(1 for p in ps if p.completed_at)
        time_total = sum((p.time_spent_seconds or 0) for p in ps)
        total_lessons = course_lesson_count.get(e.course_id, 0)
        out.append({
            "enrollment_id": e.id,
            "course_id": e.course_id,
            "course_code": c.code if c else None,
            "course_title": c.title if c else None,
            "status": e.status,
            "assigned_at": e.assigned_at.isoformat() if e.assigned_at else None,
            "due_date": e.due_date.isoformat() if e.due_date else None,
            "completed_at": e.completed_at.isoformat() if e.completed_at else None,
            "score_pct": e.score_pct,
            "lessons_completed": completed,
            "lessons_total": total_lessons,
            "completion_pct": int(round((completed / total_lessons) * 100)) if total_lessons else 0,
            "time_spent_seconds": time_total,
        })
    return {"user": {"id": target.id, "name": target.name, "email": target.email}, "courses": out}
