"""Signed tokens for one-click leave decisions from email.

Mirrors services/timesheet_action_tokens.py deliberately, including its
audience separation: a timesheet token must never open a leave page, so the
audience differs and jwt.decode rejects the mismatch.

The token names the request, the approver it was minted for, AND the step it
was minted at. That last part matters here and not for timesheets: leave has a
two-stage L1 → L2 chain, so a link mailed to the L1 approver must not still
work once the request has moved to L2 — otherwise a stale email in an inbox
decides a step it was never sent for.

As with timesheets, the token only authorizes OPENING the page. The decision
re-checks authorization against the live record, so a token cannot decide on
behalf of someone who lost the right in the meantime.
"""
from datetime import datetime, timedelta, timezone
from typing import Optional

from jose import JWTError, jwt

from app.config import get_settings


AUDIENCE = "leave-email-action"
TTL_DAYS = get_settings().external_token_ttl_days  # shared external-token policy


def make_action_token(request_id: str, actor_id: str, step: str) -> str:
    s = get_settings()
    return jwt.encode(
        {
            "lr": request_id,
            "act": actor_id,
            "stp": step,
            "aud": AUDIENCE,
            "exp": datetime.now(timezone.utc) + timedelta(days=TTL_DAYS),
        },
        s.jwt_secret_key,
        algorithm=s.jwt_algorithm,
    )


def verify_action_token(token: str) -> Optional[tuple[str, str, str]]:
    """Returns (request_id, actor_id, step) or None for invalid/expired tokens."""
    s = get_settings()
    try:
        payload = jwt.decode(
            token, s.jwt_secret_key, algorithms=[s.jwt_algorithm], audience=AUDIENCE
        )
        return str(payload["lr"]), str(payload["act"]), str(payload["stp"])
    except (JWTError, KeyError):
        return None
