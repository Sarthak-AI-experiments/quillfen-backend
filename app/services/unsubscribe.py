"""One-click unsubscribe for external recipients.

External mail only (Satish, 2026-08-29): colleagues manage internal
notifications in Settings, where they can turn kinds off individually — an
unsubscribe-everything link would be a worse tool for them.

The link carries an HMAC of the address, so no token table is needed and a
forwarded email can't unsubscribe someone else. Acting on it writes to the
existing email_suppressions list, which the outbox drain already honours —
one suppression mechanism, not two.
"""
import hmac
import hashlib
import base64
from typing import Optional

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.email_suppression import EmailSuppression


def _sign(email: str) -> str:
    secret = (get_settings().jwt_secret_key or "").encode() or b"app-unsub"
    mac = hmac.new(secret, email.strip().lower().encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac[:18]).decode().rstrip("=")


def _api_base() -> str:
    """Where the unsubscribe page is served. The API renders it, so the link
    must point at the API host, not the app — a mail client opens it directly
    with no SPA to route the request."""
    st = get_settings()
    if st.api_public_url:
        return st.api_public_url.rstrip("/")
    fe = (st.frontend_url or "").rstrip("/")
    # Deployed convention: the app is one.<domain>, the api crm-backend.<domain>.
    if "://one." in fe:
        return fe.replace("://one.", "://crm-backend.")
    return fe


def unsubscribe_url(email: Optional[str]) -> Optional[str]:
    """Public link for this address, or None when there's nothing to sign."""
    if not email or "@" not in email:
        return None
    addr = email.strip().lower()
    base = _api_base()
    token = base64.urlsafe_b64encode(addr.encode()).decode().rstrip("=")
    return f"{base}/api/unsubscribe?e={token}&s={_sign(addr)}" if base else None


def decode_token(token: str) -> Optional[str]:
    try:
        pad = "=" * (-len(token) % 4)
        return base64.urlsafe_b64decode(token + pad).decode().strip().lower() or None
    except Exception:
        return None


def verify(email: str, signature: str) -> bool:
    return hmac.compare_digest(_sign(email), signature)


def suppress(db: Session, email: str, detail: str = "one-click unsubscribe") -> bool:
    """Add to the suppression list. Idempotent — a second click is not an error."""
    addr = email.strip().lower()
    existing = db.query(EmailSuppression).filter(EmailSuppression.email == addr).first()
    if existing:
        return False
    db.add(EmailSuppression(email=addr, reason="manual", detail=detail))
    db.commit()
    return True
