"""Monthly work reports — month boundaries (IST), attribution, idempotent generation.

Needs a local Postgres (same setup as test_lms_lesson_order.py: its own database,
migrated to head, skipped when Postgres is unreachable).
"""
import os
import subprocess
import sys
import uuid
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ADMIN_URL = os.environ.get("GEOFENCE_TEST_ADMIN_URL", "postgresql://crm:crm@localhost:5432/postgres")
TEST_DB = os.environ.get("GEOFENCE_TEST_DB", "crm_geofence_test")
TEST_URL = ADMIN_URL.rsplit("/", 1)[0] + "/" + TEST_DB

sqlalchemy = pytest.importorskip("sqlalchemy")
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

DOMAIN = "work-reports.example.com"
IST = ZoneInfo("Asia/Kolkata")
OCT = date(2026, 10, 1)


def _prepare_db():
    try:
        eng = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
        with eng.connect() as c:
            if not c.execute(text("SELECT 1 FROM pg_database WHERE datname=:n"), {"n": TEST_DB}).first():
                c.execute(text(f'CREATE DATABASE "{TEST_DB}"'))
        eng.dispose()
    except Exception as e:  # pragma: no cover - environment dependent
        pytest.skip(f"Postgres not reachable for DB tests: {e}")
    r = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT,
                       env={**os.environ, "DATABASE_URL": TEST_URL}, capture_output=True, text=True)
    if r.returncode != 0:
        pytest.fail("alembic upgrade failed:\n" + r.stderr[-3000:])


@pytest.fixture(scope="module")
def Session():
    _prepare_db()
    eng = create_engine(TEST_URL)
    yield sessionmaker(bind=eng, autoflush=False, autocommit=False, future=True)
    eng.dispose()


def _cleanup(s):
    s.execute(text("DELETE FROM monthly_work_reports WHERE user_id IN (SELECT id FROM users WHERE email LIKE :d)"), {"d": f"%@{DOMAIN}"})
    s.execute(text("DELETE FROM screening_sessions WHERE candidate_id IN (SELECT id FROM candidates WHERE primary_email LIKE :d)"), {"d": f"%@{DOMAIN}"})
    s.execute(text("DELETE FROM jd_assignments WHERE candidate_id IN (SELECT id FROM candidates WHERE primary_email LIKE :d)"), {"d": f"%@{DOMAIN}"})
    s.execute(text("DELETE FROM job_descriptions WHERE code LIKE 'WR-TEST-%'"))
    s.execute(text("DELETE FROM candidates WHERE primary_email LIKE :d"), {"d": f"%@{DOMAIN}"})
    s.execute(text("DELETE FROM timesheet_month_summaries WHERE user_id IN (SELECT id FROM users WHERE email LIKE :d)"), {"d": f"%@{DOMAIN}"})
    s.execute(text("DELETE FROM work_report_activities WHERE user_id IN (SELECT id FROM users WHERE email LIKE :d)"), {"d": f"%@{DOMAIN}"})
    s.execute(text("DELETE FROM timesheets WHERE user_id IN (SELECT id FROM users WHERE email LIKE :d)"), {"d": f"%@{DOMAIN}"})
    s.execute(text("DELETE FROM projects WHERE code LIKE 'WR-TEST-%'"))
    s.execute(text("DELETE FROM users WHERE email LIKE :d"), {"d": f"%@{DOMAIN}"})
    s.commit()


@pytest.fixture()
def db(Session):
    s = Session()
    _cleanup(s)
    yield s
    s.rollback()
    _cleanup(s)
    s.close()


def _user(db, name, hire=date(2025, 1, 1)):
    from app.models.user import User
    u = User(email=f"{uuid.uuid4().hex[:8]}@{DOMAIN}", name=name, password_hash="x", hire_date=hire,
             lifecycle_stage="active", active=True)
    db.add(u); db.flush()
    return u


def _day(db, user, project, d, note="worked"):
    from datetime import timedelta
    from app.models.timesheet import Timesheet, TimesheetEntry
    ws = d - timedelta(days=d.weekday())
    t = db.query(Timesheet).filter(Timesheet.user_id == user.id, Timesheet.period_start == ws).first()
    if not t:
        t = Timesheet(user_id=user.id, period_start=ws, period_end=ws + timedelta(days=6), status="approved")
        db.add(t); db.flush()
    db.add(TimesheetEntry(timesheet_id=t.id, project_id=project.id, date=d, day_type="full", hours=8, note=note))


