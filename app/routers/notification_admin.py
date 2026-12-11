"""Admin API for the Notification Studio: org kind settings, email template
overrides (+preview/test-send), the email log (outbox), and suppressions.

Everything is default-first: GETs return registry defaults merged with any
DB overrides; DELETEs reset to defaults. Administrator-only.
"""
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth.jwt import require_admin
from app.config import get_settings
from app.database import get_db
from app.models.email_outbox import EmailOutbox
from app.models.email_suppression import EmailSuppression
from app.models.notification_settings import EmailTemplateOverride, NotificationKindSettings, EmailTemplateVersion
from app.models.user import User
from app.services.email_outbox import queue_email
from app.services.email_templates import render_notification
from app.services.notification_registry import PARTIES, REGISTRY
from app.services.notification_settings import (
    TEMPLATE_FIELDS, dropped_placeholders, get_effective, get_effective_template,
    render_kind_email, validate_template_fields,
)


router = APIRouter(prefix="/admin/notifications", tags=["Notification Studio"])


# ── Org-level kind settings ─────────────────────────────────────────────────

@router.get("/settings")
def list_kind_settings(db: Session = Depends(get_db), _: dict = Depends(require_admin)):
    out = []
    for kd in REGISTRY.values():
        eff = get_effective(db, kd.kind)
        row = db.query(NotificationKindSettings.id).filter(NotificationKindSettings.kind == kd.kind).first()
        out.append({
            "kind": kd.kind,
            "module": kd.module,
            "label": kd.label,
            "description": kd.description,
            "curated": bool(kd.subject_tmpl),
            "editable": kd.editable,
            "default_parties": kd.default_parties,
            "optional_parties": kd.optional_parties,
            "effective": {k: v for k, v in eff.items() if k != "registered"},
            "customized": row is not None,
        })
    return {"parties": PARTIES, "kinds": out}


class KindSettingsPatch(BaseModel):
    enabled: Optional[bool] = None
    in_app_enabled: Optional[bool] = None
    email_enabled: Optional[bool] = None
    parties: Optional[list[str]] = None
    batch_minutes: Optional[int] = None
    escalate_after_hours: Optional[int] = None
    renudge_hours: Optional[int] = None


@router.put("/settings/{kind}")
def put_kind_settings(
    kind: str, data: KindSettingsPatch,
    db: Session = Depends(get_db), current: dict = Depends(require_admin),
):
    if kind not in REGISTRY:
        raise HTTPException(status_code=404, detail="Unknown notification kind")
    kd = REGISTRY[kind]
    if data.parties is not None:
        legal = set(kd.default_parties) | set(kd.optional_parties)
        bad = [p for p in data.parties if p not in legal]
        if bad:
            raise HTTPException(status_code=400, detail=f"Parties not applicable to this kind: {', '.join(bad)}")
    row = db.query(NotificationKindSettings).filter(NotificationKindSettings.kind == kind).first()
    if row is None:
        row = NotificationKindSettings(kind=kind)
        db.add(row)
    for field in ("enabled", "in_app_enabled", "email_enabled", "parties",
                  "batch_minutes", "escalate_after_hours", "renudge_hours"):
        v = getattr(data, field)
        if v is not None:
            setattr(row, field, v)
    row.updated_by_id = current["id"]
    db.commit()
    return {"kind": kind, "effective": {k: v for k, v in get_effective(db, kind).items() if k != "registered"}}


@router.delete("/settings/{kind}")
def reset_kind_settings(kind: str, db: Session = Depends(get_db), _: dict = Depends(require_admin)):
    db.query(NotificationKindSettings).filter(NotificationKindSettings.kind == kind).delete()
    db.commit()
    return {"kind": kind, "reset": True}


# ── Email templates ─────────────────────────────────────────────────────────

def _archive(db: Session, row: EmailTemplateOverride, user_id: str) -> None:
    """Snapshot an override before it's replaced or removed."""
    db.add(EmailTemplateVersion(
        kind=row.kind,
        subject_tmpl=row.subject_tmpl, heading_tmpl=row.heading_tmpl,
        lead_tmpl=row.lead_tmpl, note_label=row.note_label, cta_label=row.cta_label,
        saved_by_id=user_id,
    ))


