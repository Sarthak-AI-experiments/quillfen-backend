"""Forgot password — request, verify and use a reset link.

Needs a local Postgres (same setup as test_presence_api.py: its own database,
migrated to head, skipped when Postgres is unreachable). Emails are read from
the outbox; nothing is sent.
"""
import os
import re
import subprocess
import sys
from datetime import timedelta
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

DOMAIN = "reset-test.example.com"
OLD_PW = "Old-pass-123"
NEW_PW = "New-pass-456"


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
    s.execute(text("DELETE FROM email_outbox WHERE recipient LIKE :d"), {"d": f"%@{DOMAIN}"})
    s.execute(text("DELETE FROM users WHERE lower(email) LIKE :d"), {"d": f"%@{DOMAIN}"})
    s.commit()
    yield s
    s.close()


@pytest.fixture()
def client(Session, db):
    from fastapi.testclient import TestClient
    from app.database import get_db
    from app.main import app
    from app.routers.auth import FORGOT_LIMITER, RESET_LIMITER

    def _get_db():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _get_db
    FORGOT_LIMITER._hits.clear()
    RESET_LIMITER._hits.clear()
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.pop(get_db, None)


def make_user(db, email, active=True):
    from app.auth.password import hash_password
    from app.models.user import User
    u = User(email=email, name="Asha Rao", password_hash=hash_password(OLD_PW), active=active)
    db.add(u)
    db.commit()
    return u


def reset_emails(db, email):
    return db.execute(text(
        "SELECT subject, html_body, text_body FROM email_outbox "
        "WHERE recipient=:e AND kind='password_reset' ORDER BY created_at"), {"e": email}).all()


def token_from(row):
    return re.search(r"/reset-password\?token=([A-Za-z0-9_.\-]+)", row.text_body or row.html_body).group(1)


def login(client, email, pw):
    return client.post("/api/auth/login", json={"email": email, "password": pw}).status_code


def forgot(client, email):
    r = client.post("/api/auth/forgot-password", json={"email": email})
    assert r.status_code == 200
    return r.json()


# ── requesting a link ─────────────────────────────────────────────────────────

def test_request_sends_one_email(client, db):
    make_user(db, f"asha@{DOMAIN}")
    forgot(client, f"Asha@{DOMAIN}")      # any case
    rows = reset_emails(db, f"asha@{DOMAIN}")
    assert len(rows) == 1
    assert rows[0].subject == "Reset your Acme One password"
    assert token_from(rows[0])


def test_same_answer_for_unknown_and_deactivated_accounts(client, db):
    make_user(db, f"known@{DOMAIN}")
    make_user(db, f"left@{DOMAIN}", active=False)
    known = forgot(client, f"known@{DOMAIN}")
    assert forgot(client, f"nobody@{DOMAIN}") == known
    assert forgot(client, f"left@{DOMAIN}") == known
    assert reset_emails(db, f"nobody@{DOMAIN}") == []
    assert reset_emails(db, f"left@{DOMAIN}") == []


def test_per_account_request_limit(client, db):
    make_user(db, f"asha@{DOMAIN}")
    for _ in range(5):
        forgot(client, f"asha@{DOMAIN}")
    assert len(reset_emails(db, f"asha@{DOMAIN}")) == 3


def test_per_ip_limit(client, db):
    for _ in range(10):
        forgot(client, f"nobody@{DOMAIN}")
    r = client.post("/api/auth/forgot-password", json={"email": f"nobody@{DOMAIN}"})
    assert r.status_code == 429


# ── using the link ────────────────────────────────────────────────────────────

