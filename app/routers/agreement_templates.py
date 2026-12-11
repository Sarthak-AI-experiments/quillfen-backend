"""Admin management of the blank NDA / MSA / SOW templates.

Admin-uploaded rather than shipped in the repo: these are legal documents that
get revised, and legal should not need a deploy to change a clause.

Uploading a new template for a kind supersedes the previous one — the old row
stays, deactivated, because a SOW generated last month came from whatever the
template said then and that has to stay answerable.
"""
import io
import logging
from typing import List

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.auth.permissions import require
from app.database import get_db
from app.models.agreement_template import AgreementTemplate, TEMPLATE_KINDS
from app.models.user import User
from app.schemas.vendor_share import (
    AgreementTemplateOut, AgreementTemplateRegister, VendorTemplateStatus,
    TemplateContent, TemplateSave, TemplateBlock,
)
from app.services import agreements as agr
from app.services import s3 as s3svc
from app.services import template_edit as tpl_edit
from app.services.activity import log as log_activity

router = APIRouter(prefix="/agreement-templates", tags=["Agreements"])
log = logging.getLogger(__name__)


def _out(
    db: Session, t: AgreementTemplate,
    unknown: List[str] | None = None, lost: List[str] | None = None,
) -> AgreementTemplateOut:
    name = (
        db.query(User.name).filter(User.id == t.uploaded_by_id).scalar()
        if t.uploaded_by_id else None
    )
    return AgreementTemplateOut(
        id=t.id, kind=t.kind, name=t.name, description=t.description,
        filename=t.filename, version=t.version, active=t.active,
        uploaded_by_name=name, created_at=t.created_at,
        unknown_placeholders=unknown or [],
        lost_placeholders=lost or [],
        vendor_company_id=t.vendor_company_id,
    )


@router.get("", response_model=List[AgreementTemplateOut])
def list_templates(
    vendor_id: str | None = None,
    db: Session = Depends(get_db),
    current: dict = Depends(require("settings", "view")),
):
    q = db.query(AgreementTemplate).filter(AgreementTemplate.deleted_at.is_(None))
    if vendor_id:
        q = q.filter(AgreementTemplate.vendor_company_id == vendor_id)
    else:
        # The Settings-style list is about the system defaults; a vendor's own
        # template belongs on that vendor's record, not in a global list.
        q = q.filter(AgreementTemplate.vendor_company_id.is_(None))
    rows = q.order_by(AgreementTemplate.kind, AgreementTemplate.version.desc()).all()
    return [_out(db, r) for r in rows]


@router.post("", response_model=AgreementTemplateOut)
def register_template(
    body: AgreementTemplateRegister,
    db: Session = Depends(get_db),
    current: dict = Depends(require("settings", "edit")),
):
    """Register an uploaded .docx as the active template for its kind."""
    if body.kind not in TEMPLATE_KINDS:
        raise HTTPException(status_code=400, detail=f"Unknown template kind: {body.kind}")
    head = s3svc.head_object(body.s3_key)
    if not head:
        raise HTTPException(status_code=400, detail="That upload did not complete")

    # Check it before it becomes the live template: a placeholder the app
    # cannot fill renders BLANK, so the first anyone would know is a contract
    # with a gap in it.
    unknown: List[str] = []
    lost: List[str] = []
    try:
        blob = s3svc.get_object_bytes(body.s3_key)
        sample = _sample_context(body.kind)
        unknown = agr.missing_placeholders(blob, sample)
        if body.vendor_company_id:
            # Someone edited the standard template in Word. Word autocorrect
            # mangles {{ vendor_name }} into smart quotes and a deleted clause
            # takes its placeholder with it — neither raises, so check.
            lost = agr.lost_placeholders(db, body.kind, blob)
    except Exception:
        log.exception("could not inspect uploaded template %s", body.s3_key)

    # Only supersede within the same scope: uploading a custom template for
    # one vendor must not deactivate the system default everyone else uses.
    scope = (
        AgreementTemplate.vendor_company_id == body.vendor_company_id
        if body.vendor_company_id
        else AgreementTemplate.vendor_company_id.is_(None)
    )
    prior = (
        db.query(AgreementTemplate)
        .filter(
            AgreementTemplate.kind == body.kind,
            scope,
            AgreementTemplate.deleted_at.is_(None),
        )
        .all()
    )
    for p in prior:
        p.active = False  # superseded, not deleted — history stays answerable

    row = AgreementTemplate(
        kind=body.kind, vendor_company_id=body.vendor_company_id,
        name=body.name, description=body.description,
        s3_key=body.s3_key, filename=body.filename,
        uploaded_by_id=current["id"],
        version=max([p.version for p in prior], default=0) + 1,
        active=True,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _out(db, row, unknown, lost)


@router.delete("/{template_id}")
def delete_template(
    template_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("settings", "edit")),
):
    row = (
        db.query(AgreementTemplate)
        .filter(AgreementTemplate.id == template_id, AgreementTemplate.deleted_at.is_(None))
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Template not found")
    from datetime import datetime, timezone

    row.deleted_at = datetime.now(timezone.utc)
    row.active = False
    db.commit()
    return {"ok": True}


@router.get("/vendor/{vendor_id}", response_model=List[VendorTemplateStatus])
def vendor_template_status(
    vendor_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "view")),
):
    """Which template this vendor uses for each kind — their own, or the
    standard one."""
    out: List[VendorTemplateStatus] = []
    for kind in TEMPLATE_KINDS:
        own = agr.custom_template(db, kind, vendor_id)
        if own:
            lost: List[str] = []
            try:
                lost = agr.lost_placeholders(db, kind, s3svc.get_object_bytes(own.s3_key))
            except Exception:
                log.exception("could not re-check custom %s template", kind)
            out.append(VendorTemplateStatus(
                kind=kind, using="custom", name=own.name, filename=own.filename,
                updated_at=own.updated_at, lost_placeholders=lost,
            ))
            continue
        base = agr.default_template(db, kind)
        out.append(VendorTemplateStatus(
            kind=kind,
            using="default" if base else "none",
            name=base.name if base else None,
            filename=base.filename if base else None,
            updated_at=base.updated_at if base else None,
        ))
    return out


