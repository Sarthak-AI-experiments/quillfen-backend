"""Who hears about a vendor reply, and in what words.

One helper because a vendor reply reaches us two ways — an email the poller
files, or a submission through the portal form — and they must notify the same
people identically. They previously did not: the email path told only whoever
floated the requirement, and the portal path told nobody at all.

Audience (Satish, 2026-08-28): a vendor reply belongs to the CONVERSATION
someone started, not to the requirement. It goes to whoever floated that share
plus their line manager — not the whole team. Team-wide notification is for
requirement-level events: status changes, the morning check, the weekly digest.
A co-recruiter does not need every other recruiter's vendor correspondence.

The exception is an orphaned reply: if nobody floated it, or the floater is
gone, it falls back to the requirement team so the vendor is not left talking
to an empty room.
"""
import logging
from typing import Optional

from sqlalchemy.orm import Session

from app.models.company import Company
from app.models.jd import JobDescription, JDRecruiter
from app.models.user import User
from app.models.vendor_share import JDVendorShare
from app.services.notifications import notify

log = logging.getLogger(__name__)


def _team(db: Session, jd: JobDescription) -> dict:
    """The whole requirement team — the FALLBACK audience, used only when a
    reply has no owner to route to."""
    co = [r.user_id for r in db.query(JDRecruiter).filter(JDRecruiter.jd_id == jd.id).all()]
    return {
        "recruiter": [jd.assigned_to_user_id] if jd.assigned_to_user_id else [],
        "co_recruiters": co,
        "account_manager": [jd.handler_user_id] if jd.handler_user_id else [],
    }


def _managers(db: Session, user_id: str) -> list[str]:
    """Both manager links, since the app models a secondary manager too."""
    row = (
        db.query(User.manager_id, User.secondary_manager_id)
        .filter(User.id == user_id)
        .first()
    )
    if not row:
        return []
    return [m for m in (row[0], row[1]) if m]


def _active(db: Session, ids: list[str]) -> list[str]:
    if not ids:
        return []
    return [
        u.id for u in db.query(User.id)
        .filter(User.id.in_(ids), User.active.is_(True))
        .all()
    ]


def notify_vendor_reply(
    db: Session,
    *,
    share: JDVendorShare,
    jd: JobDescription,
    profiles: int,
    message_text: Optional[str] = None,
) -> int:
    """Tell the requirement team a vendor came back.

    `profiles` splits the two kinds: profiles attached is the outcome everyone
    is waiting for, a bare message is usually a question about rate or role.
    Both interrupt; neither is a digest line. Link-viewed and share-sent
    deliberately notify nobody.
    """
    # The conversation's owner and their manager — NOT the requirement team.
    # "recruiter" is the floater of THIS share, which is deliberately not the
    # same person as jd.assigned_to_user_id.
    if share.sent_by_id:
        parties = {
            "recruiter": [share.sent_by_id],
            "line_manager": _managers(db, share.sent_by_id),
        }
    else:
        # Orphaned reply: nobody owns this thread, so fall back to the team
        # rather than dropping the vendor's message on the floor. The team is
        # folded into "recruiter" on purpose — account_manager and
        # co_recruiters are OPTIONAL parties on these kinds, so leaving them in
        # their own buckets would filter them straight back out and the
        # fallback would silently reach fewer people than intended.
        team = _team(db, jd)
        parties = {"recruiter": list(dict.fromkeys(sum(team.values(), [])))}
        log.info("vendor reply on %s has no sender; falling back to the team", jd.code)

    # Filter EACH party bucket, not just a flat target list: notify() rebuilds
    # user_ids from party_targets, so anything filtered only on the way in is
    # silently reinstated.
    parties = {k: _active(db, v) for k, v in parties.items()}
    targets = list(dict.fromkeys(sum(parties.values(), [])))
    if not targets:
        log.info("vendor reply on %s has no active recipients", jd.code)
        return 0

    vendor_name = (
        db.query(Company.name).filter(Company.id == share.vendor_company_id).scalar()
        or "A vendor"
    )
    contact = share.contact_name or share.contact_email or vendor_name
    client = (
        db.query(Company.name).filter(Company.id == jd.client_company_id).scalar()
        if jd.client_company_id else None
    )

    if profiles:
        kind = "jd_vendor_replied"
        title = (
            f"{vendor_name} sent {profiles} profile{'s' if profiles != 1 else ''} "
            f"on {jd.code}"
        )
    else:
        kind = "jd_vendor_message"
        title = f"{vendor_name} replied on {jd.code} — {jd.title}"

    return notify(
        db, user_ids=targets, actor_id=None,
        kind=kind,
        title=title,
        body=(message_text[:300] if message_text else None),
        entity_type="job_description", entity_id=jd.id,
        also_email=True,
        email_link_path=f"/admin/jds?id={jd.id}",
        email_note=(message_text[:1000] if message_text else None),
        email_note_label=f"What {contact} said",
        party_targets=parties,
        email_context={
            "jd_code": jd.code, "jd_title": jd.title, "client": client or "—",
            "vendor_name": vendor_name, "vendor_contact": contact,
            "profiles": profiles, "actor_name": vendor_name,
        },
        # One row per share per reply — a vendor sending three attachments in
        # one email is one event, not three.
        email_dedupe_key=f"vendor-reply:{share.id}:{profiles}",
        # A vendor asking a question is the one case where the recruiter's
        # answer IS the next action, so make it repliable. A reply is emailed
        # to the vendor and recorded on the share.
        **(
            {
                "reply_hint": "Reply to this email and your answer is sent to the vendor.",
                "reply_purpose": "vendor_message",
                "reply_entity": ("vendor_share", share.id),
            }
            if kind == "jd_vendor_message" else {}
        ),
    )
