"""LMS linear gating — the order the learner sees is the order the server enforces.

Courses carry duplicate `order` values (a module deleted and another added gets
the same index; lessons created before positions were assigned all sit at 0).
The player shows modules grouped, lessons in their module; the gate must walk
the very same sequence, or a learner who finished the previous lesson is told
"Complete the previous lesson first".

Needs a local Postgres (same setup as test_presence_api.py: its own database,
migrated to head, skipped when Postgres is unreachable).
"""
import os
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ADMIN_URL = os.environ.get("GEOFENCE_TEST_ADMIN_URL", "postgresql://crm:crm@localhost:5432/postgres")
TEST_DB = os.environ.get("GEOFENCE_TEST_DB", "crm_geofence_test")
TEST_URL = ADMIN_URL.rsplit("/", 1)[0] + "/" + TEST_DB

sqlalchemy = pytest.importorskip("sqlalchemy")
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

DOMAIN = "lms-order.example.com"
PW = "Learner-pass-1"


def _prepare_db():
    try:
        eng = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
        with eng.connect() as c:
            exists = c.execute(text("SELECT 1 FROM pg_database WHERE datname=:n"), {"n": TEST_DB}).first()
            if not exists:
                c.execute(text(f'CREATE DATABASE "{TEST_DB}"'))
        eng.dispose()
    except Exception as e:  # pragma: no cover - environment dependent
        pytest.skip(f"Postgres not reachable for DB tests: {e}")
    env = {**os.environ, "DATABASE_URL": TEST_URL}
    r = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT, env=env,
                       capture_output=True, text=True)
    if r.returncode != 0:
        pytest.fail("alembic upgrade failed:\n" + r.stderr[-3000:])


@pytest.fixture(scope="module")
def Session():
    _prepare_db()
    eng = create_engine(TEST_URL)
    yield sessionmaker(bind=eng, autoflush=False, autocommit=False, future=True)
    eng.dispose()


def _cleanup(s):
    s.execute(text("DELETE FROM lms_courses WHERE code LIKE 'ORD-%'"))
    s.execute(text("DELETE FROM users WHERE email LIKE :d"), {"d": f"%@{DOMAIN}"})
    s.commit()


@pytest.fixture()
def db(Session):
    s = Session()
    _cleanup(s)
    yield s
    _cleanup(s)
    s.close()


@pytest.fixture()
def client(Session, db):
    from fastapi.testclient import TestClient
    from app.database import get_db
    from app.main import app

    def _get_db():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _get_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.pop(get_db, None)


def _profile_id(db, name):
    return db.execute(text("SELECT id FROM profiles WHERE name=:n"), {"n": name}).scalar()


def make_user(db, name, profile):
    from app.auth.password import hash_password
    from app.models.user import User
    u = User(email=f"{name}-{uuid.uuid4().hex[:6]}@{DOMAIN}", name=name,
             password_hash=hash_password(PW), profile_id=_profile_id(db, profile))
    db.add(u)
    db.commit()
    return u


def auth(client, user):
    tok = client.post("/api/auth/login", json={"email": user.email, "password": PW}).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


T0 = datetime(2026, 8, 1, tzinfo=timezone.utc)


def make_course(db, author, layout):
    """layout: [(module_order, [lesson_order, ...]), ...] in the order an admin
    built them (created_at increases along the list)."""
    from app.models.lms import LmsCourse, LmsModule, LmsLesson
    c = LmsCourse(title="GEN-AI Basics (order test)", code=f"ORD-{uuid.uuid4().hex[:6]}",
                  visibility="published")
    db.add(c)
    db.flush()
    tick = 0
    for mi, (m_order, lesson_orders) in enumerate(layout, start=1):
        tick += 1
        m = LmsModule(course_id=c.id, title=f"Module {mi}", order=m_order, created_at=T0 + timedelta(minutes=tick))
        db.add(m)
        db.flush()
        for li, l_order in enumerate(lesson_orders, start=1):
            tick += 1
            db.add(LmsLesson(module_id=m.id, title=f"{mi}.{li}", type="text", body="<p>x</p>",
                             order=l_order, created_at=T0 + timedelta(minutes=tick)))
    db.commit()
    return c


def outline(client, h, course_id):
    """The lesson order the learner sees — the player flattens /lms/courses/{id}."""
    c = client.get(f"/api/lms/courses/{course_id}", headers=h).json()
    return [(l["id"], l["title"]) for m in c["modules"] for l in m["lessons"]]


def enroll(client, h, course_id):
    r = client.post("/api/lms/enrollments/self-enroll", headers=h, json={"course_id": course_id})
    assert r.status_code in (200, 201), r.text
    return r.json()["id"]