def test_full_reset_flow(client, db):
    make_user(db, f"asha@{DOMAIN}")
    session = client.post("/api/auth/login", json={"email": f"asha@{DOMAIN}", "password": OLD_PW}).json()
    forgot(client, f"asha@{DOMAIN}")
    token = token_from(reset_emails(db, f"asha@{DOMAIN}")[0])

    v = client.post("/api/auth/reset-password/verify", json={"token": token})
    assert v.status_code == 200 and v.json()["email"] == f"asha@{DOMAIN}"

    r = client.post("/api/auth/reset-password", json={"token": token, "new_password": NEW_PW})
    assert r.status_code == 200
    assert login(client, f"asha@{DOMAIN}", OLD_PW) == 401
    assert login(client, f"asha@{DOMAIN}", NEW_PW) == 200

    # Signed out everywhere: the session from before the reset can't refresh.
    assert client.post("/api/auth/refresh", json={"refresh_token": session["refresh_token"]}).status_code == 401

    # The link works once.
    again = client.post("/api/auth/reset-password", json={"token": token, "new_password": "Third-pass-789"})
    assert again.status_code == 400
    assert client.post("/api/auth/reset-password/verify", json={"token": token}).status_code == 400


def test_a_completed_reset_voids_every_other_link(client, db):
    make_user(db, f"asha@{DOMAIN}")
    forgot(client, f"asha@{DOMAIN}")
    forgot(client, f"asha@{DOMAIN}")
    first, second = (token_from(r) for r in reset_emails(db, f"asha@{DOMAIN}"))
    assert client.post("/api/auth/reset-password", json={"token": second, "new_password": NEW_PW}).status_code == 200
    assert client.post("/api/auth/reset-password", json={"token": first, "new_password": "Third-pass-789"}).status_code == 400
    assert login(client, f"asha@{DOMAIN}", NEW_PW) == 200


def test_password_changed_another_way_voids_link(client, db):
    from app.auth.password import hash_password
    make_user(db, f"asha@{DOMAIN}")
    forgot(client, f"asha@{DOMAIN}")
    token = token_from(reset_emails(db, f"asha@{DOMAIN}")[0])
    db.execute(text("UPDATE users SET password_hash=:h WHERE email=:e"),
               {"h": hash_password("Changed-elsewhere-1"), "e": f"asha@{DOMAIN}"})
    db.commit()
    assert client.post("/api/auth/reset-password/verify", json={"token": token}).status_code == 400


def test_other_tokens_are_not_reset_links(client, db):
    # A sign-in token is signed with the same key but is not a reset link.
    make_user(db, f"asha@{DOMAIN}")
    tokens = client.post("/api/auth/login", json={"email": f"asha@{DOMAIN}", "password": OLD_PW}).json()
    for t in (tokens["access_token"], tokens["refresh_token"]):
        assert client.post("/api/auth/reset-password", json={"token": t, "new_password": NEW_PW}).status_code == 400
    assert login(client, f"asha@{DOMAIN}", OLD_PW) == 200


def test_expired_link_rejected(client, db):
    make_user(db, f"asha@{DOMAIN}")
    from app.auth.jwt import _encode
    from app.models.user import User
    from app.services import password_reset
    user = db.query(User).filter(User.email == f"asha@{DOMAIN}").one()
    token = _encode({"sub": user.id, "pwd": password_reset._password_fingerprint(user)},
                    timedelta(minutes=-1), password_reset.TOKEN_TYPE)
    r = client.post("/api/auth/reset-password", json={"token": token, "new_password": NEW_PW})
    assert r.status_code == 400 and "expired" in r.json()["detail"]
    assert login(client, f"asha@{DOMAIN}", OLD_PW) == 200


def test_bad_token_and_short_password(client, db):
    make_user(db, f"asha@{DOMAIN}")
    assert client.post("/api/auth/reset-password",
                       json={"token": "made-up", "new_password": NEW_PW}).status_code == 400
    forgot(client, f"asha@{DOMAIN}")
    token = token_from(reset_emails(db, f"asha@{DOMAIN}")[0])
    assert client.post("/api/auth/reset-password",
                       json={"token": token, "new_password": "short"}).status_code == 422
    assert login(client, f"asha@{DOMAIN}", OLD_PW) == 200


def test_deactivated_after_request_cannot_reset(client, db):
    u = make_user(db, f"asha@{DOMAIN}")
    forgot(client, f"asha@{DOMAIN}")
    token = token_from(reset_emails(db, f"asha@{DOMAIN}")[0])
    db.execute(text("UPDATE users SET active=false WHERE id=:i"), {"i": u.id})
    db.commit()
    assert client.post("/api/auth/reset-password",
                       json={"token": token, "new_password": NEW_PW}).status_code == 400
