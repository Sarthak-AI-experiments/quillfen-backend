"""Replying to a discussion notification posts your reply to the thread.

The purest reply case in the registry. The email's subject is already a
question — "Question on JD-2026-025" — sent to someone's inbox, who today has
to leave that inbox, open the app, find the thread and type. There is no
approve/reject axis here, so there is nothing to misparse: the body IS the
comment.

This calls `create_comment` directly rather than reimplementing it. That
function is an ordinary Python function behind its FastAPI decorator, so
supplying `db` and `current` runs the real production path — entity access
check, the comment row, the JD freshness bump, the activity log, and the
watcher notifications — instead of a parallel copy that would drift from it.

Attachments become Documents on the comment, the same shape the vendor flow
already uses for resumes, because "reply with the CV attached" is the identical
human gesture from an internal user.
"""
import logging
from typing import Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.document import Document
from app.models.user import User
from app.routers.comments import create_comment
from app.schemas.comment import CommentCreate
from app.services import s3 as s3svc
from app.services.inbound_router import register
from app.services.inbound_tokens import context_of
from app.services.vendor_inbound import _attachments

log = logging.getLogger(__name__)

# Attachments we accept on a comment. Deliberately wider than the vendor
# resume list — an internal reply may carry a screenshot of a broken screen or
# a spreadsheet of rates — but still a list, not "anything".
_ALLOWED_EXT = (
    ".pdf", ".doc", ".docx", ".rtf", ".txt",
    ".png", ".jpg", ".jpeg", ".gif",
    ".xls", ".xlsx", ".csv",
)


def _attach(db: Session, comment_id: str, name: str, blob: bytes) -> Optional[str]:
    """Store one attachment against the comment. Returns the document id."""
    try:
        key = s3svc.make_key("comment", comment_id, name)
        s3svc.put_object_bytes(key, blob)
    except Exception:
        log.exception("inbound comment: storing attachment %s failed", name)
        return None
    doc = Document(
        entity_type="comment",
        entity_id=comment_id,
        name=name,
        s3_key=key,
        uploaded_by=None,  # arrived by email, not through an authenticated upload
    )
    db.add(doc)
    db.flush()
    return doc.id


@register("comment")
def handle_comment_reply(db: Session, row, body: str, msg) -> dict:
    """Post the reply body as a comment on the thread it came from."""
    user = db.query(User).filter(User.id == row.actor_id, User.active.is_(True)).first()
    if not user:
        log.info("comment reply from inactive/unknown actor %s", row.actor_id)
        return {"status": "skipped", "reason": "inactive_actor"}

    ctx = context_of(row)
    entity_type = row.entity_type
    entity_id = row.entity_id
    if not entity_type or not entity_id:
        return {"status": "skipped", "reason": "no_entity"}

    # The token proves the message reached us carrying a secret — not that this
    # person still has access. Someone moved off an account since the
    # notification went out must not be able to post to it, so create_comment's
    # own access check is left to do its job and its 404 is honoured.
    current = {"id": user.id, "name": user.name, "email": user.email}
    try:
        created = create_comment(
            entity_type=entity_type,
            entity_id=entity_id,
            data=CommentCreate(
                body=body,
                # Replies are plain notes. Inheriting the original's kind would
                # turn an answer into another "Question", which reads wrong in
                # the thread and in the next notification's subject line.
                kind="note",
                subject_candidate_id=ctx.get("subject_candidate_id"),
            ),
            db=db,
            current=current,
        )
    except HTTPException as e:
        # 404 here means the access check refused — they can no longer see the
        # entity. Deliberately not distinguished from "not found" in the
        # result, for the same reason the endpoint doesn't.
        log.info("comment reply refused (%s) for %s %s", e.status_code, entity_type, entity_id)
        return {"status": "skipped", "reason": f"refused_{e.status_code}"}

    attached = 0
    for name, blob in _attachments(msg, _ALLOWED_EXT):
        if _attach(db, created.id, name, blob):
            attached += 1

    log.info(
        "comment posted by email: user=%s entity=%s/%s attachments=%s",
        user.id, entity_type, entity_id, attached,
    )
    return {
        "status": "filed",
        "purpose": "comment",
        "comment_id": created.id,
        "entity": f"{entity_type}/{entity_id}",
        "attachments": attached,
    }