def walk(client, h, enrollment_id, lessons):
    """Open + complete each lesson in the order shown; returns the first title
    the server refused, or None."""
    for lid, title in lessons:
        r = client.get(f"/api/lms/enrollments/{enrollment_id}/lessons/{lid}", headers=h)
        if r.status_code != 200:
            return title
        r = client.patch(f"/api/lms/enrollments/{enrollment_id}/lessons/{lid}", headers=h,
                         json={"mark_complete": True})
        assert r.status_code == 200, r.text
    return None


# Two modules share order 2 (one was deleted, another added); module 2's
# lessons were created before positions were assigned (all 0); module 4 has
# a duplicate after a delete + add.
MESSY = [(0, [0, 1, 2]), (1, [0, 0, 0, 0]), (2, [0, 1, 2, 3]), (2, [0, 1, 2]), (3, [0, 1, 1, 2])]


@pytest.mark.parametrize("layout", [
    [(0, [0, 1]), (1, [0, 1, 2])],     # clean course — unchanged behaviour
    MESSY,
], ids=["clean", "duplicate-orders"])
def test_learner_can_finish_every_lesson_in_the_order_shown(client, db, layout):
    admin = make_user(db, "admin", "Administrator")
    learner = make_user(db, "learner", "Member")
    course = make_course(db, admin, layout)
    h = auth(client, learner)
    shown = outline(client, h, course.id)
    # The outline follows the order the course was built in.
    expected = [f"{mi}.{li}" for mi, (_, ls) in enumerate(layout, start=1) for li in range(1, len(ls) + 1)]
    assert [t for _, t in shown] == expected
    refused = walk(client, h, enroll(client, h, course.id), shown)
    assert refused is None, f"server refused {refused} although every lesson before it was completed"


def test_next_lesson_still_locked_until_previous_completed(client, db):
    admin = make_user(db, "admin", "Administrator")
    learner = make_user(db, "learner", "Member")
    course = make_course(db, admin, MESSY)
    h = auth(client, learner)
    shown = outline(client, h, course.id)
    eid = enroll(client, h, course.id)
    assert client.get(f"/api/lms/enrollments/{eid}/lessons/{shown[0][0]}", headers=h).status_code == 200
    r = client.get(f"/api/lms/enrollments/{eid}/lessons/{shown[1][0]}", headers=h)
    assert r.status_code == 400 and r.json()["detail"] == "Complete the previous lesson first"


def test_completed_lessons_stay_open_after_a_lesson_is_inserted_earlier(client, db):
    """An admin adding a lesson to an earlier module must not lock learners out
    of lessons they already finished."""
    from app.models.lms import LmsLesson, LmsModule
    admin = make_user(db, "admin", "Administrator")
    learner = make_user(db, "learner", "Member")
    course = make_course(db, admin, [(0, [0, 1]), (1, [0, 1])])
    h = auth(client, learner)
    shown = outline(client, h, course.id)
    eid = enroll(client, h, course.id)
    assert walk(client, h, eid, shown[:3]) is None          # 1.1, 1.2, 2.1 done

    m1 = db.query(LmsModule).filter(LmsModule.course_id == course.id).order_by(LmsModule.order).first()
    db.add(LmsLesson(module_id=m1.id, title="1.3 (new)", type="text", body="<p>x</p>", order=2))
    db.commit()

    done_21 = shown[2][0]
    assert client.get(f"/api/lms/enrollments/{eid}/lessons/{done_21}", headers=h).status_code == 200
    # The not-yet-done lesson after the new one is gated by it, as before.
    assert client.get(f"/api/lms/enrollments/{eid}/lessons/{shown[3][0]}", headers=h).status_code == 400


def test_new_modules_and_lessons_append_after_existing_ones(client, db):
    admin = make_user(db, "admin", "Administrator")
    course = make_course(db, admin, [(0, [0, 1, 2]), (2, [0])])   # a gap/duplicate-prone history
    h = auth(client, admin)
    # The web sends order = current count; after deletes that collides.
    r = client.post(f"/api/lms/courses/{course.id}/modules", headers=h, json={"title": "Module 3", "order": 1})
    assert r.status_code == 200, r.text
    m1 = client.get(f"/api/lms/courses/{course.id}", headers=h).json()["modules"][0]
    r = client.post(f"/api/lms/courses/modules/{m1['id']}/lessons", headers=h,
                    json={"title": "1.4", "type": "text", "body": "<p>x</p>", "order": 1})
    assert r.status_code == 200, r.text
    c = client.get(f"/api/lms/courses/{course.id}", headers=h).json()
    assert [m["title"] for m in c["modules"]] == ["Module 1", "Module 2", "Module 3"]
    assert [l["title"] for l in c["modules"][0]["lessons"]] == ["1.1", "1.2", "1.3", "1.4"]


# ── assessments: attempt limits and cooldown are per quiz ─────────────────────

