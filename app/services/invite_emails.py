"""Invite emails — one builder for all four senders.

Account invites and onboarding invites were four hand-written bodies across
three files, and they had already drifted: the HR onboarding flow promised a
link expiry and gave a contact address, the people flow said neither, for the
same event. Copy that must match is generated, not remembered.

Audience note: an invitee is an incoming colleague, but they have no account
yet — so "internal" would render a notification-preferences link they cannot
open. They get the branded card with no prefs footer, and no unsubscribe
either: this is a one-off transactional mail they are expecting, not a list.
"""
from typing import Optional

from app.services.email_templates import render_notification


def build_invite_email(
    *,
    kind: str,                      # "user_invite" | "onboarding_invite"
    name: Optional[str],
    invite_link: str,
    expires_days: int,
    inviter_name: Optional[str] = None,
    inviter_email: Optional[str] = None,
    resent: bool = False,
) -> tuple[str, str, str]:
    """Returns (subject, html, text)."""
    onboarding = kind == "onboarding_invite"
    first = (name or "").strip().split(" ")[0] or None

    if onboarding:
        subject = "Welcome to Acme — let's get you onboarded"
        heading = "Welcome to Acme"
        lead = (
            "To get started, set your password and upload your documents. "
            "It takes about ten minutes, and you can come back to it."
        )
        cta_label = "Start onboarding"
    else:
        subject = "Your Acme One invite (resent)" if resent else "You've been invited to Acme One"
        heading = "You've been invited to Acme One"
        lead = (
            "Here's a fresh link to finish setting up your account."
            if resent else
            "Set your password to finish setting up your account."
        )
        cta_label = "Accept invite"

    # The expiry is the one fact every invitee needs and the one most often
    # left out — so it is part of the builder, not the caller.
    note = f"This link expires in {expires_days} days."
    if inviter_email:
        note += f" Any questions, reply to this email or write to {inviter_email}."
    elif not onboarding:
        note += " If you weren't expecting this, you can ignore this email."

    html, text = render_notification(
        audience="candidate",   # branded card, no prefs link, quiet footer
        heading=heading,
        recipient_name=first,
        lead=lead,
        preheader="Set your password and get started"
        if not onboarding else "Set your password and upload your documents",
        cta_url=invite_link,
        cta_label=cta_label,
        note=note,
        note_label="Good to know",
        tone="success",
        badge="👋",
        sender_name=inviter_name,
        sender_email=inviter_email,
    )
    return subject, html, text
