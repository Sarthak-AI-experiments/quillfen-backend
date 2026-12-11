"""Candidate-facing offer emails: the letter, the T-2 reminder, the OTP.

Built on render_notification with audience="candidate" (branded card, no
prefs footer). Internal notifications (accepted / declined / lapsed) go
through notify() and the kinds in notification_registry.
"""
from datetime import date
from typing import Optional

from app.services.email_templates import render_notification


def _d(d: Optional[date]) -> str:
    return d.strftime("%d %B %Y") if d else "—"


def entity_brand(entity) -> dict:
    """Header logo + footer line for external mail from this legal entity.
    Logos are PNG copies of the letterhead SVGs, served by the web app at /brand/<stem>.png."""
    from app.config import get_settings
    base = (get_settings().frontend_url or "").rstrip("/")
    stem = (entity.logo_asset or "").rsplit(".", 1)[0]
    footer = entity.legal_name + (f" · CIN {entity.cin}" if entity.cin else "") + (f" · {entity.hr_email}" if entity.hr_email else "")
    return {"name": entity.legal_name, "logo_url": f"{base}/brand/{stem}.png" if stem and base else None, "footer": footer}


def build_offer_sent_email(*, entity, candidate_name: Optional[str], designation: str, joining_date: date,
                           validity_date: date, total_ctc_fmt: str, link: str, sender_name: Optional[str],
                           sender_email: Optional[str], resent: bool = False) -> tuple[str, str, str]:
    first = (candidate_name or "").strip().split(" ")[0] or None
    subject = f"Your offer from {entity.short_name} — {designation}" + (" (resent)" if resent else "")
    html, text = render_notification(
        audience="candidate",
        heading=f"Your offer from {entity.short_name}",
        recipient_name=first,
        lead=(f"We are pleased to offer you the position of {designation} at {entity.legal_name}. "
              "The offer letter is attached; you can also read it and respond online."),
        details=[("Position", designation), ("Date of joining", _d(joining_date)),
                 ("Total CTC", total_ctc_fmt), ("Please respond by", _d(validity_date))],
        preheader=f"{designation} · joining {_d(joining_date)} · respond by {_d(validity_date)}",
        cta_url=link, cta_label="Read and respond to the offer",
        note=(f"The link works until {_d(validity_date)}. Accepting online is your acceptance of the offer; "
              f"no printed signature is needed. Questions? Reply to this email"
              + (f" or write to {entity.hr_email}." if entity.hr_email else ".")),
        note_label="Good to know", tone="success", badge="🎉",
        sender_name=sender_name, sender_email=sender_email, brand=entity_brand(entity),
    )
    return subject, html, text


def build_offer_reminder_email(*, entity, candidate_name: Optional[str], designation: str, validity_date: date,
                               link: str, sender_email: Optional[str]) -> tuple[str, str, str]:
    first = (candidate_name or "").strip().split(" ")[0] or None
    subject = f"Reminder: your {entity.short_name} offer closes on {_d(validity_date)}"
    html, text = render_notification(
        audience="candidate",
        heading="Your offer is waiting for a response",
        recipient_name=first,
        lead=(f"Your offer for {designation} at {entity.legal_name} is open until {_d(validity_date)}. "
              "If you need more time or have questions, reply to this email before then."),
        preheader=f"Respond by {_d(validity_date)}",
        cta_url=link, cta_label="Respond to the offer",
        tone="warning", badge="⏳", sender_email=sender_email, brand=entity_brand(entity),
    )
    return subject, html, text


def build_offer_otp_email(*, entity, candidate_name: Optional[str], code: str) -> tuple[str, str, str]:
    first = (candidate_name or "").strip().split(" ")[0] or None
    subject = f"{code} is your {entity.short_name} verification code"
    html, text = render_notification(
        audience="candidate",
        heading="Confirm it's you",
        recipient_name=first,
        lead="Enter this code on the offer page to record your response. It is valid for 10 minutes.",
        stat=(code, "verification code"),
        preheader=f"Code {code} — valid 10 minutes",
        note="If you did not request this, ignore this email; nothing changes without the code.",
        tone="info", badge="🔐", brand=entity_brand(entity),
    )
    return subject, html, text
