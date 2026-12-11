"""One live screening per candidate + JD (app.routers.screenings.classify_blocker).

Pure logic. Regression for 2026-09-08: the credential outage left in_progress
sessions with zero turns, and every re-invite 409'd with an anonymous
"a live screening already exists".
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.routers.screenings import STALE_UNSTARTED_MIN, classify_blocker  # noqa: E402

NOW = datetime(2026, 9, 8, 12, 0, tzinfo=timezone.utc)


def _sess(status, idle_min=0, coding=None):
    return SimpleNamespace(status=status, updated_at=NOW - timedelta(minutes=idle_min), coding=coding)


def test_zero_turn_lobby_idle_past_threshold_is_superseded():
    action, why = classify_blocker(_sess("in_progress", idle_min=STALE_UNSTARTED_MIN + 1), turns=0, now=NOW)
    assert action == "supersede"
    assert "lobby" in why


def test_zero_turn_but_recent_is_still_live_not_superseded():
    # the candidate may be in the lobby right now
    action, _ = classify_blocker(_sess("in_progress", idle_min=2), turns=0, now=NOW)
    assert action == "block"


def test_parked_with_answers_blocks_and_says_how_many():
    action, why = classify_blocker(_sess("in_progress", idle_min=600), turns=7, now=NOW)
    assert action == "block"
    assert "7 answers" in why and "score it or cancel it" in why


def test_live_interview_blocks():
    action, why = classify_blocker(_sess("in_progress", idle_min=1), turns=12, now=NOW)
    assert (action, why) == ("block", "is in the interview right now")


def test_open_coding_exercise_counts_as_live_even_when_idle():
    coding = {"challenges": [{"started_at": (NOW - timedelta(minutes=40)).isoformat(), "submitted_at": None}]}
    action, why = classify_blocker(_sess("in_progress", idle_min=40, coding=coding), turns=0, now=NOW)
    assert action == "block" and "right now" in why


@pytest.mark.parametrize("status,word", [("invited", "pending invite"), ("draft", "draft")])
def test_pending_invite_or_draft_blocks_with_next_step(status, word):
    action, why = classify_blocker(_sess(status, idle_min=5000), turns=0, now=NOW)
    assert action == "block" and word in why and "cancel it first" in why


def test_naive_updated_at_is_treated_as_utc():
    s = SimpleNamespace(status="in_progress", updated_at=(NOW - timedelta(hours=5)).replace(tzinfo=None), coding=None)
    assert classify_blocker(s, turns=0, now=NOW)[0] == "supersede"
