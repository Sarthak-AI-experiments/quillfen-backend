"""Render HR letters from DB-stored Jinja HTML templates.

`OnboardingDocTemplate.html_body` carries a Jinja-style HTML body (seeded from
Zoho People's mail-merge templates). This service:
  1. Resolves the target user + reporting context.
  2. Builds a variable dict that satisfies the template's `merge_vars`.
  3. Renders Jinja → HTML → PDF via WeasyPrint.

Variable mapping intentionally tolerates missing fields — if (say) the user's
permanent_address is blank, the placeholder becomes an empty string rather than
erroring. The PDF will show a blank line; HR can edit the user record and
re-render.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from jinja2 import Environment, BaseLoader, select_autoescape, TemplateError
from sqlalchemy.orm import Session

from app.models.onboarding import OnboardingDocTemplate
from app.models.user import User
from app.config import get_settings


_jinja = Environment(
    loader=BaseLoader(),
    autoescape=select_autoescape(["html"]),
    trim_blocks=True,
    lstrip_blocks=True,
)


COMPANY_NAME_DEFAULT = "Acme Software Pvt. Ltd."


def _format_date(value: Any) -> str:
    """Format a date-like field as 'DD MMM YYYY'. Empty / unparseable → ''."""
    if not value:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%d %b %Y")
    try:
        return datetime.fromisoformat(str(value)).strftime("%d %b %Y")
    except (ValueError, TypeError):
        # Already-formatted strings (e.g. "2026-05-28") fall through here on
        # some platforms — try a couple of common formats before giving up.
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
            try:
                return datetime.strptime(str(value), fmt).strftime("%d %b %Y")
            except ValueError:
                continue
        return str(value)


def _build_context(user: User, overrides: dict[str, Any] | None) -> dict[str, Any]:
    """Resolve the standard merge variables from a user row.

    `overrides` lets the caller supply values that aren't yet on the user model
    (e.g. `date_of_resignation`, `separation_date`, `date_of_request`) — these
    are letter-specific dates HR enters at generation time.
    """
    overrides = overrides or {}
    first_name = (user.name or "").split(" ", 1)[0] if user.name else ""
    last_name = (user.name or "").split(" ", 1)[1] if user.name and " " in user.name else ""

    return {
        "first_name": overrides.get("first_name", first_name),
        "last_name": overrides.get("last_name", last_name),
        "employee_id": overrides.get("employee_id", getattr(user, "employee_id", "") or ""),
        "designation": overrides.get("designation", getattr(user, "designation", "") or ""),
        "permanent_address": overrides.get("permanent_address",
                                           getattr(user, "permanent_address", "") or ""),
        "company_name": overrides.get("company_name", COMPANY_NAME_DEFAULT),
        "current_date": overrides.get("current_date",
                                      datetime.now(timezone.utc).strftime("%d %b %Y")),
        # Date-flavoured overrides — always come from HR at generation time
        # since they're letter-specific events, not stable user attributes.
        "date_of_joining": _format_date(overrides.get("date_of_joining")
                                        or getattr(user, "date_of_joining", None)),
        "date_of_exit": _format_date(overrides.get("date_of_exit")),
        "date_of_resignation": _format_date(overrides.get("date_of_resignation")),
        "separation_date": _format_date(overrides.get("separation_date")
                                        or overrides.get("date_of_exit")),
        "date_of_request": _format_date(overrides.get("date_of_request")
                                        or datetime.now(timezone.utc)),
    }


def render_letter_pdf(
    db: Session,
    *,
    template_id: str,
    target_user_id: str,
    overrides: dict[str, Any] | None = None,
) -> tuple[bytes, str]:
    """Render the given letter template for the target user and return
    `(pdf_bytes, suggested_filename)`. Raises ValueError on missing template /
    user / template body."""
    tpl = db.query(OnboardingDocTemplate).filter(
        OnboardingDocTemplate.id == template_id,
        OnboardingDocTemplate.active == True,  # noqa: E712
    ).first()
    if not tpl:
        raise ValueError("Template not found or inactive")
    if not tpl.html_body:
        raise ValueError(f"Template '{tpl.code}' has no html_body; cannot render")

    user = db.query(User).filter(User.id == target_user_id).first()
    if not user:
        raise ValueError("Target user not found")

    ctx = _build_context(user, overrides)

    try:
        rendered_html = _jinja.from_string(tpl.html_body).render(**ctx)
    except TemplateError as e:
        raise ValueError(f"Template render error: {e}")

    from weasyprint import HTML
    pdf_bytes = HTML(string=rendered_html).write_pdf()

    safe_name = (user.name or "user").replace(" ", "_")
    filename = f"{tpl.code}_{safe_name}.pdf"
    return pdf_bytes, filename
