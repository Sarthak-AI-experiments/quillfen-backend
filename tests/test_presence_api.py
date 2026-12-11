"""Geofenced presence — API + DB tests (brief §11, T-9…T-24).

Needs a local Postgres. Uses its own database (crm_geofence_test, migrated to
head via alembic) and skips cleanly when Postgres is unreachable. Override the
server with GEOFENCE_TEST_ADMIN_URL (a DSN to a database the role can CREATE
DATABASE from; default postgresql://crm:crm@localhost:5432/postgres).
"""
import os
import subprocess
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ADMIN_URL = os.environ.get("GEOFENCE_TEST_ADMIN_URL", "postgresql://crm:crm@localhost:5432/postgres")
TEST_DB = os.environ.get("GEOFENCE_TEST_DB", "crm_geofence_test")
TEST_URL = ADMIN_URL.rsplit("/", 1)[0] + "/" + TEST_DB
IST = ZoneInfo("Asia/Kolkata")

sqlalchemy = pytest.importorskip("sqlalchemy")
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402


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


@pytest.fixture()
def db(Session):
    s = Session()
    # Fresh slate for the tables these tests touch.
    s.execute(text(
        "TRUNCATE presence_events, presence_days, geofences, attendance_days, attendance_months, "
        "deployments, candidates, job_descriptions, leave_requests, timesheet_entries, timesheets, "
        "projects, refresh_tokens RESTART IDENTITY CASCADE"))
    s.execute(text("UPDATE users SET office_geofence_id = NULL"))
    s.execute(text("DELETE FROM users WHERE email LIKE '%@geofence.test'"))
    s.execute(text("DELETE FROM companies WHERE name LIKE 'GF Test%'"))
    s.commit()
    yield s
    s.close()


@pytest.fixture()
def client(Session, db):
    from fastapi.testclient import TestClient
    from app.database import get_db
    from app.main import app
    from app.routers.presence import EVENTS_LIMITER

    def _get_db():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _get_db
    EVENTS_LIMITER._hits.clear()
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.pop(get_db, None)


# ── builders ──────────────────────────────────────────────────────────────────

def _profile_id(db, name):
    return db.execute(text("SELECT id FROM profiles WHERE name=:n"), {"n": name}).scalar()


def make_user(db, name, profile="Member", manager_id=None):
    from app.auth.password import hash_password
    from app.models.user import User
    u = User(email=f"{name.lower()}-{uuid.uuid4().hex[:6]}@geofence.test", name=name,
             password_hash=hash_password("x"), profile_id=_profile_id(db, profile), manager_id=manager_id)
    db.add(u)
    db.commit()
    return u


def team_profile(db):
    """A team-scoped `leaves` viewer — the seeded Manager profile sees `all`."""
    from app.models.permission import Profile, ProfilePermission
    p = db.query(Profile).filter(Profile.name == "GF Team Lead").first()
    if not p:
        p = Profile(name="GF Team Lead", description="test")
        db.add(p)
        db.flush()
        db.add(ProfilePermission(profile_id=p.id, module="leaves", action="view", scope="team"))
        db.commit()
    return p.name


def auth(user):
    from app.auth.jwt import create_access_token
    return {"Authorization": f"Bearer {create_access_token(user.id)}"}


def make_fence(db, name="Indore HQ", kind="office", client_id=None, radius=150, active=True):
    from app.models.geofence import Geofence
    f = Geofence(name=name, kind=kind, latitude=22.7241, longitude=75.8573, radius_m=radius,
                 timezone="Asia/Kolkata", client_id=client_id, active=active)
    db.add(f)
    db.commit()
    return f


def make_client(db, name):
    from app.models.company import Company
    c = Company(name=f"GF Test {name} {uuid.uuid4().hex[:4]}", company_type="client", status="active")
    db.add(c)
    db.commit()
    return c


def deploy(db, user, client, start):
    from app.models.candidate import Candidate
    from app.models.deployment import Deployment
    cand = db.query(Candidate).filter(Candidate.user_id == user.id).first()
    if not cand:
        cand = Candidate(full_name=user.name, user_id=user.id)
        db.add(cand)
        db.flush()
    d = Deployment(candidate_id=cand.id, vendor_company_id=client.id, payroll="in_house",
                   status="active", billing_start=start)
    db.add(d)
    db.commit()
    return d


