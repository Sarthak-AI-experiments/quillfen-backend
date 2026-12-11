"""Minting and redeeming the tokens that make an email address actionable.

Generalises the vendor reply token (app/services/vendor_reply_tokens.py), which
proved the shape in production: a short opaque token, sha256 at rest, carried in
the recipient address. This adds the two things a second caller needs — a
`purpose` so one mailbox can serve many actions, and an `actor_id` so an
internal reply can assert an identity rather than only naming a record.

The vendor tokens are deliberately NOT migrated onto this table. They are live,
they work, and rewriting a working auth path to share code is the kind of change
that breaks quietly. New purposes land here; `jd-` keeps its own table.
"""
import hashlib
import json
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.inbound_token import InboundToken

log = logging.getLogger(__name__)

# Same alphabet as the vendor tokens: no l/o/0/1, which are misread when a
# human retypes an address from a phone screen.
_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"
_LENGTH = 14  # ~70 bits — not guessable, still short enough to read aloud

REPLY_DOMAIN = get_settings().inbound_reply_domain

# purpose -> address prefix. The prefix is how the router dispatches before it
# touches the database, so an unknown prefix costs nothing.
PREFIXES: dict[str, str] = {
    "timesheet_note": "note",
    "comment": "cmt",
    "vendor_message": "vmsg",
    "agreement": "sign",
}

# Purposes where a second reply must not act twice. A timesheet note is not
# single-use (people send a correction); a one-shot action would be.
SINGLE_USE: frozenset[str] = frozenset()


def hash_token(token: str) -> str:
    # Lowercased first: mail systems do not reliably preserve local-part case,
    # so a token that round-trips through a forward can come back changed.
    return hashlib.sha256(token.strip().lower().encode()).hexdigest()


def mint(
    db: Session,
    *,
    purpose: str,
    entity_type: str,
    entity_id: str,
    actor_id: Optional[str] = None,
    context: Optional[dict] = None,
    ttl_days: Optional[int] = None,
) -> str:
    """Create a token and return the full reply address to put in Reply-To."""
    if purpose not in PREFIXES:
        raise ValueError(f"Unknown inbound purpose: {purpose}")
    token = "".join(secrets.choice(_ALPHABET) for _ in range(_LENGTH))
    ttl = ttl_days if ttl_days is not None else get_settings().external_token_ttl_days
    db.add(
        InboundToken(
            purpose=purpose,
            token_hash=hash_token(token),
            entity_type=entity_type,
            entity_id=entity_id,
            actor_id=actor_id,
            context=json.dumps(context) if context else None,
            expires_at=datetime.now(timezone.utc) + timedelta(days=ttl),
        )
    )
    return f"{PREFIXES[purpose]}-{token}@{REPLY_DOMAIN}"


def redeem(db: Session, purpose: str, token: str) -> Optional[InboundToken]:
    """Look up a usable token, or None.

    Fails closed on every ambiguity: unknown token, wrong purpose, expired, or
    already used when the purpose is single-use. Callers get None and should
    treat it exactly like mail addressed to nobody — never as "act anyway".
    """
    row = (
        db.query(InboundToken)
        .filter(
            InboundToken.token_hash == hash_token(token),
            InboundToken.purpose == purpose,
        )
        .first()
    )
    if not row:
        return None
    # A missing expiry is treated as expired, not as "never expires" — the
    # same fail-closed rule the vendor tokens use.
    if row.expires_at is None or row.expires_at <= datetime.now(timezone.utc):
        log.info("inbound token expired: purpose=%s", purpose)
        return None
    if purpose in SINGLE_USE and row.used_at is not None:
        log.info("inbound token already used: purpose=%s", purpose)
        return None
    return row


def mark_used(db: Session, row: InboundToken) -> None:
    row.used_at = datetime.now(timezone.utc)


def context_of(row: InboundToken) -> dict:
    if not row.context:
        return {}
    try:
        return json.loads(row.context)
    except Exception:
        log.warning("inbound token %s has unparseable context", row.id)
        return {}
