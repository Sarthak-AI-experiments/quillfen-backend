"""Send-window / working-day scheduling tests (M3). Pure logic, no DB."""
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import send_window as sw  # noqa: E402
from app.services import templates as tmpl  # noqa: E402


IST = ZoneInfo("Asia/Kolkata")


def ist(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi, tzinfo=IST)


# --- is_in_window ------------------------------------------------------------

def test_in_window_tuesday_morning():
    # 2026-06-16 is a Tuesday. 10:00 IST is inside 09:30–11:00.
    assert sw.is_in_window(ist(2026, 6, 16, 10, 0), "Asia/Kolkata")


def test_in_window_tuesday_afternoon():
    assert sw.is_in_window(ist(2026, 6, 16, 14, 30), "Asia/Kolkata")


def test_out_of_window_tuesday_midday_gap():
    # 12:30 falls between the two windows.
    assert not sw.is_in_window(ist(2026, 6, 16, 12, 30), "Asia/Kolkata")


def test_out_of_window_monday():
    # 2026-06-15 is a Monday — never approved.
    assert not sw.is_in_window(ist(2026, 6, 15, 10, 0), "Asia/Kolkata")


def test_out_of_window_friday():
    # 2026-06-19 is a Friday.
    assert not sw.is_in_window(ist(2026, 6, 19, 10, 0), "Asia/Kolkata")


def test_window_respects_contact_timezone():
    # 10:00 US/Eastern on a Tuesday is 19:30 IST — but evaluated in the contact's
    # own tz it's inside the morning window.
    et = datetime(2026, 6, 16, 10, 0, tzinfo=ZoneInfo("America/New_York"))
    assert sw.is_in_window(et, "America/New_York")
    # Same instant judged in IST would be out of window.
    assert not sw.is_in_window(et, "Asia/Kolkata")


# --- next_send_slot ----------------------------------------------------------

def test_next_slot_from_monday_lands_tuesday_0930():
    got = sw.next_send_slot(ist(2026, 6, 15, 16, 0), "Asia/Kolkata")  # Mon 16:00
    local = got.astimezone(IST)
    assert (local.year, local.month, local.day) == (2026, 6, 16)  # Tuesday
    assert (local.hour, local.minute) == (9, 30)


def test_next_slot_from_midday_gap_lands_afternoon_window():
    got = sw.next_send_slot(ist(2026, 6, 16, 12, 30), "Asia/Kolkata")  # Tue gap
    local = got.astimezone(IST)
    assert (local.hour, local.minute) == (14, 0)
    assert local.day == 16


def test_next_slot_already_valid_is_unchanged():
    when = ist(2026, 6, 16, 10, 15)  # Tue inside morning window
    got = sw.next_send_slot(when, "Asia/Kolkata")
    assert got == when.astimezone(timezone.utc)


def test_next_slot_friday_jumps_to_tuesday():
    got = sw.next_send_slot(ist(2026, 6, 19, 9, 0), "Asia/Kolkata")  # Fri
    local = got.astimezone(IST)
    assert local.weekday() == 1  # Tuesday
    assert (local.hour, local.minute) == (9, 30)


def test_schedule_after_days_snaps_to_window():
    # +4 days from Tue 2026-06-16 10:00 = Sat 06-20 -> next slot Tue 06-23 09:30.
    got = sw.schedule_after_days(ist(2026, 6, 16, 10, 0), 4, "Asia/Kolkata")
    local = got.astimezone(IST)
    assert local.weekday() == 1
    assert (local.hour, local.minute) == (9, 30)
    assert local.day == 23


def test_returns_utc():
    got = sw.next_send_slot(ist(2026, 6, 15, 16, 0), "Asia/Kolkata")
    assert got.tzinfo == timezone.utc


# --- template token rendering ------------------------------------------------

def test_render_substitutes_known_tokens():
    ctx = {"first_name": "Ada", "designation": "VP Eng", "account": "Initrode", "opening_line": "Saw your post"}
    out = tmpl.render("Hi {{first_name}} ({{designation}} @ {{account}}) — {{opening_line}}.", ctx)
    assert out == "Hi Ada (VP Eng @ Initrode) — Saw your post."


def test_render_unknown_token_is_empty():
    out = tmpl.render("Hi {{first_name}} {{unknown_token}}", {"first_name": "Ada"})
    assert out == "Hi Ada "


def test_unresolved_tokens_lists_empty_ones():
    ctx = {"first_name": "Ada", "designation": "", "account": "Initrode", "opening_line": ""}
    missing = tmpl.unresolved_tokens(
        "{{first_name}} {{designation}} {{account}} {{opening_line}}", ctx
    )
    assert set(missing) == {"designation", "opening_line"}
    # first_name and account resolved, so not listed.
    assert "first_name" not in missing