def make_quiz_course(db, n_quizzes=3, max_attempts=2, cooldown_hours=24):
    """Text lesson, then n quiz lessons (one single-choice question each)."""
    from app.models.lms import LmsCourse, LmsModule, LmsLesson, LmsQuiz, LmsQuizQuestion
    c = LmsCourse(title="Quiz course (order test)", code=f"ORD-{uuid.uuid4().hex[:6]}", visibility="published",
                  max_attempts=max_attempts, cooldown_hours=cooldown_hours, pass_threshold_pct=70)
    db.add(c)
    db.flush()
    m = LmsModule(course_id=c.id, title="Module 1", order=0)
    db.add(m)
    db.flush()
    db.add(LmsLesson(module_id=m.id, title="1.1", type="text", body="<p>x</p>", order=0))
    for i in range(1, n_quizzes + 1):
        q = LmsQuiz(title=f"Quiz {i} (order test)")
        db.add(q)
        db.flush()
        db.add(LmsQuizQuestion(quiz_id=q.id, type="single_choice", prompt="Pick a", points=1, order=0,
                               choices=[{"id": "a", "text": "a", "correct": True},
                                        {"id": "b", "text": "b", "correct": False}]))
        db.add(LmsLesson(module_id=m.id, title=f"Assessment {i}", type="quiz", quiz_id=q.id, order=i))
    db.commit()
    return c


def _quiz_lessons(client, h, course_id):
    c = client.get(f"/api/lms/courses/{course_id}", headers=h).json()
    return [l for m in c["modules"] for l in m["lessons"]]


def take(client, h, eid, lesson, correct=True):
    r = client.post("/api/lms/quiz-attempts/start", headers=h,
                    json={"enrollment_id": eid, "quiz_id": lesson["quiz_id"], "lesson_id": lesson["id"]})
    if r.status_code != 200:
        return r
    qs = r.json()["questions"]
    return client.post(f"/api/lms/quiz-attempts/{r.json()['attempt_id']}/submit", headers=h,
                       json={"answers": {q["id"]: "a" if correct else "b" for q in qs}})


@pytest.fixture()
def quiz_cleanup(db):
    yield
    db.execute(text("DELETE FROM lms_quizzes WHERE title LIKE '%(order test)'"))
    db.commit()


def test_passing_one_assessment_never_blocks_the_next(client, db, quiz_cleanup):
    """3 assessments, max 2 attempts, 24 h cooldown: passing each one in turn
    must work straight away (the cooldown and the limit used to be course-wide)."""
    admin = make_user(db, "admin", "Administrator")
    learner = make_user(db, "learner", "Member")
    course = make_quiz_course(db, n_quizzes=3, max_attempts=2, cooldown_hours=24)
    h = auth(client, learner)
    lessons = _quiz_lessons(client, h, course.id)
    eid = enroll(client, h, course.id)
    assert walk(client, h, eid, [(lessons[0]["id"], "1.1")]) is None
    for lesson in lessons[1:]:
        assert client.get(f"/api/lms/enrollments/{eid}/lessons/{lesson['id']}", headers=h).status_code == 200
        r = take(client, h, eid, lesson)
        assert r.status_code == 200, f"{lesson['title']}: {r.text}"
        assert r.json()["passed"] is True
    enr = [e for e in client.post("/api/lms/enrollments/list", headers=h, json={"user_id": "me"}).json()
           if e["id"] == eid][0]
    assert enr["status"] == "completed"


def test_failed_attempt_cools_down_only_that_quiz(client, db, quiz_cleanup):
    learner = make_user(db, "learner", "Member")
    course = make_quiz_course(db, n_quizzes=1, max_attempts=3, cooldown_hours=24)
    h = auth(client, learner)
    lessons = _quiz_lessons(client, h, course.id)
    eid = enroll(client, h, course.id)
    walk(client, h, eid, [(lessons[0]["id"], "1.1")])
    quiz = lessons[1]
    opened = client.get(f"/api/lms/enrollments/{eid}/lessons/{quiz['id']}", headers=h).json()
    assert opened["quiz_attempts_used"] == 0 and opened["quiz_next_attempt_at"] is None
    assert take(client, h, eid, quiz, correct=False).json()["passed"] is False
    blocked = take(client, h, eid, quiz)
    assert blocked.status_code == 400 and blocked.json()["detail"].startswith("Try again after")
    opened = client.get(f"/api/lms/enrollments/{eid}/lessons/{quiz['id']}", headers=h).json()
    assert opened["quiz_attempts_used"] == 1 and opened["quiz_next_attempt_at"]