def event(fence, kind, at, acc=40, mock=False, eid=None):
    return {"id": eid or str(uuid.uuid4()), "geofence_id": fence.id, "event_type": kind,
            "occurred_at": at.isoformat(), "accuracy_m": acc, "source": "auto", "is_mock": mock}


def ist(d, hhmm):
    h, m = map(int, hhmm.split(":"))
    return datetime(d.year, d.month, d.day, h, m, tzinfo=IST)


def recent_weekday(days_back=3):
    d = datetime.now(IST).date() - timedelta(days=days_back)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def count_events(db):
    return db.execute(text("SELECT count(*) FROM presence_events")).scalar()


# ── T-9 idempotency ───────────────────────────────────────────────────────────

def test_t9_identical_batch_twice_is_duplicate(client, db):
    fence = make_fence(db)
    u = make_user(db, "Asha")
    u.office_geofence_id = fence.id
    db.commit()
    d = recent_weekday()
    batch = {"events": [event(fence, "enter", ist(d, "09:14")), event(fence, "exit", ist(d, "13:02")),
                        event(fence, "enter", ist(d, "13:41"))]}
    r1 = client.post("/api/presence/events", json=batch, headers=auth(u))
    assert r1.status_code == 200
    assert len(r1.json()["accepted"]) == 3 and r1.json()["duplicates"] == []
    r2 = client.post("/api/presence/events", json=batch, headers=auth(u))
    assert r2.status_code == 200
    assert r2.json()["accepted"] == [] and len(r2.json()["duplicates"]) == 3
    assert count_events(db) == 3


# ── T-10 / T-11 per-event outcomes ────────────────────────────────────────────

def test_t10_old_event_rejected_batch_not_failed(client, db):
    fence = make_fence(db)
    u = make_user(db, "Bala")
    u.office_geofence_id = fence.id
    db.commit()
    d = recent_weekday()
    old = event(fence, "enter", datetime.now(timezone.utc) - timedelta(days=60))
    batch = {"events": [event(fence, "enter", ist(d, "09:00")), old, event(fence, "exit", ist(d, "17:00"))]}
    r = client.post("/api/presence/events", json=batch, headers=auth(u))
    assert r.status_code == 200
    body = r.json()
    assert len(body["accepted"]) == 2
    assert body["rejected"] == [{"id": old["id"], "reason": "occurred_at older than 30d"}]


def test_t11_future_event_rejected(client, db):
    fence = make_fence(db)
    u = make_user(db, "Chen")
    u.office_geofence_id = fence.id
    db.commit()
    tomorrow = event(fence, "enter", datetime.now(timezone.utc) + timedelta(days=1))
    skew = event(fence, "enter", datetime.now(timezone.utc) + timedelta(minutes=3))
    r = client.post("/api/presence/events", json={"events": [tomorrow, skew]}, headers=auth(u))
    assert r.status_code == 200
    assert r.json()["rejected"] == [{"id": tomorrow["id"], "reason": "occurred_at more than 5 min in the future"}]
    assert r.json()["accepted"] == [skew["id"]]


def test_malformed_event_rejected_alone(client, db):
    fence = make_fence(db)
    u = make_user(db, "Dev")
    u.office_geofence_id = fence.id
    db.commit()
    good = event(fence, "enter", datetime.now(timezone.utc) - timedelta(hours=1))
    bad = {"id": "not-a-uuid", "geofence_id": fence.id, "event_type": "enter"}
    bad2 = {**event(fence, "sideways", datetime.now(timezone.utc))}
    r = client.post("/api/presence/events", json={"events": [good, bad, bad2]}, headers=auth(u))
    assert r.status_code == 200
    assert r.json()["accepted"] == [good["id"]]
    assert {x["reason"] for x in r.json()["rejected"]} == {"id must be a UUID", "event_type must be enter or exit"}


# ── T-2 via the API: stored, discarded, excluded ──────────────────────────────

