"""Dispatch an inbound email to whatever its recipient address names.

Each reply type registers a handler against its purpose. The poller calls
`handle()`; if no registered prefix matches the address, it returns None and the
caller falls through to the vendor path, which owns the `jd-` prefix and its own
token table.

Adding a reply type is therefore: define the purpose in inbound_tokens.PREFIXES,
write a handler, register it. No edit to the poller, no new SES rule — the
receipt rule already accepts the whole reply subdomain.

Handlers get a redeemed token row (entity, actor, context) and the trimmed reply
text. They must re-check the actor's authority against the live record: the
token proves the message reached us with a secret, not that the sender still has
the right to act.
"""
import email
import logging
import re
from typing import Callable, Optional

from email.message import Message
from sqlalchemy.orm import Session

from app.services import inbound_tokens as tok
from app.services.vendor_inbound import (
    _body_text, _decode, _flagged, has_any_attachment as _has_any_attachment,
)

log = logging.getLogger(__name__)

# purpose -> handler(db, token_row, body_text, msg) -> dict
_HANDLERS: dict[str, Callable] = {}


def register(purpose: str):
    """Decorator: bind a handler to a purpose."""
    def _wrap(fn: Callable) -> Callable:
        _HANDLERS[purpose] = fn
        return fn
    return _wrap


def _find_prefixed_token(msg: Message) -> Optional[tuple[str, str]]:
    """(purpose, token) from any recipient header, or None.

    Scans every recipient header for the same reason the vendor path does:
    people reply-all, forward, and cc colleagues, so the address that carries
    the token is not reliably in To:.
    """
    by_prefix = {v: k for k, v in tok.PREFIXES.items()}
    pattern = re.compile(
        r"\b(" + "|".join(re.escape(p) for p in by_prefix) + r")-([a-z0-9]{6,32})@",
        re.I,
    )
    for header in ("To", "Delivered-To", "X-Original-To", "Cc", "X-Forwarded-To"):
        for raw in msg.get_all(header, []):
            m = pattern.search(_decode(raw))
            if m:
                return by_prefix[m.group(1).lower()], m.group(2).lower()
    return None


def _load_handlers() -> None:
    """Import the modules whose @register decorators populate _HANDLERS.

    Done lazily and once: importing them at module scope would create a cycle
    (a handler imports this module for the decorator). Without this the
    registry is empty at runtime and every reply silently routes to nothing.
    """
    if _HANDLERS:
        return
    from app.services import inbound_timesheet  # noqa: F401
    from app.services import inbound_comment  # noqa: F401
    from app.services import inbound_vendor_reply  # noqa: F401
    from app.services import agreement_send  # noqa: F401


def handle(db: Session, raw: bytes, s3_key: str) -> Optional[dict]:
    """Returns a result dict if this message belonged to a registered purpose,
    or None to let the caller try the vendor path."""
    if not tok.PREFIXES:
        return None
    _load_handlers()
    msg = email.message_from_bytes(raw)

    found = _find_prefixed_token(msg)
    if not found:
        return None
    purpose, token = found

    # Same gate as the vendor path: SES already scanned this, so a FAIL verdict
    # means we never act on it.
    flagged = _flagged(msg)
    if flagged:
        log.warning("inbound %s rejected by %s: s3_key=%s", purpose, flagged, s3_key)
        return {"status": "rejected", "reason": flagged, "purpose": purpose}

    row = tok.redeem(db, purpose, token)
    if not row:
        # Expired, unknown, or already spent. Deliberately indistinguishable in
        # the return value — an outsider probing addresses learns nothing.
        return {"status": "no_token", "purpose": purpose, "s3_key": s3_key}

    handler = _HANDLERS.get(purpose)
    if not handler:
        log.error("no handler registered for inbound purpose %s", purpose)
        return {"status": "skipped", "purpose": purpose}

    body = _body_text(msg)
    if not body and not _has_any_attachment(msg):
        # An empty reply is usually an auto-responder or a bare forward — but
        # only when it carries nothing. Replying with a signed document and no
        # typed text is how most people return paperwork, and dropping those
        # threw the attachment away without looking at it (Satish, 2026-08-29).
        return {"status": "skipped", "purpose": purpose, "reason": "empty_body"}

    result = handler(db, row, body, msg)
    if purpose in tok.SINGLE_USE:
        tok.mark_used(db, row)
    db.commit()
    return result
