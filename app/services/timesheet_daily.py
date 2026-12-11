"""Daily-first timesheets: the evening nudge and the Google Chat bridge.

- send_daily_update_nudges: weekday-evening (IST) reminder to anyone whose
  *today* has no note-bearing entry yet. Notes are the required act; hours
  are optional — so "updated" means "wrote at least one note today".
- send_daily_updates_to_chat: transitional bridge. Posts each person's
  note-bearing entries for today into the existing Google Chat space via an
  incoming webhook, in the numbered format the team already uses. No-op
  until GOOGLE_CHAT_WEBHOOK_URL is configured; turn it off by clearing it.
"""
import json
import logging
from datetime import date, datetime, timedelta, timezone
from urllib.request import Request, urlopen

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.project import Project, ProjectMember
from app.models.timesheet import Timesheet, TimesheetEntry
from app.models.user import User
from app.services.notifications import notify


log = logging.getLogger(__name__)


def _ist_today() -> date:
    return (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).date()


def _noted_user_ids(db: Session, day: date) -> set[str]:
    rows = (
        db.query(Timesheet.user_id)
        .join(TimesheetEntry, TimesheetEntry.timesheet_id == Timesheet.id)
        .filter(
            Timesheet.deleted_at.is_(None),
            TimesheetEntry.date == day,
            TimesheetEntry.note.isnot(None),
            TimesheetEntry.note != "",
        )
        .distinct()
        .all()
    )
    return {r[0] for r in rows}


def send_daily_update_nudges(db: Session, only_user_ids: list[str] | None = None) -> dict:
    """Population: active users on active projects (the timesheet-filling
    crowd). Anyone with no note today gets one gentle nudge. Pass
    only_user_ids to nudge a subset on demand (manager's "Nudge now") —
    the per-day dedupe key still prevents double emails."""
    today = _ist_today()
    member_ids = [
        r[0] for r in (
            db.query(ProjectMember.user_id)
            .join(Project, ProjectMember.project_id == Project.id)
            .filter(Project.status == "active", Project.deleted_at.is_(None))
            .distinct()
            .all()
        )
    ]
    if not member_ids:
        return {"nudged": 0, "scanned": 0}
    users = db.query(User).filter(User.id.in_(member_ids), User.active.is_(True)).all()
    noted = _noted_user_ids(db, today)
    targets = [u.id for u in users if u.id not in noted]
    if only_user_ids is not None:
        allowed = set(only_user_ids)
        targets = [t for t in targets if t in allowed]

    sent = 0
    if targets:
        day_label = f"{today.strftime('%A')} ({today.strftime('%b')} {today.day})"
        sent = notify(
            db, user_ids=targets, actor_id=None,
            kind="timesheet_daily_nudge",
            title=f"What did you work on today? — {day_label}",
            body="Today's update is still empty — a couple of lines is enough.",
            payload={"date": today.isoformat()},
            also_email=True,
            # Reply-to-file: the body of a reply becomes the note. The token is
            # minted per recipient, so it writes against the right person and
            # the right day even if they answer tomorrow morning.
            reply_hint="Reply to this email and what you write becomes today's update.",
            reply_purpose="timesheet_note",
            reply_entity=("timesheet_day", today.isoformat()),
            reply_context={"day": today.isoformat()},
            party_targets={"employee": targets},
            email_context={"day": day_label},
            email_link_path=f"/admin/timesheets?date={today.isoformat()}",
            email_dedupe_key=f"ts-daily-nudge:{today.isoformat()}",
            in_app_dedupe_window_hours=20,
            bd_copy=False,
        )
    return {"nudged": sent, "scanned": len(users), "already_updated": len(noted)}


def send_daily_updates_to_chat(db: Session) -> dict:
    """Post today's updates to the team's Google Chat space — the familiar
    numbered format, one message per person — so nobody loses the feed while
    the habit moves into the app."""
    settings = get_settings()
    url = (settings.google_chat_webhook_url or "").strip()
    if not url:
        return {"skipped": "GOOGLE_CHAT_WEBHOOK_URL unset"}

    today = _ist_today()
    rows = (
        db.query(TimesheetEntry, Timesheet.user_id, User.name, Project.name)
        .join(Timesheet, TimesheetEntry.timesheet_id == Timesheet.id)
        .join(User, User.id == Timesheet.user_id)
        .join(Project, Project.id == TimesheetEntry.project_id)
        .filter(
            Timesheet.deleted_at.is_(None),
            TimesheetEntry.date == today,
            TimesheetEntry.note.isnot(None),
            TimesheetEntry.note != "",
        )
        .order_by(User.name)
        .all()
    )
    by_user: dict[str, list] = {}
    names: dict[str, str] = {}
    for entry, uid, uname, pname in rows:
        by_user.setdefault(uid, []).append((pname, entry))
        names[uid] = uname

    posted = 0
    for uid, items in by_user.items():
        lines = [f"*Work update — {names[uid]}* · {today.strftime('%d %b %Y')}"]
        n = 1
        for pname, entry in items:
            hours = f" ({entry.hours:g}h)" if entry.hours else ""
            for line in (entry.note or "").splitlines():
                line = line.strip().lstrip("0123456789.)- ").strip()
                if not line:
                    continue
                lines.append(f"{n}. {line} — _{pname}_{hours}")
                hours = ""  # hours tag once per entry
                n += 1
        try:
            req = Request(url, data=json.dumps({"text": "\n".join(lines)}).encode(),
                          headers={"Content-Type": "application/json; charset=UTF-8"})
            urlopen(req, timeout=15)
            posted += 1
        except Exception as e:
            log.warning("chat bridge post failed user=%s err=%s", names.get(uid), e)
    return {"posted": posted, "people_with_updates": len(by_user)}
