"""Re-attempts: what the new plan must avoid, and one row per candidate on the
list (app.routers.screenings.previously_asked / latest_attempts).

Pure logic. Built 2026-09-11 with the re-invite feature: attempt 2 gets fresh
questions, so the planner is handed everything the candidate could have heard
in attempt 1; and the screener list collapses to the latest attempt so history
lives in the drawer and report, not as extra rows.
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.routers.screenings import latest_attempts, previously_asked  # noqa: E402

T0 = datetime(2026, 9, 11, 9, 0, tzinfo=timezone.utc)


def _bp(*topics):
    return {"topics": [
        {"opening_question": o, "harder_followup": h, "question_bank": list(bank)}
        for o, h, bank in topics
    ]}


def test_asked_turns_come_first_then_the_whole_bank():
    bp = _bp(("Open A", "Hard A", ["A1", "A2"]), ("Open B", "Hard B", ["B1"]))
    out = previously_asked(bp, ["Open A", "A2"])
    assert out[:2] == ["Open A", "A2"], "what was really asked leads"
    assert set(out) == {"Open A", "A2", "Hard A", "A1", "Open B", "Hard B", "B1"}


def test_duplicates_and_blanks_are_dropped():
    bp = _bp(("Open A", "Open A", ["", "  ", "Open A", "A1"]))
    assert previously_asked(bp, ["Open A", "", None]) == ["Open A", "A1"]


def test_no_blueprint_is_fine():
    assert previously_asked(None, ["Q1"]) == ["Q1"]
    assert previously_asked({}, []) == []


def test_malformed_topics_are_skipped():
    bp = {"topics": ["not a dict", None, {"opening_question": "Real"}]}
    assert previously_asked(bp, []) == ["Real"]


def _s(cand, jd, attempt, minutes=0):
    return SimpleNamespace(candidate_id=cand, jd_id=jd, attempt_no=attempt,
                           created_at=T0 + timedelta(minutes=minutes))


def test_list_keeps_only_the_highest_attempt_per_candidate_and_jd():
    a1, a2, other = _s("c1", "j1", 1), _s("c1", "j1", 2, 10), _s("c2", "j1", 1)
    kept = latest_attempts([a2, other, a1])
    assert kept == [a2, other]


def test_same_candidate_different_jd_is_a_separate_row():
    x, y = _s("c1", "j1", 1), _s("c1", "j2", 1)
    assert latest_attempts([x, y]) == [x, y]


def test_no_jd_buckets_separately_from_a_jd():
    x, y = _s("c1", None, 1), _s("c1", "j1", 1)
    assert latest_attempts([x, y]) == [x, y]


def test_equal_attempt_numbers_fall_back_to_newest():
    """Legacy rows can share attempt_no; the newer one wins."""
    old, new = _s("c1", "j1", 1, 0), _s("c1", "j1", 1, 5)
    assert latest_attempts([old, new]) == [new]


def test_input_order_is_preserved_for_survivors():
    rows = [_s("c3", "j1", 1), _s("c1", "j1", 2), _s("c2", "j1", 1), _s("c1", "j1", 1)]
    assert [r.candidate_id for r in latest_attempts(rows)] == ["c3", "c1", "c2"]
