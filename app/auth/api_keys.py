"""Bearer API keys for the partner API (/api/v1).

    Authorization: Bearer bk_live_<43 url-safe chars>

The DB holds sha256(key) only (api_keys.key_hash); the key exists in the
partner's secret store and nowhere else. `require_scope("sessions:write")` is
the FastAPI dependency: it resolves the key, refuses revoked or expired ones,
checks the scope and rate-limits per key (in-process bucket, same approach as
the public screener routes). Nothing here touches user logins — a key never
maps onto a user and never passes the permissions matrix.
"""
import hashlib
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.api_key import ApiKey, SCOPES

KEY_PREFIX = "bk_live_"
RATE_LIMIT = (600, 60)       # requests per key per minute
_BUCKETS: dict[str, list] = {}


def make_api_key() -> tuple[str, str, str]:
    """(key, sha256 hash, display prefix). The key is shown once."""
    key = KEY_PREFIX + secrets.token_urlsafe(32)
    return key, hash_key(key), key[: len(KEY_PREFIX) + 6] + "…"


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _aware(d: Optional[datetime]) -> Optional[datetime]:
    return d.replace(tzinfo=timezone.utc) if d is not None and d.tzinfo is None else d


def _rate_limit(key_id: str) -> None:
    limit, window = RATE_LIMIT
    now = time.monotonic()
    hits = [t for t in _BUCKETS.get(key_id, []) if now - t < window]
    if len(hits) >= limit:
        raise HTTPException(429, "Rate limit exceeded — at most 600 requests a minute per key")
    hits.append(now)
    _BUCKETS[key_id] = hits
    if len(_BUCKETS) > 1000:
        _BUCKETS.clear()


def resolve_key(request: Request, db: Session) -> ApiKey:
    auth = request.headers.get("authorization") or ""
    scheme, _, raw = auth.partition(" ")
    raw = raw.strip()
    if scheme.lower() != "bearer" or not raw.startswith(KEY_PREFIX):
        raise HTTPException(401, "Send the API key as 'Authorization: Bearer bk_live_…'",
                            headers={"WWW-Authenticate": "Bearer"})
    key = db.query(ApiKey).filter(ApiKey.key_hash == hash_key(raw)).first()
    if not key or key.revoked_at:
        raise HTTPException(401, "Unknown or revoked API key", headers={"WWW-Authenticate": "Bearer"})
    exp = _aware(key.expires_at)
    now = datetime.now(timezone.utc)
    if exp and exp < now:
        raise HTTPException(401, "This API key has expired", headers={"WWW-Authenticate": "Bearer"})
    _rate_limit(key.id)
    # One write per key per 5 minutes, not per request — the admin list only
    # needs "used recently".
    last = _aware(key.last_used_at)
    if last is None or now - last > timedelta(minutes=5):
        key.last_used_at = now
        db.commit()
    return key


def require_scope(scope: str):
    if scope not in SCOPES:
        raise ValueError(f"unknown scope {scope}")

    def _dep(request: Request, db: Session = Depends(get_db)) -> ApiKey:
        key = resolve_key(request, db)
        if scope not in (key.scopes or []):
            raise HTTPException(403, f"This key lacks the '{scope}' scope")
        return key
    return _dep
