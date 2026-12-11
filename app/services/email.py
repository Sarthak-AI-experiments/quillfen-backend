"""Transactional email via Amazon SES.

Used for system-generated mail: onboarding invites, leave decisions, timesheet
decisions, LMS assignments. The user-composed mail (CRM email-to-leads, cadences)
stays on Gmail OAuth — that flow needs the *user's* identity as the sender.

If `EMAIL_DRY_RUN=true` or `SES_FROM_EMAIL` is unset, sends are logged but not
delivered. This keeps local dev and unverified-domain runs safe.
"""
from __future__ import annotations

import logging
from typing import Optional

import boto3
from botocore.exceptions import ClientError

from app.config import get_settings


log = logging.getLogger(__name__)
_settings = get_settings()
_client = None


def _get_client():
    global _client
    if _client is None:
        _client = boto3.client("sesv2", region_name=_settings.ses_region)
    return _client


def _raw_mime(
    *, from_addr: str, to: list[str], cc: Optional[list[str]], subject: str,
    html: Optional[str], text: Optional[str], reply_to: Optional[str],
    unsubscribe_url: Optional[str] = None,
    attachments: Optional[list[tuple[str, bytes, str]]] = None,
) -> bytes:
    """A MIME message, used whenever SES's structured body isn't enough.

    Two reasons to take this path: List-Unsubscribe headers (RFC 8058 one-click
    needs both headers and a POST-able URL) and attachments — SendEmail has no
    slot for either.

    `attachments` is a list of (filename, bytes, mime_type).
    """
    from email.message import EmailMessage

    msg = EmailMessage()
    msg["From"] = from_addr
    msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    msg["Subject"] = subject
    if reply_to:
        msg["Reply-To"] = reply_to
    if unsubscribe_url:
        msg["List-Unsubscribe"] = f"<{unsubscribe_url}>"
        msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"

    msg.set_content(text or "Please view this message in an HTML-capable client.")
    if html:
        msg.add_alternative(html, subtype="html")

    for filename, blob, ctype in attachments or []:
        maintype, _, subtype = (ctype or "application/octet-stream").partition("/")
        msg.add_attachment(
            blob, maintype=maintype, subtype=subtype or "octet-stream",
            filename=filename,
        )
    return msg.as_bytes()


def send_email(
    *,
    to: list[str] | str,
    subject: str,
    html: Optional[str] = None,
    text: Optional[str] = None,
    cc: Optional[list[str]] = None,
    bcc: Optional[list[str]] = None,
    reply_to: Optional[str] = None,
    from_name: Optional[str] = None,
    from_email: Optional[str] = None,
    admin_bcc: bool = True,
    # Set for external mail: adds List-Unsubscribe + One-Click, which Gmail and
    # Yahoo now expect from bulk senders. Forces the SESv2 Raw path, since
    # Simple content has nowhere to put a header.
    unsubscribe_url: Optional[str] = None,
    # (filename, bytes, mime_type) — forces the raw-MIME path.
    attachments: Optional[list[tuple[str, bytes, str]]] = None,
) -> Optional[str]:
    """Send a transactional email via SES.

    Returns the SES message id on success, or None on dry-run / no-op.
    Raises on SES errors so the caller can decide whether to retry or log.

    When ``admin_bcc`` is true (the default) and ``BD_NOTIFY_EMAIL`` is set, the
    BD/ops inbox is added as a BCC so it receives a copy of every admin-action
    notification. Scheduled digests and notify()'s per-recipient fan-out pass
    ``admin_bcc=False`` (the latter sends BD a single consolidated copy instead).
    """
    if isinstance(to, str):
        to = [to]
    if not html and not text:
        raise ValueError("send_email requires html or text body")

    if not _settings.ses_from_email or _settings.email_dry_run:
        log.info(
            "email.dry_run from=%s to=%s subject=%r (SES_FROM_EMAIL=%s, dry_run=%s)",
            _settings.ses_from_email, to, subject,
            bool(_settings.ses_from_email), _settings.email_dry_run,
        )
        return None

    body: dict = {}
    if text:
        body["Text"] = {"Data": text, "Charset": "UTF-8"}
    if html:
        body["Html"] = {"Data": html, "Charset": "UTF-8"}

    bcc_list = list(bcc) if bcc else []
    if admin_bcc:
        bd = (_settings.bd_notify_email or "").strip()
        if bd:
            already = {a.lower() for a in list(to) + (cc or []) + bcc_list}
            if bd.lower() not in already:
                bcc_list.append(bd)

    destination: dict = {"ToAddresses": to}
    if cc:
        destination["CcAddresses"] = cc
    if bcc_list:
        destination["BccAddresses"] = bcc_list

    content = {
        "Simple": {
            "Subject": {"Data": subject, "Charset": "UTF-8"},
            "Body": body,
        }
    }

    # Per-send override (outreach mail goes out as the BD's name via the
    # product identity); default stays the product's own name + address.
    fe = from_email or _settings.ses_from_email
    fn = from_name or _settings.email_from_name
    from_addr = f'"{fn}" <{fe}>' if fn else fe
    kwargs: dict = {
        # Friendly From: inboxes show the display name, not the mailbox's
        # local part ("contact"). Quotes keep names with punctuation valid.
        "FromEmailAddress": from_addr,
        "Destination": destination,
        "Content": content,
    }
    if reply_to:
        kwargs["ReplyToAddresses"] = [reply_to]

    if unsubscribe_url or attachments:
        # SendEmail's structured body has no slot for an unsubscribe header or
        # a file, so either one means building the MIME ourselves.
        kwargs["Content"] = {"Raw": {"Data": _raw_mime(
            from_addr=from_addr, to=to, cc=cc, subject=subject,
            html=html, text=text, reply_to=reply_to,
            unsubscribe_url=unsubscribe_url,
            attachments=attachments,
        )}}

    try:
        r = _get_client().send_email(**kwargs)
        msg_id = r.get("MessageId")
        log.info("email.sent to=%s subject=%r message_id=%s", to, subject, msg_id)
        return msg_id
    except ClientError as e:
        # Common: MessageRejected when sandbox rejects unverified recipients.
        log.warning("email.failed to=%s subject=%r error=%s", to, subject, e)
        raise


def notify_bd(
    *,
    subject: str,
    html: str,
    text: Optional[str] = None,
    link_path: Optional[str] = None,
) -> None:
    """Send a dedicated notice to the BD/ops inbox (best-effort).

    No-op if BD_NOTIFY_EMAIL is unset. ``link_path`` is appended to
    ``frontend_url`` and rendered as an "Open in Acme" link. Failures are
    logged, never raised — a mail hiccup must not fail the admin action.
    """
    bd = (_settings.bd_notify_email or "").strip()
    if not bd:
        return
    if link_path:
        url = f"{_settings.frontend_url.rstrip('/')}{link_path}"
        html = f"{html}\n<p><a href=\"{url}\">Open in Acme</a></p>"
        if text is not None:
            text = f"{text}\nOpen: {url}"
    try:
        send_email(to=bd, subject=subject, html=html, text=text, admin_bcc=False)
    except Exception as e:
        log.warning("bd notify failed subject=%r err=%s", subject, e)