@router.delete("/vendor/{vendor_id}/{kind}")
def reset_vendor_template(
    vendor_id: str,
    kind: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "edit")),
):
    """Drop this vendor's custom template so they fall back to the standard.

    The default is never touched by customising, so this is simply removing
    the override — there is nothing to restore.
    """
    if kind not in TEMPLATE_KINDS:
        raise HTTPException(status_code=400, detail=f"Unknown template kind: {kind}")
    rows = (
        db.query(AgreementTemplate)
        .filter(
            AgreementTemplate.kind == kind,
            AgreementTemplate.vendor_company_id == vendor_id,
            AgreementTemplate.deleted_at.is_(None),
        )
        .all()
    )
    if not rows:
        raise HTTPException(status_code=404, detail="This vendor has no custom template")
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    for r in rows:
        r.deleted_at = now
        r.active = False
    db.commit()
    return {"ok": True, "using": "default"}


@router.get("/download/{kind}")
def download_template(
    kind: str,
    vendor_id: str | None = None,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "view")),
):
    """A link to the template that applies — the starting point for editing.

    Handing someone the CURRENT file matters: they edit a document that
    already has the placeholders in it, instead of pasting them into a raw
    contract and getting the spelling wrong.
    """
    if kind not in TEMPLATE_KINDS:
        raise HTTPException(status_code=400, detail=f"Unknown template kind: {kind}")
    row = agr.active_template(db, kind, vendor_id)
    if not row:
        raise HTTPException(status_code=404, detail=f"No {kind.upper()} template uploaded yet")
    return {"url": s3svc.presign_get(row.s3_key, row.filename), "filename": row.filename}


@router.get("/preview/{kind}")
def preview_template(
    kind: str,
    vendor_id: str | None = None,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "view")),
):
    """The template rendered with sample data, as readable HTML.

    Shows what a GENERATED document looks like rather than the blank — which
    is the thing worth reviewing, because it proves the placeholders actually
    land where they should. A blank template only tells you the file exists.

    Deliberately server-side: the browser has no .docx renderer, and shipping
    one would be a large dependency for a read-only view when python-docx is
    already here.
    """
    if kind not in TEMPLATE_KINDS:
        raise HTTPException(status_code=400, detail=f"Unknown template kind: {kind}")
    row = agr.active_template(db, kind, vendor_id)
    if not row:
        raise HTTPException(status_code=404, detail=f"No {kind.upper()} template uploaded yet")

    ctx = _sample_context(kind)
    try:
        blob = s3svc.get_object_bytes(row.s3_key)
        rendered = agr.render_template(blob, ctx)
        html = _docx_to_html(rendered)
        used = agr.placeholders_in(blob)
    except Exception:
        log.exception("could not preview %s template", kind)
        raise HTTPException(status_code=500, detail="Could not render that template")

    # Each placeholder with the sample value it produced, so "which variable
    # put that there?" is answerable while looking at the document. `used`
    # separates what this template actually references from what is merely
    # available — the latter matters when someone is editing.
    variables = [
        {
            **f,
            "sample": str(ctx.get(f["name"], "")),
            "used": f["name"] in used,
        }
        for f in agr.fields_for(kind)
    ]
    return {
        "html": html,
        "name": row.name,
        "filename": row.filename,
        "version": row.version,
        "is_custom": row.vendor_company_id is not None,
        "sample": True,
        "variables": variables,
    }