def test_t2_poor_accuracy_stored_and_excluded(client, db):
    from app.models.geofence import PresenceDay, PresenceEvent
    fence = make_fence(db)
    u = make_user(db, "Esha")
    u.office_geofence_id = fence.id
    db.commit()
    d = recent_weekday()
    bad = event(fence, "enter", ist(d, "08:00"), acc=300)
    r = client.post("/api/presence/events", headers=auth(u), json={"events": [
        bad, event(fence, "enter", ist(d, "09:14")), event(fence, "exit", ist(d, "18:02"))]})
    assert r.status_code == 200 and bad["id"] in r.json()["accepted"]
    assert r.json()["discarded"][0]["id"] == bad["id"]
    db.expire_all()
    row = db.query(PresenceEvent).filter(PresenceEvent.id == bad["id"]).one()
    assert row.discarded_reason
    p = db.query(PresenceDay).filter(PresenceDay.user_id == u.id, PresenceDay.day == d).one()
    assert p.minutes_inside == 528 and p.crossings == 2 and p.confidence == "high"
    assert p.first_enter_at.astimezone(IST).strftime("%H:%M") == "09:14"


# ── T-13 / T-14 fences for me ─────────────────────────────────────────────────

def test_t13_office_plus_two_deployments_exactly(client, db):
    office = make_fence(db, "Indore HQ")
    make_fence(db, "Pune Office")                                   # someone else's office
    c1, c2, c3 = make_client(db, "Initrode"), make_client(db, "Beta"), make_client(db, "Gamma")
    s1 = make_fence(db, "Initrode — Powai", "client_site", c1.id)
    s2 = make_fence(db, "Beta — BKC", "client_site", c2.id)
    make_fence(db, "Gamma — Andheri", "client_site", c3.id)         # not deployed there
    make_fence(db, "Initrode — Old site", "client_site", c1.id, active=False)  # retired
    u = make_user(db, "Farah")
    u.office_geofence_id = office.id
    db.commit()
    deploy(db, u, c1, date(2026, 5, 1))
    deploy(db, u, c2, date(2026, 8, 1))
    r = client.get("/api/geofences/mine", headers=auth(u))
    assert r.status_code == 200
    names = [f["name"] for f in r.json()]
    assert names == ["Indore HQ", "Beta — BKC", "Initrode — Powai"]    # office, then most recent deployment
    assert {f["id"] for f in r.json()} == {office.id, s1.id, s2.id}


def test_t14_capped_at_20_most_relevant_first(client, db):
    office = make_fence(db, "HQ")
    u = make_user(db, "Gita")
    u.office_geofence_id = office.id
    db.commit()
    for i in range(30):
        c = make_client(db, f"C{i:02d}")
        make_fence(db, f"Site {i:02d}", "client_site", c.id)
        deploy(db, u, c, date(2026, 1, 1) + timedelta(days=i))
    r = client.get("/api/geofences/mine", headers=auth(u))
    fences = r.json()
    assert len(fences) == 20
    assert fences[0]["name"] == "HQ"
    assert fences[1]["name"] == "Site 29"          # newest deployment next
    assert "Site 00" not in {f["name"] for f in fences}


# ── T-20 / T-22 / T-21 security + limits ──────────────────────────────────────

def test_t20_employee_cannot_read_another_employees_presence(client, db):
    fence = make_fence(db)
    a, b = make_user(db, "Hari"), make_user(db, "Isha")
    a.office_geofence_id = b.office_geofence_id = fence.id
    db.commit()
    d = recent_weekday()
    client.post("/api/presence/events", headers=auth(a), json={"events": [
        event(fence, "enter", ist(d, "09:00")), event(fence, "exit", ist(d, "17:00"))]})
    mine_b = client.get(f"/api/presence/me?month={d:%Y-%m}", headers=auth(b)).json()
    assert mine_b["cells"] == {}
    assert client.get(f"/api/presence/me?month={d:%Y-%m}", headers=auth(a)).json()["cells"][d.isoformat()]
    # members have own scope — the manager endpoint is closed to them
    r = client.get(f"/api/presence/day-detail?user_id={a.id}&day={d}", headers=auth(b))
    assert r.status_code == 403
    # and admin geofence management is closed too
    assert client.get("/api/geofences", headers=auth(b)).status_code == 403


def test_t22_unassigned_geofence_403(client, db):
    mine, theirs = make_fence(db, "Mine"), make_fence(db, "Other team")
    u = make_user(db, "Jai")
    u.office_geofence_id = mine.id
    db.commit()
    e = event(theirs, "enter", datetime.now(timezone.utc) - timedelta(hours=1))
    r = client.post("/api/presence/events", json={"events": [e]}, headers=auth(u))
    assert r.status_code == 403
    assert e["id"] in r.json()["detail"]["event_ids"]
    assert count_events(db) == 0


