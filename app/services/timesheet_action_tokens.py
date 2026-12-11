"""Signed tokens for one-click timesheet decisions from email.

The token names the timesheet and the approver it was minted for and expires
in 7 days. It authorizes opening the confirmation page; the actual decision
re-checks authorization against the live record, so a token can never approve
on behalf of someone who lost the right in the meantime.
"""
from datetime import datetime, timedelta, timezone
from typing import Optional

from jose import JWTError, jwt

from app.config import get_settings


AUDIENCE = "ts-email-action"
TTL_DAYS = get_settings().external_token_ttl_days  # shared external-token policy


def make_action_token(timesheet_id: str, actor_id: str) -> str:
    s = get_settings()
    return jwt.encode(
        {
            "ts": timesheet_id,
            "act": actor_id,
            "aud": AUDIENCE,
            "exp": datetime.now(timezone.utc) + timedelta(days=TTL_DAYS),
        },
        s.jwt_secret_key,
        algorithm=s.jwt_algorithm,
    )


def verify_action_token(token: str) -> Optional[tuple[str, str]]:
    """Returns (timesheet_id, actor_id) or None for invalid/expired tokens."""
    s = get_settings()
    try:
        payload = jwt.decode(token, s.jwt_secret_key, algorithms=[s.jwt_algorithm], audience=AUDIENCE)
        return str(payload["ts"]), str(payload["act"])
    except (JWTError, KeyError):
        return None
