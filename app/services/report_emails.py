"""Admin/report emails — branded, with severity carried by tone.

The weekly hygiene report, the lead and task digests and the payroll digest
were four hand-built HTML bodies. They all rendered the same undifferentiated
grey, so a "12 accounts are rotting" nudge looked exactly like a routine
Monday summary. The template already has tone colours; these reports just
never used them.

audience="system": no greeting, no prefs footer, no unsubscribe — a report a
person opted into by being an admin, not a list.
"""
from typing import Optional, Sequence

from app.services.email_templates import render_notification


def severity_tone(count: int, *, warn_at: int = 1, danger_at: int = 10) -> str:
    """Nothing to do reads calm; a growing pile reads urgent."""
    if count <= 0:
        return "success"
    if count >= danger_at:
        return "danger"
    if count >= warn_at:
        return "warning"
    return "info"


def build_report_email(
    *,
    heading: str,
    lead: Optional[str] = None,
    details: Optional[Sequence[tuple[str, str]]] = None,
    stat: Optional[tuple[str, str]] = None,
    cta_url: Optional[str] = None,
    cta_label: str = "Open the report",
    tone: str = "info",
    badge: Optional[str] = "📊",
    preheader: Optional[str] = None,
    note: Optional[str] = None,
    note_label: str = "Note",
) -> tuple[str, str]:
    """Returns (html, text) for one report email."""
    return render_notification(
        audience="system",
        heading=heading,
        lead=lead,
        details=list(details) if details else None,
        stat=stat,
        cta_url=cta_url,
        cta_label=cta_label,
        tone=tone,
        badge=badge,
        preheader=preheader or heading,
        note=note,
        note_label=note_label,
    )
