"""Magic-link tokens for the candidate's offer page (accept / decline).

Same construction as screening_tokens: a JWT with its own audience, the DB
keeps only sha256(token). HS256 is deterministic, so re-minting with the
stored `exp` reproduces the same link for a resend or a reminder.
"""
import hashlib
from datetime import datetime
from typing import Optional

from jose import JWTError, jwt

from app.config import get_settings

AUDIENCE = "offer-accept"


def make_offer_token(offer_id: str, exp: datetime) -> tuple[str, str]:
    s = get_settings()
    token = jwt.encode({"oid": offer_id, "aud": AUDIENCE, "exp": exp}, s.jwt_secret_key, algorithm=s.jwt_algorithm)
    return token, hash_token(token)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


LETTER_AUDIENCE = "letter-ack"


def make_letter_token(letter_id: str, exp: datetime) -> tuple[str, str]:
    s = get_settings()
    token = jwt.encode({"lid": letter_id, "aud": LETTER_AUDIENCE, "exp": exp}, s.jwt_secret_key, algorithm=s.jwt_algorithm)
    return token, hash_token(token)


def verify_letter_token(token: str) -> Optional[str]:
    s = get_settings()
    try:
        payload = jwt.decode(token, s.jwt_secret_key, algorithms=[s.jwt_algorithm], audience=LETTER_AUDIENCE)
    except JWTError:
        return None
    return payload.get("lid")


def verify_offer_token(token: str) -> Optional[str]:
    s = get_settings()
    try:
        payload = jwt.decode(token, s.jwt_secret_key, algorithms=[s.jwt_algorithm], audience=AUDIENCE)
    except JWTError:
        return None
    return payload.get("oid")
