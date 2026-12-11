"""Shared copy helpers for timesheet notification emails (Notification Rails).

Keeps subjects, week labels, and the hours/flag detail rows consistent across
the router (submit/decide/remind) and the scheduled reminder job.
"""
from datetime import date

from app.models.timesheet import Timesheet


EXPECTED_WEEK_HOURS = 40.0


def week_label(d: date) -> str:
    """'week of Aug 17' — human, not ISO."""
    return f"week of {d.strftime('%b')} {d.day}"


def week_link(period_start: date) -> str:
    """Deep link to the exact week on the employee's timesheet page."""
    return f"/admin/timesheets?week={period_start.isoformat()}"


def hours_details(ts: Timesheet) -> list[tuple[str, str]]:
    """Label/value rows for the email body: week range, total, short/over flag."""
    rows: list[tuple[str, str]] = [
        (
            "Week",
            f"{ts.period_start.strftime('%b')} {ts.period_start.day} – "
            f"{ts.period_end.strftime('%b')} {ts.period_end.day}, {ts.period_end.year}",
        ),
        ("Total hours", f"{ts.total_hours:g}"),
    ]
    if ts.total_hours < EXPECTED_WEEK_HOURS - 0.01:
        rows.append(("Flag", f"{EXPECTED_WEEK_HOURS - ts.total_hours:g}h short of the expected {EXPECTED_WEEK_HOURS:g}h"))
    elif ts.total_hours > EXPECTED_WEEK_HOURS + 0.01:
        rows.append(("Flag", f"{ts.total_hours - EXPECTED_WEEK_HOURS:g}h over the expected {EXPECTED_WEEK_HOURS:g}h"))
    return rows