def test_attempt_limit_is_per_quiz(client, db, quiz_cleanup):
    learner = make_user(db, "learner", "Member")
    course = make_quiz_course(db, n_quizzes=2, max_attempts=2, cooldown_hours=0)
    h = auth(client, learner)
    lessons = _quiz_lessons(client, h, course.id)
    eid = enroll(client, h, course.id)
    walk(client, h, eid, [(lessons[0]["id"], "1.1")])
    q1, q2 = lessons[1], lessons[2]
    assert take(client, h, eid, q1, correct=False).json()["passed"] is False
    assert take(client, h, eid, q1).json()["passed"] is True          # 2nd try on quiz 1
    # Quiz 2 has its own two attempts although the course has used two already.
    assert take(client, h, eid, q2, correct=False).json()["passed"] is False
    assert take(client, h, eid, q2).json()["passed"] is True
    # Exhausting one quiz still blocks that quiz.
    course2 = make_quiz_course(db, n_quizzes=1, max_attempts=1, cooldown_hours=0)
    l2 = _quiz_lessons(client, h, course2.id)
    eid2 = enroll(client, h, course2.id)
    walk(client, h, eid2, [(l2[0]["id"], "1.1")])
    assert take(client, h, eid2, l2[1], correct=False).json()["passed"] is False
    r = take(client, h, eid2, l2[1])
    assert r.status_code == 400 and "Maximum 1 attempts" in r.json()["detail"]


def test_learners_blocked_by_the_old_course_wide_count_are_unblocked(client, db, quiz_cleanup):
    learner = make_user(db, "learner", "Member")
    course = make_quiz_course(db, n_quizzes=1, max_attempts=2, cooldown_hours=24)
    h = auth(client, learner)
    lessons = _quiz_lessons(client, h, course.id)
    eid = enroll(client, h, course.id)
    walk(client, h, eid, [(lessons[0]["id"], "1.1")])
    # What live enrollments look like after passing earlier assessments.
    db.execute(text("UPDATE lms_enrollments SET attempts_used=5, last_attempt_at=now(), status='failed' WHERE id=:i"),
               {"i": eid})
    db.commit()
    r = take(client, h, eid, lessons[1])
    assert r.status_code == 200 and r.json()["passed"] is True


def test_finishing_the_last_lesson_completes_the_course(client, db):
    learner = make_user(db, "learner", "Member")
    admin = make_user(db, "admin", "Administrator")
    course = make_course(db, admin, [(0, [0, 1]), (1, [0])])
    h = auth(client, learner)
    shown = outline(client, h, course.id)
    eid = enroll(client, h, course.id)
    assert walk(client, h, eid, shown[:1]) is None
    enr = lambda: [e for e in client.post("/api/lms/enrollments/list", headers=h, json={"user_id": "me"}).json()
                   if e["id"] == eid][0]
    assert enr()["current_lesson_id"] == shown[1][0]        # advanced to the next lesson
    assert walk(client, h, eid, shown[1:]) is None
    assert enr()["status"] == "completed"


def test_a_quiz_with_no_questions_or_deleted_quiz_never_locks_the_course(client, db, quiz_cleanup):
    from app.models.lms import LmsQuizQuestion, LmsQuiz
    learner = make_user(db, "learner", "Member")
    course = make_quiz_course(db, n_quizzes=2, max_attempts=2, cooldown_hours=24)
    h = auth(client, learner)
    lessons = _quiz_lessons(client, h, course.id)
    empty, gone = lessons[1], lessons[2]
    db.query(LmsQuizQuestion).filter(LmsQuizQuestion.quiz_id == empty["quiz_id"]).delete()
    db.query(LmsQuiz).filter(LmsQuiz.id == gone["quiz_id"]).delete()    # lesson.quiz_id → NULL
    db.commit()
    eid = enroll(client, h, course.id)
    walk(client, h, eid, [(lessons[0]["id"], "1.1")])
    for lesson in (empty, gone):
        opened = client.get(f"/api/lms/enrollments/{eid}/lessons/{lesson['id']}", headers=h).json()
        assert opened["quiz_available"] is False
        r = client.patch(f"/api/lms/enrollments/{eid}/lessons/{lesson['id']}", headers=h, json={"mark_complete": True})
        assert r.json()["completed_at"]


def test_a_real_quiz_cannot_be_clicked_complete(client, db, quiz_cleanup):
    learner = make_user(db, "learner", "Member")
    course = make_quiz_course(db, n_quizzes=1)
    h = auth(client, learner)
    lessons = _quiz_lessons(client, h, course.id)
    eid = enroll(client, h, course.id)
    walk(client, h, eid, [(lessons[0]["id"], "1.1")])
    assert client.get(f"/api/lms/enrollments/{eid}/lessons/{lessons[1]['id']}", headers=h).json()["quiz_available"] is True
    r = client.patch(f"/api/lms/enrollments/{eid}/lessons/{lessons[1]['id']}", headers=h, json={"mark_complete": True})
    assert r.json()["completed_at"] is None