def _project(db):
    from app.models.project import Project
    p = Project(code=f"WR-TEST-{uuid.uuid4().hex[:6]}", name="WR test project", status="active")
    db.add(p); db.flush()
    return p


def test_timesheet_days_respect_the_month(db):
    from app.services.work_reports import build_reports
    u, p = _user(db, "Month Edge"), _project(db)
    _day(db, u, p, date(2026, 9, 30))   # September
    _day(db, u, p, date(2026, 10, 1))
    _day(db, u, p, date(2026, 10, 30))
    _day(db, u, p, date(2026, 11, 2))   # November
    db.commit()
    ts = build_reports(db, OCT, [u.id])[u.id]["timesheet"]
    assert [x["date"] for x in ts["days"]] == ["2026-10-01", "2026-10-30"]
    assert ts["days_logged"] == 2 and ts["hours"] == 16


def test_screening_month_follows_ist_not_utc(db):
    from app.models.candidate import Candidate
    from app.models.screening import ScreeningSession
    from app.services.work_reports import build_reports
    u = _user(db, "IST Recruiter")
    c = Candidate(full_name="WR Cand", primary_email=f"c1@{DOMAIN}")
    db.add(c); db.flush()
    late_oct = datetime(2026, 10, 31, 23, 30, tzinfo=IST)   # 18:00 UTC — still October in IST
    early_nov = datetime(2026, 11, 1, 0, 30, tzinfo=IST)    # 19:00 UTC on 31 Oct — November in IST
    for when in (late_oct, early_nov):
        s = ScreeningSession(candidate_id=c.id, status="expired", created_by_id=u.id, invite_sent_at=when)
        db.add(s); db.flush()
        s.created_at = when
    db.commit()
    assert build_reports(db, OCT, [u.id])[u.id]["screenings"]["counts"]["sent"] == 1
    assert build_reports(db, date(2026, 11, 1), [u.id])[u.id]["screenings"]["counts"]["sent"] == 1


def test_submissions_are_credited_to_the_submitter_only(db):
    from app.models.candidate import Candidate
    from app.models.jd import JDAssignment, JobDescription
    from app.services.work_reports import build_reports
    a, b = _user(db, "Recruiter A"), _user(db, "Recruiter B")
    jd = JobDescription(code=f"WR-TEST-{uuid.uuid4().hex[:6]}", title="Role", status="open", assigned_to_user_id=a.id)
    c = Candidate(full_name="WR Cand 2", primary_email=f"c2@{DOMAIN}")
    db.add_all([jd, c]); db.flush()
    jd.created_at = datetime(2026, 10, 2, tzinfo=IST)
    db.add(JDAssignment(jd_id=jd.id, candidate_id=c.id, status="submitted", submitted_by_id=b.id,
                        submitted_at=datetime(2026, 10, 5, 12, tzinfo=IST)))
    db.commit()
    out = build_reports(db, OCT, [a.id, b.id])
    assert out[a.id]["requirements"]["counts"]["submitted"] == 0
    assert out[a.id]["requirements"]["items"][0]["roles"] == ["recruiter"]
    assert out[a.id]["requirements"]["items"][0]["category"] == "in_progress"
    assert out[b.id]["requirements"]["counts"]["submitted"] == 1
    assert out[b.id]["requirements"]["items"][0]["roles"] == ["contributor"]


def test_generation_is_idempotent_and_never_rewrites_a_submitted_report(db):
    from app.models.work_report import MonthlyWorkReport
    from app.services.work_reports import generate_month
    u, p = _user(db, "Idem Person"), _project(db)
    _day(db, u, p, date(2026, 10, 6))
    db.commit()
    first = generate_month(db, OCT, user_ids=[u.id])
    again = generate_month(db, OCT, user_ids=[u.id])
    assert (first["created"], again["created"], again["refreshed"]) == (1, 0, 0)
    r = db.query(MonthlyWorkReport).filter(MonthlyWorkReport.user_id == u.id).one()
    r.status = "submitted"
    db.commit()
    _day(db, u, p, date(2026, 10, 7))   # a late edit after submission
    db.commit()
    third = generate_month(db, OCT, user_ids=[u.id])
    db.refresh(r)
    assert third["frozen"] == 1
    assert r.data["timesheet"]["days_recorded"] == 1   # the snapshot that was submitted


def test_people_outside_the_employment_window_get_no_report(db):
    from app.services.work_reports import build_reports
    joiner = _user(db, "November Joiner", hire=date(2026, 11, 10))
    db.commit()
    assert joiner.id not in build_reports(db, OCT, [joiner.id])


