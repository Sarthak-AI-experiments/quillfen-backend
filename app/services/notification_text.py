"""Human-facing text for notifications.

Every slug or timestamp that reaches a person goes through here, so the bell
and the email say "In review" and "Thu, Aug 27 · 10:00–11:00 IST" rather than
"in_review" and "2026-08-27T10:00:00+05:30".
"""
from datetime import date, datetime, timezone
from typing import Optional, Union
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

DateLike = Union[date, datetime, str, None]


def status_label(slug: Optional[str]) -> str:
    """'in_review' → 'In review'. Safe on None/empty."""
    if not slug:
        return ""
    s = str(slug).replace("_", " ").strip()
    return s[:1].upper() + s[1:]


def person(name: Optional[str], fallback: str = "Someone") -> str:
    return (name or "").strip() or fallback


def _to_date(d: DateLike) -> Optional[date]:
    if d is None or d == "":
        return None
    if isinstance(d, datetime):
        return d.astimezone(IST).date() if d.tzinfo else d.date()
    if isinstance(d, date):
        return d
    try:
        return date.fromisoformat(str(d)[:10])
    except ValueError:
        return None


def fmt_date(d: DateLike, *, weekday: bool = True) -> str:
    """'Thu, Aug 27' — year appended only when it isn't the current year."""
    dd = _to_date(d)
    if not dd:
        return ""
    fmt = "%a, %b %-d" if weekday else "%b %-d"
    out = dd.strftime(fmt)
    if dd.year != date.today().year:
        out += f", {dd.year}"
    return out


def fmt_date_range(start: DateLike, end: DateLike) -> str:
    """'Thu, Aug 27' for one day; 'Aug 27 → Aug 29' for a span."""
    a, b = _to_date(start), _to_date(end)
    if not a:
        return fmt_date(b)
    if not b or a == b:
        return fmt_date(a)
    return f"{fmt_date(a, weekday=False)} → {fmt_date(b, weekday=False)}"


def days_label(n: Union[int, float, None]) -> str:
    """1 → '1 day', 0.5 → '½ day', 2.5 → '2.5 days'."""
    if n is None:
        return ""
    if float(n) == 0.5:
        return "½ day"
    val = int(n) if float(n).is_integer() else n
    return f"{val} day{'' if val == 1 else 's'}"


def fmt_time_range(start: Optional[datetime], end: Optional[datetime]) -> str:
    """'Thu, Aug 27 · 10:00–11:00 IST' (or across days: 'Aug 27 10:00 → Aug 28 09:00 IST')."""
    if not start:
        return ""
    s = start.astimezone(IST) if start.tzinfo else start.replace(tzinfo=timezone.utc).astimezone(IST)
    if not end:
        return f"{fmt_date(s)} · {s:%H:%M} IST"
    e = end.astimezone(IST) if end.tzinfo else end.replace(tzinfo=timezone.utc).astimezone(IST)
    if s.date() == e.date():
        return f"{fmt_date(s)} · {s:%H:%M}–{e:%H:%M} IST"
    return f"{fmt_date(s, weekday=False)} {s:%H:%M} → {fmt_date(e, weekday=False)} {e:%H:%M} IST"


def excerpt(text: Optional[str], n: int = 200) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"