def test_t21_batch_of_250_is_413(client, db):
    fence = make_fence(db)
    u = make_user(db, "Kiran")
    u.office_geofence_id = fence.id
    db.commit()
    now = datetime.now(timezone.utc) - timedelta(hours=1)
    r = client.post("/api/presence/events", headers=auth(u),
                    json={"events": [event(fence, "enter", now) for _ in range(250)]})
    assert r.status_code == 413
    assert "200" in r.json()["detail"]
    assert count_events(db) == 0


def test_rate_limit_429(client, db):
    from app.routers.presence import EVENTS_LIMITER
    fence = make_fence(db)
    u = make_user(db, "Lata")
    u.office_geofence_id = fence.id
    db.commit()
    for _ in range(EVENTS_LIMITER.limit):
        assert EVENTS_LIMITER.allow(u.id)
    r = client.post("/api/presence/events", headers=auth(u), json={"events": []})
    assert r.status_code == 429


def test_unauthenticated_401_or_403(client):
    r = client.post("/api/presence/events", json={"events": []})
    assert r.status_code in (401, 403)


def test_manager_day_detail_team_scope(client, db):
    fence = make_fence(db)
    lead = make_user(db, "Lead", profile=team_profile(db))
    report = make_user(db, "Report", manager_id=lead.id)
    stranger = make_user(db, "Stranger")
    report.office_geofence_id = stranger.office_geofence_id = fence.id
    db.commit()
    d = recent_weekday()
    bad = event(fence, "enter", ist(d, "08:55"), acc=400)
    client.post("/api/presence/events", headers=auth(report), json={"events": [
        bad, event(fence, "enter", ist(d, "09:14"), mock=True), event(fence, "exit", ist(d, "18:02"))]})
    r = client.get(f"/api/presence/day-detail?user_id={report.id}&day={d}", headers=auth(lead))
    assert r.status_code == 200
    body = r.json()
    assert body["presence"]["confidence"] == "unreliable"
    assert any(x["code"] == "mock_location" for x in body["presence"]["confidence_reasons"])
    assert any(f["code"] == "mock_location" for f in body["flags"])
    discarded = [e for e in body["events"] if e["discarded_reason"]]
    assert len(discarded) == 1 and discarded[0]["accuracy_m"] == 400 and discarded[0]["counted"] is False
    assert len(body["events"]) == 3
    assert client.get(f"/api/presence/day-detail?user_id={stranger.id}&day={d}",
                      headers=auth(lead)).status_code == 403


# ── T-12 / T-23 admin ─────────────────────────────────────────────────────────

def test_t12_admin_validation(client, db):
    admin = make_user(db, "Admin", profile="Administrator")
    h = auth(admin)
    base = {"name": "Acme Office Demo", "kind": "office", "latitude": 22.7241, "longitude": 75.8573,
            "radius_m": 150, "timezone": "Asia/Kolkata"}
    r = client.post("/api/geofences", json={**base, "radius_m": 25}, headers=h)
    assert r.status_code == 400 and "at least 100" in r.json()["detail"]
    r = client.post("/api/geofences", json={**base, "latitude": 0, "longitude": 0}, headers=h)
    assert r.status_code == 400 and "0,0" in r.json()["detail"]
    r = client.post("/api/geofences", json={**base, "timezone": "Mars/Base"}, headers=h)
    assert r.status_code == 400
    r = client.post("/api/geofences", json={**base, "radius_m": 1500}, headers=h)
    assert r.status_code == 200 and r.json()["warnings"]
    r = client.post("/api/geofences", json=base, headers=h)
    assert r.status_code == 200 and r.json()["warnings"] == [] and r.json()["radius_m"] == 150
    fid = r.json()["id"]
    r = client.patch(f"/api/geofences/{fid}", json={"radius_m": 50}, headers=h)
    assert r.status_code == 400
    r = client.patch(f"/api/geofences/{fid}", json={"radius_m": 200, "name": "Renamed"}, headers=h)
    assert r.status_code == 200 and r.json()["radius_m"] == 200 and r.json()["name"] == "Renamed"