# ── AI month summaries: the production path (resume_analyser._call_llm), stubbed ──
@pytest.fixture()
def llm(monkeypatch):
    from app.config import get_settings
    from app.services import resume_analyser
    monkeypatch.setattr(get_settings(), "enable_dev_ai_stub", False)
    calls = []

    def fake(*, system, user, model, schema, bedrock_model_id=None):
        calls.append(user)
        return {"parsed": {"summary": "The employee fixed the login bug and worked on the billing API across the month.",
                           "points": ["Fixed the login bug", "Worked on the billing API"]},
                "model": "fake-model", "prompt_tokens": 10, "completion_tokens": 5}
    monkeypatch.setattr(resume_analyser, "_call_llm", fake)
    return calls


def test_month_summary_reads_the_whole_month_and_calls_only_when_needed(db, llm):
    from app.services import timesheet_summaries as ts
    u, p = _user(db, "Summary Person"), _project(db)
    assert ts.generate(db, u.id, OCT, u.id)["status"] == "empty"            # nothing written → no call
    assert llm == []
    _day(db, u, p, date(2026, 10, 6), note="Fixed the login bug")
    _day(db, u, p, date(2026, 10, 20), note="Worked on the billing API")
    _day(db, u, p, date(2026, 11, 2), note="November work")                 # other month — excluded
    db.commit()
    out = ts.generate(db, u.id, OCT, u.id)
    assert out["status"] == "fresh" and out["summary"]["days_covered"] == 2 and out["summary"]["covers_until"] == "2026-10-20"
    assert len(llm) == 1 and "Fixed the login bug" in llm[0] and "Worked on the billing API" in llm[0]
    assert "November work" not in llm[0] and "October 2026" in llm[0]
    ts.generate(db, u.id, OCT, u.id)                                         # unchanged → reuse
    assert len(llm) == 1
    _day(db, u, p, date(2026, 10, 21), note="Wrote tests for the billing API")   # any change in the month → stale
    db.commit()
    assert ts.state(db, u.id, OCT)["status"] == "stale"
    ts.generate(db, u.id, OCT, u.id)
    assert len(llm) == 2 and "Wrote tests" in llm[1]


def test_month_summary_failure_is_reported_not_stored(db, monkeypatch):
    from app.config import get_settings
    from app.services import resume_analyser, timesheet_summaries as ts
    monkeypatch.setattr(get_settings(), "enable_dev_ai_stub", False)

    def boom(**_):
        raise RuntimeError("NoCredentialsError")
    monkeypatch.setattr(resume_analyser, "_call_llm", boom)
    u, p = _user(db, "No Creds"), _project(db)
    _day(db, u, p, date(2026, 10, 6))
    db.commit()
    with pytest.raises(ts.SummaryError):
        ts.generate(db, u.id, OCT, u.id)
    assert ts.stored(db, u.id, OCT) is None


def test_report_carries_the_month_summary_and_added_activities(db, llm):
    from app.models.work_report import WorkReportActivity
    from app.services import timesheet_summaries as ts
    from app.services.work_reports import build_reports
    u, p = _user(db, "Report Person"), _project(db)
    _day(db, u, p, date(2026, 10, 6), note="Fixed the login bug")
    _day(db, u, p, date(2026, 10, 7), note="Code review")
    db.add(WorkReportActivity(user_id=u.id, month=OCT, activity_date=date(2026, 10, 8), title="Client demo",
                              description="Demoed the portal", category="meetings", created_by_id=u.id))
    db.commit()
    assert build_reports(db, OCT, [u.id])[u.id]["timesheet"]["ai_summary"] is None
    ts.generate(db, u.id, OCT, u.id)
    d = build_reports(db, OCT, [u.id])[u.id]
    a = d["timesheet"]["ai_summary"]
    assert a["summary"].startswith("The employee") and a["stale"] is False      # report and service agree it's current
    assert "ai_summary" not in d["timesheet"]["days"][0]                         # no per-day summaries any more
    assert [a["title"] for a in d["manual"]["items"]] == ["Client demo"]
    assert d["summary"]["manual_count"] == 1 and d["summary"]["total_activities"] == 2
    _day(db, u, p, date(2026, 10, 9), note="Late addition")
    db.commit()
    assert build_reports(db, OCT, [u.id])[u.id]["timesheet"]["ai_summary"]["stale"] is True
