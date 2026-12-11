"""Branded transactional-email rendering (Notification Rails, phase 2).

One Jinja2 base layout renders every notification email; callers supply
structured parts (heading, lead, label/value details, a quoted note, one CTA).
A plain-text alternative is assembled from the same parts.
"""
import logging
from functools import lru_cache
from pathlib import Path
from markupsafe import Markup, escape
from typing import Optional, Sequence

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.services.email_inline_html import sanitize_inline, to_plain_text


log = logging.getLogger(__name__)

TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates" / "email"

# Visual tone per email: (accent color, soft background). The tone drives the
# card's top bar, badge chip, stat number, note card, and CTA button.
TONES: dict[str, tuple[str, str]] = {
    "info": ("#0d7377", "#e7f2f2"),
    "success": ("#1e7e46", "#e7f4ec"),
    "warning": ("#b45309", "#faf0e0"),
    "danger": ("#b3382c", "#f9e9e7"),
}


def _app_urls() -> tuple[str, str]:
    """(url, host) for the app the emails point at — the branded One host in
    every deployed environment, since links and the logo both come from
    FRONTEND_URL rather than being baked into the template."""
    from app.config import get_settings
    url = (get_settings().frontend_url or "").rstrip("/")
    host = url.split("://", 1)[-1] if url else ""
    return url, host


@lru_cache(maxsize=1)
def _env() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(TEMPLATE_DIR)),
        autoescape=select_autoescape(["html"]),
    )


# Who is reading. One layout, four manners — the mobile rules, dark-mode
# handling and plain-text builder are written once and every audience inherits
# them (four templates would mean fixing dark mode four times, forgetting once).
#
#   internal  — colleagues: prefs link, product vocabulary, deep links
#   vendor    — outsiders on a token link: no prefs, no internal labels
#   candidate — no account, high stakes: warm, minimal chrome, no app links
#   system    — reports to admins: numbers first, no greeting
AUDIENCES = ("internal", "vendor", "candidate", "system")


