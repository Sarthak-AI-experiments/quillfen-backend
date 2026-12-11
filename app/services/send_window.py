"""Send-window + working-day scheduling (M3).

Sequence tasks are scheduled only on Tue–Thu, within 09:30–11:00 or
14:00–15:30, in the CONTACT's timezone. This module is pure (no DB) so the
date math is unit-testable in isolation.

Two responsibilities:
  - next_send_slot(after, tz): given a moment, return the next valid slot
    (>= after + the requested delay) that lands in an approved window on an
    approved weekday, expressed as a timezone-aware UTC datetime.
  - is_in_window(when, tz): is a given moment inside an approved window/day?
    Used by the send-window GUARD to decide whether an override_reason is
    required.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

# Approved weekdays: Tue(1), Wed(2), Thu(3) — Monday is 0 in Python.
APPROVED_WEEKDAYS = {1, 2, 3}

# Approved intra-day windows (local time), as (start, end) pairs.
WINDOWS = (
    (time(9, 30), time(11, 0)),
    (time(14, 0), time(15, 30)),
)

DEFAULT_TZ = "Asia/Kolkata"


def _zone(tz: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(tz or DEFAULT_TZ)
    except Exception:
        return ZoneInfo(DEFAULT_TZ)


def is_in_window(when: datetime, tz: str | None) -> bool:
    """True if `when` (any tz-aware datetime) falls on Tue–Thu inside an approved
    window, evaluated in the contact's timezone."""
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    local = when.astimezone(_zone(tz))
    if local.weekday() not in APPROVED_WEEKDAYS:
        return False
    t = local.time()
    return any(start <= t <= end for start, end in WINDOWS)


def next_send_slot(after: datetime, tz: str | None) -> datetime:
    """Return the earliest approved slot at or after `after`, in UTC.

    If `after` already lands inside an approved window, it is returned as-is
    (normalised to UTC). Otherwise we advance to the start of the next approved
    window — later the same day, or the next approved weekday.
    """
    if after.tzinfo is None:
        after = after.replace(tzinfo=timezone.utc)
    zone = _zone(tz)
    local = after.astimezone(zone)

    # Already valid? keep it.
    if is_in_window(local, tz):
        return local.astimezone(timezone.utc)

    # Search forward up to 14 days (covers any weekend/holiday gap).
    for day_offset in range(0, 14):
        day = (local + timedelta(days=day_offset)).date()
        wd = datetime(day.year, day.month, day.day, tzinfo=zone).weekday()
        if wd not in APPROVED_WEEKDAYS:
            continue
        for start, _end in WINDOWS:
            candidate = datetime.combine(day, start, tzinfo=zone)
            if candidate >= local:
                return candidate.astimezone(timezone.utc)
    # Fallback (should never hit within 14 days): push to next Tuesday 09:30.
    return (local + timedelta(days=7)).astimezone(timezone.utc)


def schedule_after_days(from_dt: datetime, delay_days: int, tz: str | None) -> datetime:
    """Add `delay_days` calendar days to `from_dt`, then snap to the next valid
    send slot in the contact's timezone. Returns UTC."""
    if from_dt.tzinfo is None:
        from_dt = from_dt.replace(tzinfo=timezone.utc)
    target = from_dt + timedelta(days=delay_days)
    return next_send_slot(target, tz)
