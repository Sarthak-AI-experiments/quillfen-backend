"""One-click leave approvals from email — no login required.

Mirrors routers/timesheet_email_actions.py, which established the rules this
follows:

  - GET renders a confirmation page; the decision only ever executes on POST.
    Mail scanners prefetch links, so a GET must never change state.
  - The signed token opens the page; authorization is re-checked against the
    LIVE record on POST, so a token cannot decide for someone who has since
    lost the right.
  - Reject is deliberately NOT offered here. Rejecting leave is user-visible,
    emotionally loaded, and only reversible by an admin — that belongs in the
    app, where the approver sees the full context and the balance.

This exists instead of approve-by-email-reply. Leave authorization is
genuinely rich — L1-vs-L2 step, the symmetric secondary-manager rule, admin
override, and a self-approval guard — and a reply parser would have to re-run
all of it faithfully from free text. Here it is re-run by calling the same
checks the API endpoint uses, which cannot drift.
"""
import logging
from html import escape

from fastapi import APIRouter, Depends, Form, Query
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.leave import LeaveRequest
from app.models.user import User
from app.services.leave import apply_decision
from app.services.leave_action_tokens import verify_action_token
from app.services.notifications import notify


router = APIRouter(prefix="/leaves/email-action", tags=["Leave"])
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


def _authorized(db: Session, actor_id: str, r: LeaveRequest) -> bool:
    """The same rule routers/leave_requests.decide enforces, re-run live.

    Kept in step with that endpoint on purpose: assigned approver for the
    CURRENT step, or either manager at L1 (the symmetric two-manager rule), or
    an admin. The self-approval guard is separate and applied by the caller.
    """
    actor = db.query(User).filter(User.id == actor_id, User.active.is_(True)).first()
    if not actor:
        return False
    from app.auth.permissions import has_permission

    is_admin = bool(getattr(actor, "is_admin", False)) or has_permission(
        db, actor_id, "leaves", "edit", "all"
    )
    expected = r.l1_approver_id
    if actor_id == expected or is_admin:
        return True
    if r.current_step == "l1":
        applicant = db.query(User).filter(User.id == r.user_id).first()
        if applicant and actor_id in (applicant.manager_id, applicant.secondary_manager_id):
            return True
    return False


def _load(db: Session, token: str):
    """Common validation. Returns ((request, actor_id, applicant), None) or
    (None, error_page)."""
    data = verify_action_token(token)
    if not data:
        return None, _page(
            "Link expired",
            "<p><b>This link is invalid or has expired.</b></p>"
            "<p>Open Acme and approve the request from your queue instead.</p>",
            400,
        )
    req_id, actor_id, step = data
    r = (
        db.query(LeaveRequest)
        .filter(LeaveRequest.id == req_id, LeaveRequest.deleted_at.is_(None))
        .first()
    )
    if r is None:
        return None, _page("Not found", "<p><b>This request no longer exists.</b></p>", 404)
    # The step the link was minted for must still be the live step. Leave is a
    # two-stage chain, so an L1 email sitting in an inbox must not decide L2.
    if r.current_step != step:
        return None, _page(
            "Already moved on",
            f"<p><b>This request has moved past the {escape(step.upper())} step.</b></p>"
            "<p>Open Acme if you still need to act on it.</p>",
        )
    if not _authorized(db, actor_id, r):
        return None, _page(
            "Not authorized",
            "<p><b>You're no longer an approver for this request.</b></p>", 403,
        )
    if r.user_id == actor_id:
        # Belt and braces: the API guards this too, but a link should never
        # render an approve button on your own request.
        return None, _page(
            "Not allowed",
            "<p><b>You can't approve your own leave request.</b></p>", 403,
        )
    applicant = db.query(User).filter(User.id == r.user_id).first()
    return (r, actor_id, applicant), None


def _summary_html(r: LeaveRequest, applicant) -> str:
    name = escape(applicant.name if applicant else "Employee")
    dates = escape(f"{r.start_date} → {r.end_date}")
    days = escape(str(r.total_days or ""))
    reason = escape((r.note or "").strip())
    rows = (
        f"<tr><td style='padding:4px 12px 4px 0;color:#5b6b70;'>Dates</td><td>{dates}</td></tr>"
        f"<tr><td style='padding:4px 12px 4px 0;color:#5b6b70;'>Days</td><td>{days}</td></tr>"
    )
    if reason:
        rows += f"<tr><td style='padding:4px 12px 4px 0;color:#5b6b70;vertical-align:top;'>Note</td><td>{reason}</td></tr>"
    return (
        f"<p><b>{name}</b> requested leave.</p>"
        f"<table style='font-size:14px;margin:12px 0;'>{rows}</table>"
    )


@router.get("", response_class=HTMLResponse)
def confirm_page(token: str = Query(...), db: Session = Depends(get_db)):
    """Render the confirmation. Never mutates — mail scanners prefetch GETs."""
    loaded, err = _load(db, token)
    if err:
        return err
    r, actor_id, applicant = loaded
    if r.status != "pending":
        return _page("Already decided", f"<p><b>This request is already {escape(r.status)}.</b></p>")

    return _page(
        "Approve leave",
        _summary_html(r, applicant)
        + f"""
<form method="post" style="margin-top:8px;">
  <input type="hidden" name="token" value="{escape(token)}">
  <input type="hidden" name="action" value="approve">
  <p style="margin:0 0 8px;color:#5b6b70;">Add a note (optional)</p>
  <textarea name="note" rows="3" style="width:100%;box-sizing:border-box;border:1px solid #d6e0e0;border-radius:6px;padding:8px;font-family:inherit;font-size:14px;"></textarea>
  <button type="submit" style="margin-top:12px;background:#0d7377;color:#fff;border:0;border-radius:6px;padding:10px 18px;font-size:14px;cursor:pointer;">Approve</button>
</form>
<p style="margin-top:16px;color:#5b6b70;font-size:13px;">
  To reject or ask a question, open the request in Acme — that keeps the
  conversation with {escape(applicant.name if applicant else "the employee")} in one place.
</p>""",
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
    r, actor_id, applicant = loaded
    if r.status != "pending":
        return _page("Already decided", f"<p><b>This request is already {escape(r.status)}.</b></p>")
    if action != "approve":
        # Reject is not offered from email, by design.
        return _page("Invalid action", "<p><b>Unknown action.</b></p>", 400)

    try:
        r = apply_decision(db, r, actor_id, "approve", note.strip() or None, {})
    except ValueError as e:
        return _page("Could not approve", f"<p><b>{escape(str(e))}</b></p>", 400)

    actor = db.query(User).filter(User.id == actor_id).first()
    actor_name = actor.name if actor else "Your manager"

    # Single-step approvals: a decision is final — tell the applicant.
    notify(
        db, user_ids=[r.user_id], actor_id=actor_id,
        kind="leave_approved",
        title="Your leave was approved",
        body=note.strip() or None,
        entity_type="leave_request", entity_id=r.id,
        also_email=True, email_link_path="/admin/attendance",
        email_context={"actor_name": actor_name},
    )
    db.commit()
    log.info("leave approved from email: request=%s actor=%s", r.id, actor_id)
    return _page(
        "Approved",
        f"<p><b>Approved.</b></p><p>{escape(applicant.name if applicant else 'The employee')} has been notified.</p>",
    )