def test_t23_fence_with_history_is_retired_not_deleted(client, db):
    from app.models.geofence import Geofence
    admin = make_user(db, "Admin2", profile="Administrator")
    fence = make_fence(db)
    unused = make_fence(db, "Typo")
    u = make_user(db, "Mona")
    u.office_geofence_id = fence.id
    db.commit()
    client.post("/api/presence/events", headers=auth(u), json={"events": [
        event(fence, "enter", datetime.now(timezone.utc) - timedelta(hours=2))]})
    r = client.delete(f"/api/geofences/{fence.id}", headers=auth(admin))
    assert r.status_code == 200 and r.json() == {**r.json(), "hard_deleted": False, "retired": True}
    db.expire_all()
    assert db.query(Geofence).filter(Geofence.id == fence.id).one().active is False
    assert count_events(db) == 1
    r = client.delete(f"/api/geofences/{unused.id}", headers=auth(admin))
    assert r.json()["hard_deleted"] is True


# ── T-15 / T-16 / T-17 attendance safety (GF-05/06/14) ────────────────────────

def _attendance(db, user, d):
    return db.execute(text("SELECT status, decided_by, finalized FROM attendance_days WHERE user_id=:u AND day=:d"),
                      {"u": user.id, "d": d}).first()


def test_t15_closed_month_late_event_stored_cell_unchanged(client, db):
    from app.models.attendance import AttendanceDay, AttendanceMonth
    fence = make_fence(db)
    u = make_user(db, "Nia")
    u.office_geofence_id = fence.id
    d = recent_weekday(days_back=5)
    db.add(AttendanceMonth(month=d.strftime("%Y-%m"), status="closed",
                           closed_at=datetime.now(timezone.utc) - timedelta(days=1)))
    db.add(AttendanceDay(user_id=u.id, day=d, status="absent", decided_by="derived", finalized=True))
    db.commit()
    e1, e2 = event(fence, "enter", ist(d, "09:00")), event(fence, "exit", ist(d, "18:00"))
    r = client.post("/api/presence/events", headers=auth(u), json={"events": [e1, e2]})
    assert r.status_code == 200 and len(r.json()["accepted"]) == 2
    assert {x["id"] for x in r.json()["late"]} == {e1["id"], e2["id"]}
    assert tuple(_attendance(db, u, d)) == ("absent", "derived", True)          # frozen cell untouched
    admin = make_user(db, "Admin3", profile="Administrator")
    detail = client.get(f"/api/presence/day-detail?user_id={u.id}&day={d}", headers=auth(admin)).json()
    assert detail["month_closed"] is True
    assert all(e["late_evidence"] for e in detail["events"])
    assert any(f["code"] == "late_evidence" for f in detail["flags"])


def test_t16_presence_on_approved_leave_flags_only(client, db):
    from app.models.attendance import AttendanceDay
    from app.models.leave import LeaveRequest, LeaveType
    fence = make_fence(db)
    u = make_user(db, "Omar")
    u.office_geofence_id = fence.id
    d = recent_weekday()
    lt = db.query(LeaveType).filter(LeaveType.kind == "leave").first()
    assert lt is not None, "migrations seed canonical leave types"
    db.add(LeaveRequest(user_id=u.id, leave_type_id=lt.id, start_date=d, end_date=d, total_days=1, status="approved"))
    db.add(AttendanceDay(user_id=u.id, day=d, status="leave_paid" if lt.paid else "leave_unpaid", decided_by="leave"))
    db.commit()
    before = tuple(_attendance(db, u, d))
    client.post("/api/presence/events", headers=auth(u), json={"events": [
        event(fence, "enter", ist(d, "10:00")), event(fence, "exit", ist(d, "16:00"))]})
    assert tuple(_attendance(db, u, d)) == before                              # leave stays authoritative
    admin = make_user(db, "Admin4", profile="Administrator")
    detail = client.get(f"/api/presence/day-detail?user_id={u.id}&day={d}", headers=auth(admin)).json()
    assert any(f["code"] == "presence_on_leave" for f in detail["flags"])
    assert detail["attendance"]["decided_by"] == "leave"


