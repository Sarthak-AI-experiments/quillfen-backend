"""The candidate invite prints the slot in IST (app.routers.screenings.format_slot_ist)."""
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.routers.screenings import _invite_email_content, format_slot_ist  # noqa: E402


def test_utc_slot_renders_in_ist():
    # the recruiter picked 13:00 IST; the web sent it as 07:30Z
    assert format_slot_ist(datetime(2026, 9, 23, 7, 30, tzinfo=timezone.utc)) == "Wednesday, 23 September 2026 at 1:00 PM IST"


def test_naive_slot_is_treated_as_utc():
    assert format_slot_ist(datetime(2026, 9, 23, 7, 30)) == "Wednesday, 23 September 2026 at 1:00 PM IST"


def test_date_rolls_over_across_midnight_ist():
    # 20:00Z Tuesday is 01:30 IST Wednesday
    assert format_slot_ist(datetime(2026, 9, 22, 20, 0, tzinfo=timezone.utc)).startswith("Wednesday, 23 September 2026 at 1:30 AM")


def test_preview_and_send_share_the_ist_slot():
    _, html, text = _invite_email_content(
        role_title="AI Scientist", first_name="Sri", minutes=20,
        scheduled_at=datetime(2026, 9, 23, 7, 30, tzinfo=timezone.utc),
        link="https://example.invalid/x", ttl_days=7, unsubscribe=None)
    assert "1:00 PM IST" in text and "1:00 PM IST" in html
    assert "UTC" not in text
