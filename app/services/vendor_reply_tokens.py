"""Reply-address tokens for requirements floated to vendors.

Same guarantees as screening_tokens, reached differently. A screener invite is
a link, so it can carry a JWT. This token lives inside an email *local part* —
`jd-{token}@reply.example.com` — which must stay short and must avoid
the dots and slashes a JWT is full of. So:

  - the token is a short opaque random string, not a JWT;
  - only sha256(token) is stored, so a database dump can't be turned into a
    working reply address;
  - expiry lives on the row (`reply_expires_at`) rather than inside the token,
    because the token itself carries no claims.

Callers must check BOTH: the hash identifies the share, the row decides whether
it is still allowed to act.
"""
import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from app.config import get_settings

# Email local parts are case-insensitive in practice and get mangled by some
# clients, so the alphabet is lowercase alphanumerics only — no case carried,
# nothing a mail system will rewrite.
_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"  # no l/o/0/1 — misread when typed
_LENGTH = 14  # ~70 bits: not guessable, still short enough to read aloud


def make_reply_token() -> tuple[str, str, datetime]:
    """Returns (token, sha256_hash, expires_at).

    Store the hash and the expiry; put the raw token in the reply address.
    """
    token = "".join(secrets.choice(_ALPHABET) for _ in range(_LENGTH))
    ttl = get_settings().vendor_reply_ttl_days
    return token, hash_token(token), datetime.now(timezone.utc) + timedelta(days=ttl)


def hash_token(token: str) -> str:
    """Lowercased before hashing — mail systems do not preserve case in the
    local part, so the same address must always hash the same way."""
    return hashlib.sha256(token.strip().lower().encode()).hexdigest()


def is_expired(expires_at: datetime | None) -> bool:
    """No expiry set (rows created before 0082) counts as expired: fail closed
    rather than granting an unbounded credential by omission."""
    if expires_at is None:
        return True
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) >= expires_at
