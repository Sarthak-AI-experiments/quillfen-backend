"""Who hears about AI-screener events (app.services.notification_registry).

Routine status — joined, not joined, invite expired — goes to the recruiter
who scheduled it, not their managers: managers were getting 2–3 emails per
candidate (Yash Rana, 2026-10-05). Outcomes still reach managers."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.notification_registry import REGISTRY  # noqa: E402

MANAGERS = {"line_manager", "secondary_manager"}


@pytest.mark.parametrize("kind", ["ai_screen_started", "ai_screen_no_show", "ai_screen_invite_expired"])
def test_routine_status_is_recruiter_only(kind):
    kd = REGISTRY[kind]
    assert kd.default_parties == ["recruiter"]
    # still switchable back on per kind by an admin
    assert MANAGERS <= set(kd.optional_parties)


@pytest.mark.parametrize("kind", ["ai_screen_report_ready", "ai_screen_reattempt"])
def test_outcomes_still_reach_managers(kind):
    assert MANAGERS <= set(REGISTRY[kind].default_parties)
