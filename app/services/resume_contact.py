"""Pull name / email / phone out of a resume's text layer.

Extracted from the /parse-contact endpoint so the vendor-email intake uses
exactly the same logic — a second copy would drift, and then two profiles for
one person would match in the form but not in the inbox.

Best-effort by design: no OCR, so a scanned-image PDF yields nothing and the
recruiter types as before. Never raises.
"""
import logging
import re
from dataclasses import dataclass
from typing import Optional

log = logging.getLogger(__name__)

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE_RE = re.compile(r"(?:\+?\d[\d\s\-().]{8,}\d)")
_NOT_A_NAME = ("resume", "curriculum", "vitae", "profile", "summary")


@dataclass
class ResumeContact:
    name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None

    def as_dict(self) -> dict:
        return {"name": self.name, "email": self.email, "phone": self.phone}


def parse_contact_text(text: str) -> ResumeContact:
    """Parse the first ~4000 characters — contact details live at the top."""
    head = (text or "")[:4000]
    if not head.strip():
        return ResumeContact()

    email_m = _EMAIL_RE.search(head)

    phone = None
    phone_m = _PHONE_RE.search(head)
    if phone_m:
        digits = re.sub(r"\D", "", phone_m.group(0))
        # 10–13 digits covers local and +country forms; anything else is
        # likelier a date, a PIN code or an ID number.
        if 10 <= len(digits) <= 13:
            phone = re.sub(r"\s+", " ", phone_m.group(0)).strip()

    name = None
    for line in head.splitlines()[:15]:
        s = line.strip()
        if not s or "@" in s or sum(c.isdigit() for c in s) > 2:
            continue
        if any(w in s.lower() for w in _NOT_A_NAME):
            continue
        words = s.split()
        if 1 <= len(words) <= 5 and all(any(ch.isalpha() for ch in w) for w in words):
            name = s.title() if s.isupper() else s
            break

    return ResumeContact(name=name, email=email_m.group(0) if email_m else None, phone=phone)


def parse_contact_bytes(data: bytes, filename: Optional[str]) -> ResumeContact:
    """Same, straight from file bytes. Returns empties when the text layer
    can't be read — a parse failure must never cost the upload."""
    try:
        from app.services.resume_analyser import extract_text_from_bytes
        return parse_contact_text(extract_text_from_bytes(data, filename))
    except Exception:
        log.warning("resume contact parse failed for %s", filename, exc_info=True)
        return ResumeContact()
