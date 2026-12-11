"""One-click timesheet decisions from email — no login required.

GET renders a small confirmation page; the decision only ever executes on the
explicit POST. That split matters: mail scanners prefetch GET links, so a
GET must never change state. The signed token opens the page; authorization
is re-checked against the live record on POST. Reject is deliberately not
offered here — destructive decisions belong in the app.
"""
import logging
from html import escape

from fastapi import APIRouter, Depends, Form, Query
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models.timesheet import Timesheet
from app.models.user import User
from app.services.notifications import notify
from app.services.timesheet import decide
from app.services.timesheet_action_tokens import verify_action_token
from app.services.timesheet_emails import hours_details, week_label, week_link


router = APIRouter(prefix="/timesheets/email-action", tags=["Timesheets"])
log = logging.getLogger(__name__)


def _page(title: str, inner: str, status_code: int = 200) -> HTMLResponse:
    html = f"""<!doctype html><html><head>
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{escape(title)}</title>
</head><body style="margin:0;background:#f2f5f5;font-family:Arial,Helvetica,sans-serif;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center" style="padding:40px 12px;">
<table role="presentation" width="480" cellpadding="0" cellspacing="0" style="width:480px;max-width:96%;background:#ffffff;border:1px solid #e0e8e8;border-radius:10px;overflow:hidden;">
<tr><td style="background:#0d7377;color:#ffffff;font-weight:bold;padding:12px 24px;font-size:15px;">Acme One</td></tr>
<tr><td style="padding:24px;color:#16232a;font-size:14px;line-height:1.6;">{inner}</td></tr>
</table></td></tr></table></body></html>"""
    return HTMLResponse(html, status_code=status_code)


def _load(db: Session, token: str):
    """Common validation. Returns (ts, actor, employee) or an error page."""
    data = verify_action_token(token)
    if not data:
        return None, _page("Link expired", "<p><b>This link is invalid or has expired.</b></p><p>Open Acme and review the timesheet from the team queue instead.</p>", 400)
    ts_id, actor_id = data
    ts = db.query(Timesheet).filter(Timesheet.id == ts_id, Timesheet.deleted_at.is_(None)).first()
    if ts is None:
        return None, _page("Not found", "<p><b>This timesheet no longer exists.</b></p>", 404)
    from app.routers.timesheets import _is_authorized_ts_approver
    if not _is_authorized_ts_approver(db, actor_id, ts):
        return None, _page("Not authorized", "<p><b>You're no longer an approver for this timesheet.</b></p>", 403)
    employee = db.query(User).filter(User.id == ts.user_id).first()
    return (ts, actor_id, employee), None


def _summary_html(ts: Timesheet, employee) -> str:
    name = escape(employee.name if employee else "Employee")
    rows = "".join(
        f'<tr><td style="padding:3px 14px 3px 0;color:#7c8b92;font-size:12px;text-transform:uppercase;white-space:nowrap;">{escape(label)}</td>'
        f'<td style="padding:3px 0;font-weight:bold;">{escape(value)}</td></tr>'
        for label, value in [("Employee", name)] + hours_details(ts)
    )
    return f'<table role="presentation" cellpadding="0" cellspacing="0" style="margin:6px 0 16px;border-collapse:collapse;">{rows}</table>'


def _days_html(db, ts: Timesheet) -> str:
    """The actual week — every day's notes and hours — so approving from the
    email IS a review, not a blind click (review-first, Satish 2026-08-30)."""
    from app.models.timesheet import TimesheetEntry
    entries = (
        db.query(TimesheetEntry)
        .filter(TimesheetEntry.timesheet_id == ts.id)
        .order_by(TimesheetEntry.date)
        .all()
    )
    if not entries:
        return '<p style="color:#9a6200;font-size:13px;"><b>No entries at all this week.</b></p>'
    by_day: dict = {}
    for e in entries:
        by_day.setdefault(e.date, []).append(e)
    rows = []
    for d in sorted(by_day):
        cells = by_day[d]
        total = sum(float(e.hours or 0) for e in cells)
        notes = "<br>".join(
            escape((e.note or "").strip())[:400] or "<i style='color:#b0a89a'>no note</i>"
            for e in cells
        )
        rows.append(
            f'<tr><td style="padding:6px 12px 6px 0;color:#7c8b92;font-size:12px;white-space:nowrap;vertical-align:top;">{d.strftime("%a %b %-d")}</td>'
            f'<td style="padding:6px 12px 6px 0;font-size:12px;white-space:nowrap;vertical-align:top;text-align:right;"><b>{total:g}h</b></td>'
            f'<td style="padding:6px 0;font-size:13px;line-height:1.5;">{notes}</td></tr>'
        )
    return ('<p style="margin:14px 0 4px;font-size:12px;color:#7c8b92;text-transform:uppercase;letter-spacing:.06em;"><b>The week, day by day</b></p>'
            f'<table role="presentation" cellpadding="0" cellspacing="0" style="border-collapse:collapse;margin-bottom:12px;">{"".join(rows)}</table>')


