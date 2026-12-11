"""Partner API (/api/v1) — pure parts: key minting, the window rule, caller
validation, the report shape and the derived status. The DB paths are covered
by the smoke run documented in the PR."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.auth.api_keys import KEY_PREFIX, hash_key, make_api_key  # noqa: E402
from app.routers.api_v1 import CallerIn, WindowIn, _clean_caller, _report, _status, _window  # noqa: E402
from app.services.screening_tokens import make_share_token  # noqa: E402

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)


def test_api_key_is_prefixed_hashed_and_shown_as_a_prefix():
    raw, h, prefix = make_api_key()
    assert raw.startswith(KEY_PREFIX) and len(raw) > 40
    assert h == hash_key(raw) and len(h) == 64
    assert prefix.startswith(KEY_PREFIX) and prefix.endswith("…") and raw.startswith(prefix[:-1])
    assert make_api_key()[0] != raw


def test_share_tokens_differ_on_every_mint():
    a, ha = make_share_token("s1", ttl=timedelta(minutes=15))
    b, hb = make_share_token("s1", ttl=timedelta(minutes=15))
    assert a != b and ha != hb


def test_window_defaults_to_seven_days_and_rejects_the_past():
    start, end = _window(None, NOW)
    assert start is None and end == NOW + timedelta(days=7)
    with pytest.raises(HTTPException) as e:
        _window(WindowIn(to=NOW - timedelta(hours=1)), NOW)
    assert e.value.status_code == 400
    with pytest.raises(HTTPException):
        _window(WindowIn(**{"from": NOW + timedelta(days=2), "to": NOW + timedelta(days=1)}), NOW)


def test_window_start_in_the_past_means_any_time():
    start, end = _window(WindowIn(**{"from": NOW - timedelta(hours=3)}), NOW)
    assert start is None and end == NOW + timedelta(days=7)
    start, end = _window(WindowIn(**{"from": NOW + timedelta(days=1)}), NOW)
    assert start == NOW + timedelta(days=1) and end == start + timedelta(days=7)


def test_caller_needs_a_phone_or_an_email_and_a_real_number():
    f = _clean_caller(CallerIn(external_id=" LEJC-1 ", name="  Asha   Verma ", phone="+91 98765 43210", organisation="Pune  centre"))
    assert f == {"external_id": "LEJC-1", "full_name": "Asha Verma", "phone": "+91 98765 43210",
                 "phone_norm": "9876543210", "email": None, "organisation": "Pune centre"}
    with pytest.raises(HTTPException) as e:
        _clean_caller(CallerIn(name="Asha Verma"))
    assert "phone or an email" in e.value.detail
    with pytest.raises(HTTPException):
        _clean_caller(CallerIn(name="Asha Verma", phone="12345"))
    with pytest.raises(HTTPException):
        _clean_caller(CallerIn(name="Asha Verma", email="not-an-email"))
    assert _clean_caller(CallerIn(name="Asha Verma", email="A@B.co"))["email"] == "a@b.co"


def _sess(**over):
    base = dict(status="completed", report=None, overall_score=None, summary=None, blueprint={"language": "Hindi"},
                invite_expires_at=None)
    base.update(over)
    return SimpleNamespace(**base)


def test_report_is_absent_until_finished_and_then_shaped_for_a_partner():
    assert _report(_sess(status="invited", report={"mode": "practice"})) is None
    assert _report(_sess(status="completed", report=None)) is None
    rep = {"mode": "practice", "strengths": ["warm"], "generated_at": "x",
           "coaching": {"readiness": "practise_more", "verdict": {"status": "retry", "major": 2, "fail": 0, "minor": 0, "rule": "r"},
                        "top_fixes": ["a", "b"], "facts_covered": 2, "facts_total": 4, "pitch_points": [{"key": "k"}],
                        "objections": [{"key": "o", "raised": True}], "objections_raised": 1, "objections_handled": 0,
                        "asks": [], "asks_made": 0, "asks_total": 0, "closing": {"polite": True}, "red_flags": [{"severity": "major"}],
                        "rounds": [], "category_scores": [], "unsupported_claims": []},
           "communication": {"assessment": {"score": 6, "level": "ok", "summary": "s", "flags": ["x"]}}}
    out = _report(_sess(report=rep, overall_score=5.9, summary="Good start"))
    assert out["score"] == 5.9 and out["readiness"] == "practise_more" and out["verdict"]["status"] == "retry"
    assert out["facts"] == {"covered": 2, "total": 4, "items": [{"key": "k"}]}
    assert out["objections"]["raised"] == 1 and out["objections"]["items"][0]["key"] == "o"
    assert out["communication"] == {"score": 6, "level": "ok", "summary": "s"}   # no raw flags
    assert out["language"] == "Hindi" and out["strengths"] == ["warm"] and out["summary"] == "Good start"


def test_status_reports_expired_for_an_unopened_invite_past_its_window():
    assert _status(_sess(status="invited", invite_expires_at=datetime.now(timezone.utc) - timedelta(minutes=1))) == "expired"
    assert _status(_sess(status="invited", invite_expires_at=datetime.now(timezone.utc) + timedelta(days=1))) == "invited"
    assert _status(_sess(status="in_progress", invite_expires_at=datetime.now(timezone.utc) - timedelta(days=1))) == "in_progress"


def test_a_partner_account_key_that_is_not_an_address_is_no_email_when_there_is_a_phone():
    # SaJaG's phone-only accounts are keyed by their number and sent it as the email
    f = _clean_caller(CallerIn(external_id="+919876543210", name="Astha Jain", phone="+919876543210", email="+919876543210"))
    assert f["email"] is None and f["phone_norm"] and f["external_id"] == "+919876543210"
    f = _clean_caller(CallerIn(name="Astha Jain", phone="+919876543210", email="Astha@Example.com"))
    assert f["email"] == "astha@example.com"
