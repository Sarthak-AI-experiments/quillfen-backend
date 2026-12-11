"""Render per-candidate signable PDFs from Jinja templates.

The signing flow used to point at a static PDF in S3 (one NDA, one MSA, both
identical for every candidate). Now each signable template (offer letter,
NDA, MSA, BGV consent) is generated on demand from a Jinja HTML template
plus HR-filled inputs stored on the Onboarding row. WeasyPrint renders the
result to PDF; the existing signing service stamps the candidate's
signature on the last page.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.services.signing_templates import get_schema


_TPL_DIR = Path(__file__).resolve().parent.parent / "templates" / "legal" / "jinja"
_env = Environment(
    loader=FileSystemLoader(str(_TPL_DIR)),
    autoescape=select_autoescape(["html"]),
    trim_blocks=True,
    lstrip_blocks=True,
)


def _format_ctc_inr(amount: Any) -> str:
    """Render an integer rupee amount as 'INR 24,00,000 per annum' with the
    Indian numbering convention (lakhs / crores). Falls back to a plain
    string if the value isn't a parseable integer."""
    try:
        n = int(amount)
    except (TypeError, ValueError):
        return "—"
    s = str(n)
    if len(s) <= 3:
        grouped = s
    else:
        # Indian grouping: rightmost 3 digits, then groups of 2.
        last3 = s[-3:]
        rest = s[:-3]
        groups: list[str] = []
        while len(rest) > 2:
            groups.insert(0, rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.insert(0, rest)
        grouped = ",".join(groups) + "," + last3
    return f"INR {grouped} per annum"


def render_signable_pdf(
    *,
    template_code: str,
    candidate_name: str,
    inputs: dict[str, Any],
) -> bytes:
    """Render the signable PDF for a given template code + inputs. Caller is
    responsible for fetching `inputs` from the Onboarding row and supplying
    the candidate's display name. Returns the PDF bytes."""
    schema = get_schema(template_code)
    if not schema:
        raise ValueError(f"No Jinja template registered for code: {template_code}")

    tpl = _env.get_template(schema["template"])

    # Compute display-time conveniences that the Jinja layer shouldn't have
    # to figure out. CTC formatting is the biggest one — store as int, render
    # as Indian-style grouped rupee.
    ctc_display = "—"
    if inputs.get("ctc_annual_inr") is not None:
        ctc_display = _format_ctc_inr(inputs.get("ctc_annual_inr"))

    html = tpl.render(
        candidate_name=candidate_name or "Candidate",
        inputs=inputs or {},
        today=datetime.now(timezone.utc).strftime("%d %b %Y"),
        ctc_display=ctc_display,
    )

    # WeasyPrint is the lightweight default the resume renderer already uses
    # for non-fixed-pixel layouts. Legal docs need clean text and a sign block
    # at the bottom — exactly what it's good at.
    from weasyprint import HTML
    return HTML(string=html, base_url=str(_TPL_DIR)).write_pdf()
