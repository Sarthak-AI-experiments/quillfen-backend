"""Effective notification settings + safe template rendering (Notification Studio).

Merges the code registry (defaults) with DB overrides (deviations). Template
rendering is sandboxed Jinja over whitelisted placeholder contexts; a broken
override falls back to the registry default at send time — a bad edit can
never stop mail.
"""
import logging
from typing import Optional

from jinja2 import StrictUndefined, Undefined
from jinja2.sandbox import SandboxedEnvironment
from sqlalchemy.orm import Session

from app.models.notification_settings import EmailTemplateOverride, NotificationKindSettings
from app.services.notification_registry import REGISTRY


log = logging.getLogger(__name__)

# Runtime renders tolerate a missing variable (renders empty); save-time
# validation is strict so unknown placeholders are rejected at save.
_env_runtime = SandboxedEnvironment(undefined=Undefined, autoescape=False)
_env_strict = SandboxedEnvironment(undefined=StrictUndefined, autoescape=False)

import re as _re

_PLACEHOLDER_RE = _re.compile(r"\{\{\s*([a-zA-Z_][\w.]*)\s*\}\}")

TEMPLATE_FIELDS = ("subject_tmpl", "heading_tmpl", "lead_tmpl", "note_label", "cta_label")


def get_effective(db: Session, kind: str) -> dict:
    """Org-level effective settings for a kind: DB override wins per column,
    registry default otherwise. Unregistered kinds default to fully-on."""
    kd = REGISTRY.get(kind)
    row = db.query(NotificationKindSettings).filter(NotificationKindSettings.kind == kind).first()

    def pick(attr: str, default):
        v = getattr(row, attr, None) if row is not None else None
        return default if v is None else v

    if kd is None:
        return {
            "registered": False,
            "enabled": pick("enabled", True),
            "in_app": pick("in_app_enabled", True),
            "email": pick("email_enabled", True),
            "parties": pick("parties", []),
            "batch_minutes": pick("batch_minutes", 0),
            "escalate_after_hours": pick("escalate_after_hours", None),
            "renudge_hours": pick("renudge_hours", None),
        }
    return {
        "registered": True,
        "enabled": pick("enabled", True),
        "in_app": pick("in_app_enabled", kd.in_app),
        "email": pick("email_enabled", kd.email),
        "parties": pick("parties", list(kd.default_parties)),
        "batch_minutes": pick("batch_minutes", kd.batch_minutes),
        "escalate_after_hours": pick("escalate_after_hours", kd.escalate_after_hours),
        "renudge_hours": pick("renudge_hours", kd.renudge_hours),
    }


def get_effective_template(db: Session, kind: str) -> dict:
    """Merged template fields (override wins per field), plus which fields are
    customized — the editor shows Default badges from this."""
    kd = REGISTRY.get(kind)
    ov = db.query(EmailTemplateOverride).filter(EmailTemplateOverride.kind == kind).first()

    def f(field: str, default):
        v = getattr(ov, field, None) if ov is not None else None
        return v if v not in (None, "") else default

    return {
        "subject_tmpl": f("subject_tmpl", kd.subject_tmpl if kd else None),
        "heading_tmpl": f("heading_tmpl", kd.heading_tmpl if kd else None),
        "lead_tmpl": f("lead_tmpl", kd.lead_tmpl if kd else None),
        "note_label": f("note_label", kd.note_label if kd else "Note"),
        "cta_label": f("cta_label", kd.cta_label if kd else "Open in Acme"),
        "customized": [fld for fld in TEMPLATE_FIELDS if ov is not None and getattr(ov, fld, None) not in (None, "")],
    }


def _render(tmpl: Optional[str], ctx: dict, strict: bool = False) -> Optional[str]:
    if not tmpl:
        return None
    env = _env_strict if strict else _env_runtime
    return env.from_string(tmpl).render(**ctx)


def render_kind_email(db: Session, kind: str, context: Optional[dict]) -> dict:
    """Rendered email parts for a kind. Best-effort by design: an override that
    fails to render falls back to the registry default; if that fails too, the
    field is omitted and notify() uses its title/body arguments."""
    kd = REGISTRY.get(kind)
    ctx = dict(context or {})
    merged = get_effective_template(db, kind)
    out: dict = {}
    for key, field in (("subject", "subject_tmpl"), ("heading", "heading_tmpl"), ("lead", "lead_tmpl")):
        try:
            out[key] = _render(merged.get(field), ctx)
        except Exception as e:
            log.warning("template render failed kind=%s field=%s (%s) — using default", kind, field, e)
            try:
                out[key] = _render(getattr(kd, field, None) if kd else None, ctx)
            except Exception:
                out[key] = None
    out["note_label"] = merged.get("note_label")
    out["cta_label"] = merged.get("cta_label")
    return {k: v for k, v in out.items() if v}


def effective_subject(db: Session, kind: str, context: Optional[dict], fallback: str) -> str:
    """The subject line for a directly-sent email, override-aware.

    render_notification handles heading/lead overrides, but the subject never
    passed through it — senders hand their subject straight to the outbox. So
    a Studio subject edit for these kinds saved and then silently didn't apply.
    Best-effort like the rest: any render problem falls back to the caller's
    string rather than blocking a send. Marks are stripped — a subject is a
    mail header, not HTML.
    """
    try:
        merged = get_effective_template(db, kind)
        tmpl = merged.get("subject_tmpl")
        if tmpl:
            rendered = _render(tmpl, dict(context or {}))
            if rendered:
                from app.services.email_inline_html import to_plain_text
                return to_plain_text(rendered)
    except Exception:
        log.warning("subject render failed kind=%s — using fallback", kind, exc_info=True)
    return fallback


def dropped_placeholders(kind: str, fields: dict) -> list[str]:
    """Placeholders the default used that this edit no longer has.

    Borrowed from the agreement-template editor, which hit the same accident:
    someone rewrites a line and the {{ week }} inside it goes with the old
    wording. Nothing raises — Jinja renders a missing value as blank — so every
    email of that kind quietly loses the one detail it existed to carry. The
    caller warns; it isn't an error, since dropping a placeholder is sometimes
    exactly what an admin means to do.
    """
    kd = REGISTRY.get(kind)
    if kd is None:
        return []
    out: set[str] = set()
    for field in ("subject_tmpl", "heading_tmpl", "lead_tmpl"):
        edited = fields.get(field)
        if edited is None:
            continue                      # not being changed
        default = getattr(kd, field, None) or ""
        out |= set(_PLACEHOLDER_RE.findall(default)) - set(_PLACEHOLDER_RE.findall(edited))
    return sorted(out)


def validate_template_fields(kind: str, fields: dict) -> None:
    """Strict-render each edited template against the kind's sample context.
    Raises ValueError naming the field and the unknown placeholder."""
    kd = REGISTRY.get(kind)
    ctx = dict(kd.sample_context) if kd else {}
    for field in ("subject_tmpl", "heading_tmpl", "lead_tmpl"):
        tmpl = fields.get(field)
        if tmpl:
            try:
                _render(tmpl, ctx, strict=True)
            except Exception as e:
                raise ValueError(f"{field}: {e}")