def render_notification(
    *,
    heading: str,
    lead: Optional[str] = None,
    details: Optional[Sequence[tuple[str, str]]] = None,
    note: Optional[str] = None,
    note_label: str = "Note",
    cta_url: Optional[str] = None,
    cta_label: str = "Open in Acme",
    secondary_url: Optional[str] = None,
    secondary_label: str = "Act from this email",
    # One line telling the reader their reply does something. Set only for
    # kinds that actually route replies, so it is never a false promise.
    reply_hint: Optional[str] = None,
    recipient_name: Optional[str] = None,
    prefs_url: Optional[str] = None,
    preheader: Optional[str] = None,
    tone: str = "info",
    badge: Optional[str] = None,
    badge_label: Optional[str] = None,
    kind_label: Optional[str] = None,
    stat: Optional[tuple[str, str]] = None,  # (value, label) hero block
    audience: str = "internal",
    # Pass both to let an admin's Studio edit reach this email. Previously only
    # notify() consulted the override table, so a direct sender's template
    # could be edited and then silently ignored. Optional so the ~20 callers
    # that don't care are unaffected.
    kind: Optional[str] = None,
    db: Optional[object] = None,
    template_context: Optional[dict] = None,
    # Shown in the footer of external mail so the reader knows who wrote to
    # them and how to reply — an outsider has no other context.
    sender_name: Optional[str] = None,
    sender_email: Optional[str] = None,
    unsubscribe_url: Optional[str] = None,
    # External mail from a specific legal entity: {name, logo_url, footer}.
    # Default is the Acme Software mark; offers/letters from Acme Solutions
    # pass theirs (Satish 2026-09-16: "the email contains some other logo").
    brand: Optional[dict] = None,
) -> tuple[str, str]:
    """Returns (html, text) for one notification email."""
    tone_color, tone_soft = TONES.get(tone, TONES["info"])
    # An admin override, if one exists for this kind. Best-effort: a template
    # that fails to render falls back to the caller's text rather than
    # blocking the send.
    if kind and db is not None:
        try:
            from app.services.notification_settings import render_kind_email
            tpl = render_kind_email(db, kind, template_context or {})
            heading = tpl.get("heading") or heading
            lead = tpl.get("lead") or lead
            if tpl.get("note_label"):
                note_label = tpl["note_label"]
            if tpl.get("cta_label"):
                cta_label = tpl["cta_label"]
        except Exception:
            log.warning("template override failed for kind=%s — using defaults", kind, exc_info=True)

    # Lead may carry line breaks (per-item lists appended after a template
    # lead). Escape each line, then join with <br> — Markup.replace would
    # escape the <br> itself.
    app_url, app_host = _app_urls()
    # Emails are HTML, so admin copy may carry inline marks — bold a deadline,
    # link a policy. sanitize_inline keeps a strict allowlist and escapes the
    # rest; links resolve only for our own hosts, because the lead is not
    # purely admin copy (notify() appends user-written content) and the
    # heading can carry a JD title — a hostile author must not be able to
    # plant an outbound link in our mail.
    _hosts = (app_host, "example.com")
    lead_html = sanitize_inline(lead, link_hosts=_hosts) if lead else None
    # Same treatment for the heading: marks render in the <h1>; the <title>,
    # preheader and text part get the words alone. Before this, a mark in a
    # heading showed as literal &lt;strong&gt; in HTML while the text part
    # stripped it — the two halves of one email disagreed.
    heading_html = sanitize_inline(heading, link_hosts=_hosts)
    heading = to_plain_text(heading) or heading
    if audience not in AUDIENCES:
        audience = "internal"
    # An external reader has no notification settings, so the template must not
    # claim they do. Only internal mail carries the prefs line.
    if audience != "internal":
        prefs_url = None
    # Internal taxonomy ("Timesheet to review") means nothing to an outsider.
    if audience in ("vendor", "candidate"):
        kind_label = None
    html = _env().get_template("base.html").render(
        audience=audience, brand=brand,
        sender_name=sender_name, sender_email=sender_email,
        unsubscribe_url=unsubscribe_url,
        app_url=app_url, app_host=app_host,
        heading=heading, heading_html=heading_html, lead=lead_html, details=details,
        note=note, note_label=note_label,
        cta_url=cta_url, cta_label=cta_label,
        secondary_url=secondary_url, secondary_label=secondary_label,
        reply_hint=reply_hint,
        recipient_name=recipient_name, prefs_url=prefs_url,
        preheader=preheader,
        tone_color=tone_color, tone_soft=tone_soft,
        badge=badge, badge_label=badge_label, kind_label=kind_label,
        stat_value=stat[0] if stat else None,
        stat_label=stat[1] if stat else None,
    )

    lines: list[str] = [f"Hi {recipient_name or 'there'},", "", to_plain_text(heading) or heading]
    if lead:
        lines += ["", to_plain_text(lead)]
    if stat:
        lines += ["", f"{stat[1]}: {stat[0]}"]
    if details:
        lines.append("")
        lines += [f"{label}: {value}" for label, value in details]
    if note:
        lines += ["", f'{note_label}: "{note}"']
    if cta_url:
        lines += ["", f"{cta_label}: {cta_url}"]
    if secondary_url:
        lines += [f"{secondary_label}: {secondary_url}"]
    if reply_hint:
        lines += ["", reply_hint]
    if prefs_url:
        lines += ["", f"Manage notification emails: {prefs_url}"]
    # The text part mirrors the HTML footer, so an external reader gets the
    # same "who sent this / how to stop" wherever they read it.
    elif audience in ("vendor", "candidate"):
        if sender_name:
            who = f"Sent by {sender_name}" + (f" <{sender_email}>" if sender_email else "")
            lines += ["", who]
        if unsubscribe_url:
            lines += [f"Unsubscribe: {unsubscribe_url}"]
    return html, "\n".join(lines)