def _docx_to_html(blob: bytes) -> str:
    """The document as HTML, keeping the structure that makes it a document.

    mammoth maps Word's own semantics — heading styles, numbering definitions,
    bold runs, tables — onto real HTML. The hand-rolled version this replaced
    emitted flat <p> tags, so a contract with 22 headings and 43 numbered
    clauses previewed as an undifferentiated wall of text.

    Read-only. HTML cannot round-trip back to .docx without losing Word's
    numbering (the numbers are a definition, not text), so this is for looking
    at, never for saving.
    """
    import mammoth

    try:
        result = mammoth.convert_to_html(io.BytesIO(blob))
        return result.value
    except Exception:
        log.exception("mammoth could not convert the document")
        # A preview is worth degrading rather than failing: fall back to plain
        # paragraphs so someone can still read the text.
        from html import escape

        from docx import Document as Docx

        d = Docx(io.BytesIO(blob))
        return "\n".join(
            f"<p>{escape(p.text)}</p>" for p in d.paragraphs if p.text.strip()
        )


# ── Editing ─────────────────────────────────────────────────────────────────
# One draft per kind that saving overwrites, and publishing mints a numbered
# version (Satish, 2026-08-29). Versions exist only for PUBLISHED templates, so
# editing mid-sentence does not fill the history with keystrokes.

def _draft_for(db: Session, kind: str, vendor_id: str | None = None):
    return (
        db.query(AgreementTemplate)
        .filter(
            AgreementTemplate.kind == kind,
            AgreementTemplate.state == "draft",
            AgreementTemplate.vendor_company_id == vendor_id
            if vendor_id else AgreementTemplate.vendor_company_id.is_(None),
            AgreementTemplate.deleted_at.is_(None),
        )
        .order_by(AgreementTemplate.updated_at.desc())
        .first()
    )


@router.get("/content/{kind}", response_model=TemplateContent)
def template_content(
    kind: str,
    vendor_id: str | None = None,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "view")),
):
    """The editable text — the draft if one exists, else what is published."""
    if kind not in TEMPLATE_KINDS:
        raise HTTPException(status_code=400, detail=f"Unknown template kind: {kind}")
    published = agr.active_template(db, kind, vendor_id)
    draft = _draft_for(db, kind, vendor_id)
    row = draft or published
    if not row:
        raise HTTPException(status_code=404, detail=f"No {kind.upper()} template yet")

    try:
        blob = s3svc.get_object_bytes(row.s3_key)
        blocks = tpl_edit.extract_blocks(blob)
        dropped = (
            tpl_edit.dropped_placeholders(s3svc.get_object_bytes(published.s3_key), blob)
            if draft and published else []
        )
    except Exception:
        log.exception("could not read %s template for editing", kind)
        raise HTTPException(status_code=500, detail="Could not open that template")

    return TemplateContent(
        kind=kind, state=row.state, version=row.version, name=row.name,
        blocks=[TemplateBlock(**b) for b in blocks],
        has_draft=bool(draft),
        published_version=published.version if published else None,
        dropped_placeholders=dropped,
    )


@router.put("/content/{kind}", response_model=TemplateContent)
def save_draft(
    kind: str,
    body: TemplateSave,
    vendor_id: str | None = None,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "edit")),
):
    """Save the working copy. Overwrites the draft — no version is minted.

    The draft always starts from the PUBLISHED file, so a save applies the
    edit to the approved document rather than compounding on an earlier draft
    and drifting.
    """
    if kind not in TEMPLATE_KINDS:
        raise HTTPException(status_code=400, detail=f"Unknown template kind: {kind}")
    published = agr.active_template(db, kind, vendor_id)
    if not published:
        raise HTTPException(status_code=400, detail=f"No {kind.upper()} template to edit yet")

    try:
        base = s3svc.get_object_bytes(published.s3_key)
        edited = tpl_edit.apply_blocks(base, [b.model_dump() for b in body.blocks])
        key = s3svc.make_key("agreement-template-draft", f"{kind}-{vendor_id or 'default'}", published.filename)
        s3svc.put_object_bytes(key, edited)
    except Exception:
        log.exception("could not save %s draft", kind)
        raise HTTPException(status_code=500, detail="Could not save that draft")

    draft = _draft_for(db, kind, vendor_id)
    if draft:
        draft.s3_key = key
        draft.uploaded_by_id = current["id"]
    else:
        db.add(AgreementTemplate(
            kind=kind, vendor_company_id=vendor_id,
            name=published.name, description=published.description,
            s3_key=key, filename=published.filename,
            uploaded_by_id=current["id"],
            state="draft", version=published.version, active=False,
        ))
    db.commit()
    return template_content(kind, vendor_id=vendor_id, db=db, current=current)


