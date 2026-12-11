"""Magic-link tokens for the AI screener.

Same shape as timesheet_action_tokens: a JWT signed with the app secret and
fenced off from login tokens by a dedicated audience. Two extra rules here:

 - The DB stores only sha256(token) (screening_sessions.invite_token_hash), so
   possession of a DB dump can't be turned into interview access; the raw token
   exists only in the invite email.
 - verify returns the session id, but callers must still load the row and
   check status + expiry against the live record — the JWT proves the link is
   genuine, the row decides whether it is still usable.
"""
import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from jose import JWTError, jwt

from app.config import get_settings

AUDIENCE = "ai-screen"


def make_invite_token(session_id: str, exp: Optional[datetime] = None) -> tuple[str, str]:
    """Returns (token, sha256_hash). Caller stores the hash, emails the token.
    HS256 is deterministic, so re-minting with the SAME `exp` reproduces the
    exact token — that's how a resend can carry the original link instead of
    killing it (the DB only holds the hash, so this is the only way back)."""
    s = get_settings()
    token = jwt.encode(
        {
            "sid": session_id,
            "aud": AUDIENCE,
            "exp": exp or (datetime.now(timezone.utc) + timedelta(days=s.screener_invite_ttl_days)),
        },
        s.jwt_secret_key,
        algorithm=s.jwt_algorithm,
    )
    return token, hash_token(token)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def verify_invite_token(token: str) -> Optional[str]:
    """Returns the session id, or None for invalid/expired/foreign-audience."""
    s = get_settings()
    try:
        payload = jwt.decode(
            token, s.jwt_secret_key, algorithms=[s.jwt_algorithm], audience=AUDIENCE,
        )
    except JWTError:
        return None
    return payload.get("sid")


SHARE_AUDIENCE = "screen-report"


def make_share_token(session_id: str, days: int = 30, *, ttl: Optional[timedelta] = None) -> tuple[str, str]:
    """View-only report link token. Returns (token, sha256_hash). `ttl`
    overrides `days` (the partner API mints 15-minute links)."""
    s = get_settings()
    token = jwt.encode(
        {
            "sid": session_id,
            "aud": SHARE_AUDIENCE,
            "exp": datetime.now(timezone.utc) + (ttl if ttl is not None else timedelta(days=days)),
            # Every mint is a different token even within the same second, so
            # re-minting really does kill the previous link.
            "jti": secrets.token_hex(8),
        },
        s.jwt_secret_key,
        algorithm=s.jwt_algorithm,
    )
    return token, hash_token(token)


def verify_share_token(token: str) -> Optional[str]:
    s = get_settings()
    try:
        payload = jwt.decode(
            token, s.jwt_secret_key, algorithms=[s.jwt_algorithm], audience=SHARE_AUDIENCE,
        )
    except JWTError:
        return None
    return payload.get("sid")