def _template_payload(db: Session, kind: str) -> dict:
    kd = REGISTRY.get(kind)
    if kd is None:
        raise HTTPException(status_code=404, detail="Unknown notification kind")
    merged = get_effective_template(db, kind)
    return {
        "kind": kind,
        "label": kd.label,
        # The UI renders read-only when this is false, and shows the reason
        # instead of an editor that wouldn't take effect.
        "editable": kd.editable,
        "not_editable_reason": kd.not_editable_reason,
        "placeholders": kd.placeholders,
        # Each placeholder with the value it actually renders to, so "what does
        # {{ week }} even look like" is answered in the editor.
        "placeholder_samples": {
            name: str((kd.sample_context or {}).get(name, ""))
            for name in (kd.placeholders or {})
        },
        "sample_context": kd.sample_context,
        "defaults": {
            "subject_tmpl": kd.subject_tmpl, "heading_tmpl": kd.heading_tmpl,
            "lead_tmpl": kd.lead_tmpl, "note_label": kd.note_label, "cta_label": kd.cta_label,
        },
        "effective": merged,
    }


@router.get("/templates/{kind}")
def get_template(kind: str, db: Session = Depends(get_db), _: dict = Depends(require_admin)):
    return _template_payload(db, kind)


class TemplatePatch(BaseModel):
    subject_tmpl: Optional[str] = None
    heading_tmpl: Optional[str] = None
    lead_tmpl: Optional[str] = None
    note_label: Optional[str] = None
    cta_label: Optional[str] = None


@router.put("/templates/{kind}")
def put_template(
    kind: str, data: TemplatePatch,
    db: Session = Depends(get_db), current: dict = Depends(require_admin),
):
    if kind not in REGISTRY:
        raise HTTPException(status_code=404, detail="Unknown notification kind")
    # Enforced here, not just hidden in the UI: for most of these an override
    # would save and then be ignored at send time, which is worse than a
    # refusal — the admin would believe the wording had changed.
    kd = REGISTRY[kind]
    if not kd.editable:
        raise HTTPException(
            status_code=409,
            detail=kd.not_editable_reason or "This email's copy is not editable.",
        )
    fields = data.model_dump(exclude_none=True)
    try:
        validate_template_fields(kind, fields)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    row = db.query(EmailTemplateOverride).filter(EmailTemplateOverride.kind == kind).first()
    if row is not None:
        # A save that changes nothing shouldn't mint a history version — the
        # editor autosizes around Save, and double-clicks happen.
        if all(getattr(row, f) == (fields.get(f) or None) for f in fields):
            out = _template_payload(db, kind)
            out["dropped_placeholders"] = []
            return out
        _archive(db, row, current["id"])   # keep what's being replaced
    else:
        row = EmailTemplateOverride(kind=kind)
        db.add(row)
    for field, v in fields.items():
        setattr(row, field, v or None)
    row.updated_by_id = current["id"]
    db.commit()
    out = _template_payload(db, kind)
    # Saved either way — dropping a placeholder is sometimes deliberate — but
    # the UI says which ones went, since a missing value renders as blank and
    # nothing else would complain.
    out["dropped_placeholders"] = dropped_placeholders(kind, fields)
    return out


@router.delete("/templates/{kind}")
def reset_template(kind: str, db: Session = Depends(get_db), current: dict = Depends(require_admin)):
    row = db.query(EmailTemplateOverride).filter(EmailTemplateOverride.kind == kind).first()
    if row is not None:
        # Reset is also a change worth being able to undo.
        _archive(db, row, current["id"])
        db.delete(row)
    db.commit()
    return _template_payload(db, kind)


@router.get("/templates/{kind}/versions")
def list_template_versions(kind: str, db: Session = Depends(get_db), _: dict = Depends(require_admin)):
    """Superseded versions, newest first — what the copy used to say."""
    rows = (
        db.query(EmailTemplateVersion)
        .filter(EmailTemplateVersion.kind == kind)
        .order_by(EmailTemplateVersion.created_at.desc())
        .limit(25).all()
    )
    names = dict(
        db.query(User.id, User.name)
        .filter(User.id.in_([r.saved_by_id for r in rows if r.saved_by_id])).all()
    ) if rows else {}
    return [{
        "id": r.id,
        "subject_tmpl": r.subject_tmpl, "heading_tmpl": r.heading_tmpl,
        "lead_tmpl": r.lead_tmpl, "note_label": r.note_label, "cta_label": r.cta_label,
        "replaced_by_name": names.get(r.saved_by_id),
        "created_at": r.created_at,
    } for r in rows]