@router.get("", response_class=HTMLResponse)
def confirm_page(token: str = Query(...), db: Session = Depends(get_db)):
    loaded, err = _load(db, token)
    if err:
        return err
    ts, _actor_id, employee = loaded
    if ts.status != "submitted":
        return _page(
            "Already decided",
            f"<p><b>This timesheet is already {escape(ts.status)}.</b></p>"
            f'<p><a href="{escape(get_settings().frontend_url)}/admin/timesheets/team" style="color:#0d7377;">Open the review queue</a></p>',
        )
    return _page(
        "Review timesheet",
        f"<p style='margin:0 0 6px;font-size:16px;'><b>{escape((employee.name if employee else 'Employee'))}'s timesheet — {escape(week_label(ts.period_start))}</b></p>"
        + _summary_html(ts, employee)
        + _days_html(db, ts)
        + f"""
<form method="post">
  <input type="hidden" name="token" value="{escape(token)}">
  <textarea name="note" rows="3" placeholder="Note (required when returning for changes)"
    style="width:100%;box-sizing:border-box;border:1px solid #dbe3e5;border-radius:7px;padding:8px 10px;font-family:inherit;font-size:13px;"></textarea>
  <div style="margin-top:14px;">
    <button type="submit" name="action" value="approve"
      style="background:#0d7377;color:#fff;border:0;border-radius:7px;padding:10px 22px;font-size:14px;font-weight:bold;cursor:pointer;">Approve</button>
    <button type="submit" name="action" value="return"
      style="background:#fff;color:#9a6200;border:1px solid #d9a441;border-radius:7px;padding:10px 22px;font-size:14px;font-weight:bold;cursor:pointer;margin-left:8px;">Return for changes</button>
  </div>
</form>
<p style="margin-top:16px;font-size:12px;color:#7c8b92;">Rejecting is only available inside Acme.</p>""",
    )


@router.post("", response_class=HTMLResponse)
def do_action(
    token: str = Form(...),
    action: str = Form(...),
    note: str = Form(default=""),
    db: Session = Depends(get_db),
):
    loaded, err = _load(db, token)
    if err:
        return err
    ts, actor_id, employee = loaded
    settings = get_settings()
    if ts.status != "submitted":
        return _page("Already decided", f"<p><b>This timesheet is already {escape(ts.status)}.</b></p>")
    if action not in ("approve", "return"):
        return _page("Invalid action", "<p><b>Unknown action.</b></p>", 400)
    note = note.strip()
    if action == "return" and not note:
        return _page(
            "Note required",
            "<p><b>A note is required when returning a timesheet</b> — the employee sees it next to their grid.</p>"
            "<p>Go back and add a short reason.</p>", 400,
        )
    try:
        ts = decide(db, ts, actor_id, action, note or None)
    except ValueError as e:
        return _page("Could not decide", f"<p><b>{escape(str(e))}</b></p>", 400)

    actor = db.query(User).filter(User.id == actor_id).first()
    notify(
        db, user_ids=[ts.user_id], actor_id=actor_id,
        kind=f"timesheet_{ts.status}",
        title=f"Timesheet {ts.status} — {week_label(ts.period_start)}",
        body=note or None,
        entity_type="timesheet", entity_id=ts.id,
        payload={"period_start": ts.period_start.isoformat()},
        also_email=True,
        party_targets={"employee": [ts.user_id]},
        email_context={
            "actor_name": actor.name if actor else "Your manager",
            "manager_note": note,
            "week": week_label(ts.period_start),
            "total_hours": f"{ts.total_hours:g}",
        },
        email_details=hours_details(ts),
        email_note=note or None,
        email_note_label="From your manager",
        email_link_path=week_link(ts.period_start),
    )
    verb = "Approved" if ts.status == "approved" else "Returned for changes"
    log.info("email-action %s ts=%s actor=%s", action, ts.id, actor_id)
    return _page(
        verb,
        f"<p style='font-size:16px;'><b>✓ {verb}</b> — {escape((employee.name if employee else 'the employee'))} has been notified.</p>"
        f'<p><a href="{escape(settings.frontend_url)}/admin/timesheets/team" style="color:#0d7377;">Open the review queue</a></p>',
    )
