"""Candidates are told how to join before they join: laptop/PC, Chrome, mic
check passing — in the invite email and in the notice they accept. A phone
mic that the browser captured as pure silence (field report, 2026-11-16) is why."""
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.routers.screenings import _invite_email_content  # noqa: E402
from app.routers.screening_public import (  # noqa: E402
    CONSENT_TEXT, CONSENT_TEXT_VERSION, PRACTICE_CONSENT_TEXT, PRACTICE_CONSENT_TEXT_VERSION, consent_for,
)


def _mail(practice):
    return _invite_email_content(role_title="X", first_name="A", minutes=30, scheduled_at=None,
                                 link="https://example.invalid/x", ttl_days=7, unsubscribe=None,
                                 practice=practice)


def test_invite_tells_them_to_join_from_a_laptop_in_chrome_and_pass_the_mic_check():
    for practice in (True, False):
        _, html, text = _mail(practice)
        for part in (html, text):
            assert "laptop or desktop" in part
            assert "Google Chrome" in part
            assert "Working" in part and "before you press Join" in part
            assert "allow the camera and microphone" in part


def test_practice_invite_says_the_other_side_picks_up_first():
    _, _, text = _mail(True)
    assert "They pick up first" in text
    assert "recruiter" not in text


def test_practice_sessions_get_the_coaching_notice_not_the_hiring_one():
    practice = SimpleNamespace(blueprint={"mode": "practice"})
    screening = SimpleNamespace(blueprint={"mode": "screening"})
    legacy = SimpleNamespace(blueprint=None)
    assert consent_for(practice) == (PRACTICE_CONSENT_TEXT, PRACTICE_CONSENT_TEXT_VERSION)
    assert consent_for(screening) == (CONSENT_TEXT, CONSENT_TEXT_VERSION)
    assert consent_for(legacy) == (CONSENT_TEXT, CONSENT_TEXT_VERSION)
    assert "hiring" not in PRACTICE_CONSENT_TEXT and "coach" in PRACTICE_CONSENT_TEXT
    assert PRACTICE_CONSENT_TEXT_VERSION != CONSENT_TEXT_VERSION
