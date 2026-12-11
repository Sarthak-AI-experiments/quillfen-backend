"""Rotation briefing for a fresh Nova Sonic stream (app.routers.screening_live).

Pure logic against a stub DB — no Postgres. Regression for prod session
cde16db6 (2026-09-04): each fresh stream saw only the last 8 exchanges, decided
topic 1 was untouched, and re-asked the whole SQL Fundamentals bank 35 minutes
later while 24 bank items had never been asked.
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.routers.screening_live import _ASKED_BUDGET, _asked_list, _resume_context  # noqa: E402


class _FakeDB:
    """Just enough of a Session for _resume_context: one turn list, one session."""

    def __init__(self, turns, sess):
        self._turns, self._sess = turns, sess

    def query(self, *_):
        return self

    def filter_by(self, **_):
        return self

    def order_by(self, *_):
        return self

    def all(self):
        return self._turns

    def get(self, *_):
        return self._sess


def _turn(seq, q, a="a perfectly ordinary answer of a dozen words or so here"):
    return SimpleNamespace(seq=seq, question_text=q, answer_text=a)


EARLY = [
    "Understood. Describe the use of the WHERE clause in a SQL query.",
    "Understood. How does the ORDER BY clause affect the output of a query?",
    "Understood. Can you give an example of when you would use the GROUP BY clause?",
    "Understood. How does the HAVING clause differ from the WHERE clause?",
    "Understood. What is the purpose of the LIMIT clause in SQL?",
]


def _session_like_cde16db6():
    """~90 turns: 5 SQL-fundamentals questions early, then 80+ others, with the
    acknowledgments and nudges Sonic emits as their own bursts."""
    turns = [_turn(1, "Hello, I am your interviewer. Tell me about your current role in one sentence?"),
             _turn(2, "Thanks. Which areas of this role would you say you're strongest in?")]
    seq = 3
    for q in EARLY:
        turns.append(_turn(seq, q)); seq += 1
    for i in range(80):
        turns.append(_turn(seq, f"Noted. How would you approach topic number {i} in a production pipeline?")); seq += 1
    turns.append(_turn(seq, "Noted.")); seq += 1
    turns.append(_turn(seq, "Go on.", a=None)); seq += 1
    sess = SimpleNamespace(started_at=datetime.now(timezone.utc) - timedelta(minutes=33),
                           max_duration_min=45)
    return _FakeDB(turns, sess)


# --- the asked-list must reach back to the start of the interview -----------

@pytest.mark.parametrize("level", [0, 1])
def test_early_questions_survive_rotation(level):
    out = _resume_context(_session_like_cde16db6(), "sid", "LINK RE-ESTABLISHED.", level)
    assert "ALREADY ASKED" in out
    for q in EARLY:
        assert q[:60] in out, f"rotation briefing forgot: {q}"


def test_level_two_stays_transcript_free():
    out = _resume_context(_session_like_cde16db6(), "sid", "LINK RE-ESTABLISHED.", 2)
    assert "ALREADY ASKED" not in out
    assert "YOU asked" not in out
    assert "exchanges have already happened" in out


def test_level_zero_still_quotes_recent_exchanges():
    out = _resume_context(_session_like_cde16db6(), "sid", "X", 0)
    assert "YOU asked: Noted. How would you approach topic number 79" in out
    assert "CANDIDATE answered:" in out


def test_elapsed_line_and_anti_repeat_rule_present():
    out = _resume_context(_session_like_cde16db6(), "sid", "X", 0)
    assert "Elapsed: 33 of 45 minutes." in out
    assert "never ask it again in any wording" in out
    assert "repeating a question is worse than finishing early" in out


# --- _asked_list hygiene -------------------------------------------------------

def test_acknowledgments_and_nudges_are_not_questions():
    turns = [_turn(1, "Noted."), _turn(2, "Go on."), _turn(3, "Please finish that thought."),
             _turn(4, "That seems incomplete. Please finish that thought."),
             _turn(5, "Describe the use of the WHERE clause in a SQL query."),   # imperative, no "?"
             _turn(6, "How does the HAVING clause differ from the WHERE clause?")]
    out = _asked_list(turns)
    assert out.count("\n- ") + 1 == 2
    assert "HAVING" in out and "WHERE clause in a SQL query" in out
    assert "finish that thought" not in out


def test_asked_list_respects_budget_and_says_what_it_dropped():
    turns = [_turn(i, f"Question number {i}: " + "x" * 150 + "?") for i in range(1, 400)]
    out = _asked_list(turns)
    assert len(out) <= _ASKED_BUDGET + 60
    assert "earlier questions" in out
    assert "Question number 399" in out          # newest kept verbatim
    assert "Question number 1:" not in out        # oldest dropped


def test_empty_transcript_gives_empty_briefing():
    assert _resume_context(_FakeDB([], None), "sid", "X", 0) == ""
