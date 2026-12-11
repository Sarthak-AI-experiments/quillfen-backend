"""Encrypted-at-rest storage for personally-identifying numbers (Aadhaar, PAN).

Wraps services.encryption (Fernet) with two additions specific to identity
numbers:

  1. **Format validation** before encrypt. Aadhaar is 12 digits, PAN is the
     5-letter / 4-digit / 1-letter format. Reject obviously-malformed values
     early so we never store junk we can't validate later.

  2. **Masked rendering** for display. UI shows the last 4 of Aadhaar
     ("XXXX-XXXX-1234") and the last 4 of PAN ("ABCDE1234F" → "XXXXX1234F")
     unless the caller has the dedicated `users:identity:read` permission.
     Decrypt happens only at the un-masking site.

Why not BYTEA: Fernet outputs base64-urlsafe text. Storing as TEXT keeps the
migration trivial (alembic add_column with String) and reads round-trip
cleanly without extra encoding.

Compliance angle: India's DPDP Act 2023 treats Aadhaar + PAN as sensitive
personal data. Encryption-at-rest + access-controlled decryption is the
baseline. This module is the choke point.
"""
from __future__ import annotations

import re
from typing import Optional

from app.services.encryption import decrypt as _decrypt, encrypt as _encrypt


_AADHAAR_RE = re.compile(r"^\d{12}$")
# Standard PAN: 5 uppercase letters, 4 digits, 1 uppercase letter.
# 4th letter is the "type code" (P=individual, F=firm, C=company, etc) but
# we don't enforce that — too restrictive for HR who may onboard partners.
_PAN_RE = re.compile(r"^[A-Z]{5}\d{4}[A-Z]$")


class IdentityFormatError(ValueError):
    """Raised when an aadhaar/PAN value doesn't match the expected format."""


def _strip(s: Optional[str]) -> Optional[str]:
    """Normalise input. Removes whitespace, hyphens, and spaces. Returns
    None for falsy input so 'clear this field' values pass through."""
    if s is None:
        return None
    cleaned = re.sub(r"[\s\-]", "", s).upper()
    return cleaned or None


def encrypt_aadhaar(raw: Optional[str]) -> Optional[str]:
    """Validate + encrypt a 12-digit Aadhaar number. None passes through."""
    cleaned = _strip(raw)
    if cleaned is None:
        return None
    if not _AADHAAR_RE.match(cleaned):
        raise IdentityFormatError("Aadhaar must be exactly 12 digits")
    return _encrypt(cleaned)


def encrypt_pan(raw: Optional[str]) -> Optional[str]:
    """Validate + encrypt a PAN. None passes through."""
    cleaned = _strip(raw)
    if cleaned is None:
        return None
    if not _PAN_RE.match(cleaned):
        raise IdentityFormatError(
            "PAN must be 5 letters + 4 digits + 1 letter (e.g. ABCDE1234F)"
        )
    return _encrypt(cleaned)


def decrypt_identity(ciphertext: Optional[str]) -> Optional[str]:
    """Decrypt a previously-encrypted aadhaar or PAN value."""
    if not ciphertext:
        return None
    return _decrypt(ciphertext)


def mask_aadhaar(plain: Optional[str]) -> Optional[str]:
    """Mask all but the last 4 digits. 'XXXX-XXXX-1234'."""
    if not plain or len(plain) != 12:
        return None
    return f"XXXX-XXXX-{plain[-4:]}"


def mask_pan(plain: Optional[str]) -> Optional[str]:
    """Mask all but the last 4 chars. 'XXXXXX234F'."""
    if not plain or len(plain) != 10:
        return None
    return f"XXXXXX{plain[-4:]}"


def render_aadhaar(ciphertext: Optional[str], *, unmask: bool) -> Optional[str]:
    """Decrypt + (optionally) mask. Returns None for falsy input.

    `unmask=True` is the privileged caller (audit-logged at the endpoint).
    """
    if not ciphertext:
        return None
    plain = _decrypt(ciphertext)
    return plain if unmask else mask_aadhaar(plain)


def render_pan(ciphertext: Optional[str], *, unmask: bool) -> Optional[str]:
    if not ciphertext:
        return None
    plain = _decrypt(ciphertext)
    return plain if unmask else mask_pan(plain)