@router.post("/templates/{kind}/versions/{version_id}/restore")
def restore_template_version(
    kind: str, version_id: str,
    db: Session = Depends(get_db), current: dict = Depends(require_admin),
):
    """Put an earlier version back. The current text is archived first, so a
    restore is itself undoable."""
    kd = REGISTRY.get(kind)
    if kd is None:
        raise HTTPException(status_code=404, detail="Unknown notification kind")
    if not kd.editable:
        raise HTTPException(status_code=409, detail=kd.not_editable_reason or "Not editable.")
    v = db.query(EmailTemplateVersion).filter(
        EmailTemplateVersion.id == version_id, EmailTemplateVersion.kind == kind,
    ).first()
    if v is None:
        raise HTTPException(status_code=404, detail="Version not found")
    row = db.query(EmailTemplateOverride).filter(EmailTemplateOverride.kind == kind).first()
    if row is not None:
        _archive(db, row, current["id"])
    else:
        row = EmailTemplateOverride(kind=kind)
        db.add(row)
    for f in TEMPLATE_FIELDS:
        setattr(row, f, getattr(v, f))
    row.updated_by_id = current["id"]
    db.commit()
    return _template_payload(db, kind)


class PreviewBody(TemplatePatch):
    pass


def _render_preview(db: Session, kind: str, draft: dict) -> dict:
    """Render the branded email with sample data, applying unsaved draft fields
    on top of the current effective template."""
    kd = REGISTRY[kind]
    merged = get_effective_template(db, kind)
    for f, v in draft.items():
        if v:
            merged[f] = v
    ctx = dict(kd.sample_context)
    from app.services.notification_settings import _render  # sandboxed
    try:
        subject = _render(merged.get("subject_tmpl"), ctx) or kd.label
        heading = _render(merged.get("heading_tmpl"), ctx) or kd.label
        lead = _render(merged.get("lead_tmpl"), ctx)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Render failed: {e}")
    note = ctx.get("manager_note") if "manager_note" in (kd.placeholders or {}) else None
    stat = None
    if kd.stat_key and ctx.get(kd.stat_key) not in (None, ""):
        stat = (str(ctx[kd.stat_key]), kd.stat_label or kd.stat_key)
    fe = get_settings().frontend_url.rstrip("/")
    # Detail rows from the registry when the kind declares them; the
    # timesheets special case stays as the fallback for that module.
    details = kd.sample_details or (
        [("Week", ctx.get("week", "—")), ("Total hours", ctx.get("total_hours", "—"))]
        if kd.module == "timesheets" else None
    )
    # Preview with the kind's real audience — a candidate email previewed with
    # the internal prefs footer shows the admin something no recipient gets.
    external = kd.audience in ("vendor", "candidate")
    html, text = render_notification(
        audience=kd.audience,
        heading=heading, lead=lead,
        details=details,
        note=note, note_label=merged.get("note_label") or "Note",
        cta_url=f"{fe}/admin", cta_label=merged.get("cta_label") or "Open in Acme",
        recipient_name="Preview User",
        prefs_url=f"{fe}/admin/settings/notifications",
        sender_name="Priya Sharma" if external else None,
        sender_email="hr@example.com" if external else None,
        unsubscribe_url="#unsubscribe-preview" if external else None,
        tone=kd.tone, badge=kd.badge, kind_label=kd.label, stat=stat,
    )
    return {"subject": subject, "html": html, "text": text, "audience": kd.audience}


@router.get("/templates-gallery")
def templates_gallery(db: Session = Depends(get_db), _: dict = Depends(require_admin)):
    """Every curated kind rendered with its sample data — the browser version
    of scripts/preview_emails.py, so 'what do our emails look like' is a page,
    not a script run. Distinct path on purpose: /templates/gallery would be
    swallowed by /templates/{kind}. A kind that fails to render is reported,
    not fatal — one broken override shouldn't blank the whole wall."""
    out = []
    for kd in REGISTRY.values():
        if not kd.subject_tmpl:
            continue
        try:
            r = _render_preview(db, kd.kind, {})
        except HTTPException as e:
            out.append({"kind": kd.kind, "label": kd.label, "module": kd.module,
                        "audience": kd.audience, "error": str(e.detail)})
            continue
        out.append({"kind": kd.kind, "label": kd.label, "module": kd.module,
                    "audience": kd.audience, "subject": r["subject"], "html": r["html"]})
    return out


@router.post("/templates/{kind}/preview")
def preview_template(
    kind: str, data: PreviewBody,
    db: Session = Depends(get_db), _: dict = Depends(require_admin),
):
    if kind not in REGISTRY:
        raise HTTPException(status_code=404, detail="Unknown notification kind")
    return _render_preview(db, kind, data.model_dump(exclude_none=True))