def test_t17_written_update_no_presence_flag(client, db):
    from app.models.attendance import AttendanceDay
    from app.models.project import Project
    from app.models.timesheet import Timesheet, TimesheetEntry
    fence = make_fence(db)
    u = make_user(db, "Priya")
    u.office_geofence_id = fence.id
    d = recent_weekday(days_back=1)
    proj = Project(name="GF proj", code=f"GF{uuid.uuid4().hex[:4]}")
    db.add(proj)
    db.flush()
    monday = d - timedelta(days=d.weekday())
    ts = Timesheet(user_id=u.id, period_start=monday, period_end=monday + timedelta(days=6))
    db.add(ts)
    db.flush()
    db.add(TimesheetEntry(timesheet_id=ts.id, project_id=proj.id, date=d, hours=8, note="Shipped the thing"))
    db.add(AttendanceDay(user_id=u.id, day=d, status="present", decided_by="derived"))
    db.commit()
    # The phone reported the day before AND the day after — so silence on `d` is a question worth asking.
    before, after = d - timedelta(days=1), d + timedelta(days=1)
    now = datetime.now(IST)
    evs = [event(fence, "enter", ist(before, "09:00")), event(fence, "exit", ist(before, "17:00"))]
    if ist(after, "07:00") < now:
        evs.append(event(fence, "enter", ist(after, "07:00")))
    else:  # d is yesterday: "after" is today — report a crossing that already happened
        evs.append(event(fence, "enter", now - timedelta(minutes=1)))
    client.post("/api/presence/events", headers=auth(u), json={"events": evs})
    admin = make_user(db, "Admin5", profile="Administrator")
    detail = client.get(f"/api/presence/day-detail?user_id={u.id}&day={d}", headers=auth(admin)).json()
    assert any(f["code"] == "update_no_presence" for f in detail["flags"])
    assert tuple(_attendance(db, u, d))[:2] == ("present", "derived")          # day stays present


def test_gf18_no_presence_at_all_raises_no_flag(client, db):
    """Permission declined: no events ever → no flags, attendance as today."""
    from app.services.presence import day_flags
    u = make_user(db, "Quinn")
    d = recent_weekday()
    assert day_flags(db, u.id, [d]) == {}


# ── T-24 retention ────────────────────────────────────────────────────────────

def test_t24_retention_purges_events_keeps_days(client, db):
    from app.models.geofence import PresenceDay, PresenceEvent
    from app.services.presence import purge_expired_events
    fence = make_fence(db)
    u = make_user(db, "Ravi")
    old = datetime.now(timezone.utc) - timedelta(days=13 * 31 + 5)
    recent = datetime.now(timezone.utc) - timedelta(days=10)
    db.add_all([
        PresenceEvent(id=str(uuid.uuid4()), user_id=u.id, geofence_id=fence.id, event_type="enter", occurred_at=old),
        PresenceEvent(id=str(uuid.uuid4()), user_id=u.id, geofence_id=fence.id, event_type="enter", occurred_at=recent),
        PresenceDay(user_id=u.id, day=old.date(), geofence_id=fence.id, minutes_inside=480, crossings=2,
                    confidence="high"),
    ])
    db.commit()
    out = purge_expired_events(db)
    assert out["purged_events"] == 1
    db.expire_all()
    assert db.query(PresenceEvent).count() == 1
    assert db.query(PresenceDay).filter(PresenceDay.day == old.date()).count() == 1


def test_gf14_silence_only_flagged_between_reported_days(client, db):
    """One late crossing must not flag every earlier day with an update."""
    from app.services.presence import day_flags
    from app.models.project import Project
    from app.models.timesheet import Timesheet, TimesheetEntry
    fence = make_fence(db)
    u = make_user(db, "Sana")
    u.office_geofence_id = fence.id
    d = recent_weekday(days_back=6)
    proj = Project(name="GF proj2", code=f"GF{uuid.uuid4().hex[:4]}")
    db.add(proj)
    db.flush()
    monday = d - timedelta(days=d.weekday())
    ts = Timesheet(user_id=u.id, period_start=monday, period_end=monday + timedelta(days=6))
    db.add(ts)
    db.flush()
    db.add(TimesheetEntry(timesheet_id=ts.id, project_id=proj.id, date=d, hours=8, note="work"))
    db.commit()
    later = d + timedelta(days=2)
    client.post("/api/presence/events", headers=auth(u), json={"events": [
        event(fence, "enter", ist(later, "09:00")), event(fence, "exit", ist(later, "17:00"))]})
    assert day_flags(db, u.id, [d]) == {}          # first-ever report came AFTER d