@router.post("/content/{kind}/publish", response_model=AgreementTemplateOut)
def publish_draft(
    kind: str,
    vendor_id: str | None = None,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "edit")),
):
    """Turn the draft into a new published version.

    This is where a version is minted — never on a save. Documents generated
    from now on use this one; earlier versions keep their files so a contract
    issued last month can still be traced to what produced it.
    """
    if kind not in TEMPLATE_KINDS:
        raise HTTPException(status_code=400, detail=f"Unknown template kind: {kind}")
    draft = _draft_for(db, kind, vendor_id)
    if not draft:
        raise HTTPException(status_code=400, detail="There is nothing to publish")

    prior = (
        db.query(AgreementTemplate)
        .filter(
            AgreementTemplate.kind == kind,
            AgreementTemplate.state == "published",
            AgreementTemplate.vendor_company_id == vendor_id
            if vendor_id else AgreementTemplate.vendor_company_id.is_(None),
            AgreementTemplate.deleted_at.is_(None),
        )
        .all()
    )
    for prev in prior:
        prev.active = False  # superseded — the file stays for revert

    draft.state = "published"
    draft.version = max([p.version for p in prior], default=0) + 1
    draft.active = True
    log_activity(
        db, entity_type="company", entity_id=vendor_id or "system",
        action="template_published", actor_id=current["id"],
        payload={"kind": kind, "version": draft.version},
    )
    db.commit()
    db.refresh(draft)
    return _out(db, draft)


@router.delete("/content/{kind}/draft")
def discard_draft(
    kind: str,
    vendor_id: str | None = None,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "edit")),
):
    """Throw the working copy away. What is published is untouched."""
    draft = _draft_for(db, kind, vendor_id)
    if not draft:
        raise HTTPException(status_code=404, detail="No draft to discard")
    from datetime import datetime, timezone

    draft.deleted_at = datetime.now(timezone.utc)
    db.commit()
    return {"ok": True}


@router.post("/{template_id}/restore", response_model=AgreementTemplateOut)
def restore_version(
    template_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require("vendors", "edit")),
):
    """Make an earlier published version current again.

    Re-points rather than reconstructs: every published version kept its file,
    which is the whole reason for keeping them.
    """
    row = (
        db.query(AgreementTemplate)
        .filter(
            AgreementTemplate.id == template_id,
            AgreementTemplate.state == "published",
            AgreementTemplate.deleted_at.is_(None),
        )
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Version not found")

    siblings = (
        db.query(AgreementTemplate)
        .filter(
            AgreementTemplate.kind == row.kind,
            AgreementTemplate.state == "published",
            AgreementTemplate.vendor_company_id == row.vendor_company_id
            if row.vendor_company_id else AgreementTemplate.vendor_company_id.is_(None),
            AgreementTemplate.deleted_at.is_(None),
        )
        .all()
    )
    for s in siblings:
        s.active = False
    row.active = True
    log_activity(
        db, entity_type="company", entity_id=row.vendor_company_id or "system",
        action="template_restored", actor_id=current["id"],
        payload={"kind": row.kind, "version": row.version},
    )
    db.commit()
    db.refresh(row)
    return _out(db, row)


def _sample_context(kind: str) -> dict:
    """A fully-populated context, used only to find placeholders the app has no
    value for. Never rendered into a real document."""
    from datetime import date

    class _V:
        name = "Sample Vendor"
        city = "Pune"
        country = "India"
        hq_location = None
        payment_terms_days = 45

    if kind == "sow":
        return agr.sow_context(
            vendor=_V(), contractor_name="Sample Person", role="Sample Role",
            monthly_rate=100000, work_location="Pune",
            onboarding_date=date.today(), billing_start=date.today(),
            billing_end=date.today(), msa_date=date.today(),
        )
    return agr.vendor_context(_V(), agreement_date=date.today())
