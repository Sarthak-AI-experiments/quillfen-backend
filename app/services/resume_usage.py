"""Resume Analyser weekly usage digest — the Usage page, pushed to admins.

Monday morning email: runs, success rate, failures, token spend, and top
users for the last 7 days. Rides the standard notification rails so it's
org-tunable and per-user instant/digest/off like everything else.
"""
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import func as sa_func, text
from sqlalchemy.orm import Session

from app.models.resume import ResumeRun
from app.models.user import User
from app.services.notifications import notify

log = logging.getLogger(__name__)


def send_resume_weekly_usage(db: Session) -> dict:
    now = datetime.now(timezone.utc)
    since = now - timedelta(days=7)

    base = db.query(ResumeRun).filter(ResumeRun.created_at >= since)
    total = base.count()
    if total == 0:
        return {"skipped": "no analyser runs in the last 7 days"}
    failed = base.filter(ResumeRun.status == "failed").count()
    tokens = db.query(sa_func.coalesce(sa_func.sum(ResumeRun.total_tokens), 0)).filter(
        ResumeRun.created_at >= since
    ).scalar() or 0

    top = (
        db.query(User.name, sa_func.count(ResumeRun.id))
        .join(User, User.id == ResumeRun.actor_id)
        .filter(ResumeRun.created_at >= since)
        .group_by(User.name)
        .order_by(sa_func.count(ResumeRun.id).desc())
        .limit(6)
        .all()
    )
    success_pct = round(100 * (total - failed) / total) if total else 100

    # Attach rate: of the week's runs, how many ended up on a requirement.
    # This is the number the resume-first pivot actually turns on — a run
    # that never becomes a submission was a demo, not work.
    from app.models.jd import JDAssignment

    # Succeeded runs on live assignments only: a failed run that somehow
    # carries an assignment would push the numerator past the denominator,
    # and a profile someone removed (soft-deleted) was an attach undone.
    attached = (
        db.query(sa_func.count(sa_func.distinct(JDAssignment.resume_run_id)))
        .join(ResumeRun, ResumeRun.id == JDAssignment.resume_run_id)
        .filter(
            ResumeRun.created_at >= since,
            ResumeRun.status == "succeeded",
            JDAssignment.deleted_at.is_(None),
        )
        .scalar()
    ) or 0
    succeeded = base.filter(ResumeRun.status == "succeeded").count()
    attach_pct = round(100 * attached / succeeded) if succeeded else 0

    body = (
        f"Runs: {total} ({success_pct}% success, {failed} failed)\n"
        f"Attached to a requirement: {attached} ({attach_pct}% of successful runs)\n"
        f"Tokens: {tokens:,}\n\n"
        "Top users:\n" + "\n".join(f"• {name}: {n} runs" for name, n in top)
    )

    admin_ids = [
        r[0] for r in db.execute(text(
            "SELECT u.id FROM users u JOIN profiles p ON p.id = u.profile_id "
            "WHERE p.name = 'Administrator' AND u.active = TRUE"
        )).fetchall()
    ]
    if not admin_ids:
        return {"skipped": "no active admins"}

    sent = notify(
        db, user_ids=admin_ids, actor_id=None,
        kind="resume_weekly_usage",
        title=f"Analyser week: {total} runs, {failed} failed, {tokens:,} tokens",
        body=f"{total} runs, {success_pct}% success.",
        email_body=body,
        also_email=True,
        email_link_path="/admin/resume-analyzer/usage",
        party_targets={"admins": admin_ids},
        email_context={"count": total, "failures": failed, "tokens": f"{tokens:,}",
                       "attached": attached},
        email_dedupe_key=f"resume-weekly:{now.date().isoformat()}",
        bd_copy=False,
    )
    db.commit()
    return {"sent": sent, "runs": total, "failed": failed,
            "attached": attached, "tokens": int(tokens)}