@router.post("/templates/{kind}/test-send")
def test_send_template(
    kind: str, data: PreviewBody,
    db: Session = Depends(get_db), current: dict = Depends(require_admin),
):
    if kind not in REGISTRY:
        raise HTTPException(status_code=404, detail="Unknown notification kind")
    rendered = _render_preview(db, kind, data.model_dump(exclude_none=True))
    if not current.get("email"):
        raise HTTPException(status_code=400, detail="Your account has no email address")
    queue_email(
        db, kind=kind, to_email=current["email"],
        subject=f"[TEST] {rendered['subject']}",
        html=rendered["html"], text=rendered["text"], user_id=current["id"],
    )
    db.commit()
    return {"queued": True, "to": current["email"], "note": "Delivered by the outbox drain within a minute."}


# ── Email log (outbox) ──────────────────────────────────────────────────────

@router.get("/outbox")
def list_outbox(
    status: Optional[str] = Query(default=None),
    kind: Optional[str] = Query(default=None),
    recipient: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db), _: dict = Depends(require_admin),
):
    q = db.query(EmailOutbox)
    if status:
        q = q.filter(EmailOutbox.status == status)
    if kind:
        q = q.filter(EmailOutbox.kind == kind)
    if recipient:
        q = q.filter(EmailOutbox.recipient.ilike(f"%{recipient}%"))
    total = q.count()
    rows = q.order_by(EmailOutbox.created_at.desc()).offset(offset).limit(limit).all()
    return {
        "total": total,
        "rows": [{
            "id": r.id, "kind": r.kind, "recipient": r.recipient, "subject": r.subject,
            "status": r.status, "attempts": r.attempts, "last_error": r.last_error,
            "is_digest": r.is_digest, "created_at": r.created_at, "sent_at": r.sent_at,
        } for r in rows],
    }


@router.get("/outbox/{row_id}")
def get_outbox_row(row_id: str, db: Session = Depends(get_db), _: dict = Depends(require_admin)):
    r = db.query(EmailOutbox).filter(EmailOutbox.id == row_id).first()
    if r is None:
        raise HTTPException(status_code=404, detail="Not found")
    return {
        "id": r.id, "kind": r.kind, "recipient": r.recipient, "subject": r.subject,
        "status": r.status, "attempts": r.attempts, "last_error": r.last_error,
        "ses_message_id": r.ses_message_id, "reply_to": r.reply_to, "is_digest": r.is_digest,
        "created_at": r.created_at, "scheduled_at": r.scheduled_at, "sent_at": r.sent_at,
        "html_body": r.html_body, "text_body": r.text_body,
    }


@router.post("/outbox/{row_id}/retry")
def retry_outbox_row(row_id: str, db: Session = Depends(get_db), _: dict = Depends(require_admin)):
    r = db.query(EmailOutbox).filter(EmailOutbox.id == row_id).first()
    if r is None:
        raise HTTPException(status_code=404, detail="Not found")
    if r.status not in ("failed", "skipped", "suppressed"):
        raise HTTPException(status_code=400, detail=f"Row is {r.status} — only failed/skipped/suppressed rows can be retried")
    r.status = "pending"
    r.attempts = 0
    r.last_error = None
    r.scheduled_at = datetime.now(timezone.utc)
    db.commit()
    return {"id": r.id, "status": "pending"}


# ── Suppressions ────────────────────────────────────────────────────────────

@router.get("/suppressions")
def list_suppressions(db: Session = Depends(get_db), _: dict = Depends(require_admin)):
    rows = db.query(EmailSuppression).order_by(EmailSuppression.created_at.desc()).limit(500).all()
    return [{
        "id": s.id, "email": s.email, "reason": s.reason,
        "detail": s.detail, "created_at": s.created_at,
    } for s in rows]


class SuppressionAdd(BaseModel):
    email: str
    detail: Optional[str] = None


@router.post("/suppressions")
def add_suppression(data: SuppressionAdd, db: Session = Depends(get_db), _: dict = Depends(require_admin)):
    email = data.email.strip().lower()
    if not email or "@" not in email:
        raise HTTPException(status_code=400, detail="Invalid email")
    if db.query(EmailSuppression.id).filter(EmailSuppression.email == email).first():
        raise HTTPException(status_code=409, detail="Already suppressed")
    db.add(EmailSuppression(email=email, reason="manual", detail=data.detail))
    db.commit()
    return {"ok": True}


@router.delete("/suppressions/{sup_id}")
def remove_suppression(sup_id: str, db: Session = Depends(get_db), _: dict = Depends(require_admin)):
    n = db.query(EmailSuppression).filter(EmailSuppression.id == sup_id).delete()
    db.commit()
    if not n:
        raise HTTPException(status_code=404, detail="Not found")
    return {"ok": True}
