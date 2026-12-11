"""In-app signing: stamp a typed name + drawn signature PNG onto a template
PDF, hash the result, and persist as both an `OnboardingSignature` audit row
and an `OnboardingDocument` (auto-approved) so the existing review/download
plumbing keeps working.

Design notes:
  • The unsigned template PDF lives in S3 at `template.signing_template_s3_key`.
    We fetch it on every signing — never trust client-supplied bytes.
  • The signature image and the typed name are stamped onto the LAST page of
    the template at a fixed location (bottom-left). The shipped dummy PDFs
    reserve a sign block there; if a real template has the sign block
    elsewhere, the template author should align it. (Phase 2 keeps stamping
    simple — anchored positioning is a Phase 5 polish.)
  • We hash both the unsigned PDF and the signed PDF (SHA-256) so a later
    audit can prove which template was used and that the signed result wasn't
    swapped.
  • Re-signing produces a fresh (signature, document) pair; old rows stay for
    audit. The existing versioning on OnboardingDocument handles supersession.
"""
from __future__ import annotations

import base64
import hashlib
import io
import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as rl_canvas
from pypdf import PdfReader, PdfWriter
from sqlalchemy.orm import Session

from app.models.onboarding import (
    Onboarding, OnboardingDocTemplate, OnboardingDocument, OnboardingSignature,
)
from app.services import s3 as s3svc
from app.services.onboarding import log_step, maybe_advance_after_doc_change


log = logging.getLogger(__name__)


def _decode_png_data_url(data_url: str) -> bytes:
    """Accepts either a `data:image/png;base64,...` URL or a bare base64 string.
    Returns the raw PNG bytes. Validates the magic header so we don't write
    junk into S3."""
    payload = data_url
    if "," in payload and payload.lstrip().lower().startswith("data:"):
        payload = payload.split(",", 1)[1]
    try:
        raw = base64.b64decode(payload, validate=False)
    except Exception as e:
        raise ValueError(f"signature_png_data_url is not valid base64: {e}")
    # PNG magic: 89 50 4E 47 0D 0A 1A 0A
    if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("signature_png_data_url is not a PNG image")
    return raw


def _make_signature_overlay(
    page_w: float, page_h: float,
    *,
    typed_name: str,
    signature_png: bytes,
    signed_at: datetime,
) -> bytes:
    """Build a single-page PDF with the typed name + signature image positioned
    over the template's sign block. Caller merges this on top of the last page
    of the template via pypdf's `merge_page`."""
    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=(page_w, page_h))

    # The sign-block uses `page-break-before: always` so it always starts at
    # the top of its own page. WeasyPrint places the block near the top with
    # 22mm page margin + 10mm padding-top.
    #
    # In ReportLab y=0 is the bottom of the page, so we work down from the top:
    #   top of page           = page_h
    #   page margin           = 22mm
    #   sign-block padding    = 10mm
    #   "Signed by candidate" label height ≈ 6mm
    #   "Name: ..." line      ≈ +7mm below label  → y_name
    #   sign box top          ≈ +5mm below name   → y_box_top (box is 20mm tall)
    #   date line             ≈ +5mm below box    → y_date
    margin = 22 * mm
    top = page_h - margin - 10 * mm   # top of sign-block content area

    y_name   = top - 14 * mm          # "Name: Sarthak Khurana" line
    y_box_top = y_name - 7 * mm       # top of 20mm sign box
    y_date   = y_box_top - 22 * mm    # "Signed on:" line

    # Typed name (fills the "Name: ___" line)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(margin + 16 * mm, y_name, typed_name)

    # Drawn signature image — fit into the 64x20mm box
    try:
        from reportlab.lib.utils import ImageReader
        img = ImageReader(io.BytesIO(signature_png))
        box_w, box_h = 64 * mm, 20 * mm
        c.drawImage(
            img,
            margin, y_box_top - box_h,
            width=box_w, height=box_h,
            preserveAspectRatio=True, mask="auto",
        )
    except Exception as e:
        log.warning("Falling back to text signature: %s", e)
        c.setFont("Helvetica-Oblique", 14)
        c.drawString(margin, y_box_top - 12 * mm, typed_name)

    # Date
    c.setFont("Helvetica", 10)
    c.drawString(
        margin + 18 * mm, y_date,
        signed_at.astimezone(timezone.utc).strftime("%d %b %Y, %H:%M UTC"),
    )

    c.save()
    return buf.getvalue()


def stamp_signature_onto_pdf(
    unsigned_pdf: bytes,
    *,
    typed_name: str,
    signature_png: bytes,
    signed_at: datetime,
) -> bytes:
    """Return new PDF bytes with the signature stamped on the last page."""
    reader = PdfReader(io.BytesIO(unsigned_pdf))
    if not reader.pages:
        raise ValueError("Template PDF has no pages")

    last_idx = len(reader.pages) - 1
    last_page = reader.pages[last_idx]
    # Page dimensions come from the MediaBox.
    mbox = last_page.mediabox
    page_w = float(mbox.width)
    page_h = float(mbox.height)

    overlay_pdf = _make_signature_overlay(
        page_w, page_h,
        typed_name=typed_name,
        signature_png=signature_png,
        signed_at=signed_at,
    )
    overlay_reader = PdfReader(io.BytesIO(overlay_pdf))
    last_page.merge_page(overlay_reader.pages[0])

    writer = PdfWriter()
    for p in reader.pages:
        writer.add_page(p)

    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def sign_document(
    db: Session,
    ob: Onboarding,
    template: OnboardingDocTemplate,
    *,
    signer_user_id: str,
    typed_name: str,
    signature_png: bytes,
    signer_ip: Optional[str],
    user_agent: Optional[str],
) -> tuple[OnboardingSignature, OnboardingDocument]:
    """End-to-end: fetch unsigned PDF, stamp, upload signed PDF + raw signature
    PNG to S3, write audit + document rows, mark as approved.

    The OnboardingDocument is created with status=approved because the signing
    event IS the approval — there's no further review to do on a signature.

    PDF source resolution:
      • Jinja-registered templates (offer/NDA/MSA/BGV consent): use the
        per-candidate PDF written to s3://.../signables/{code}.pdf by the
        most recent `sign/prepare` call. We re-fetch it instead of regenerating
        so the signed-on-record bytes match exactly what the candidate
        previewed in the modal.
      • Legacy `inapp_signable` templates with a static `signing_template_s3_key`:
        unchanged.
    """
    if not template.inapp_signable:
        raise ValueError(f"Template '{template.code}' is not configured for in-app signing")

    # Resolve the unsigned PDF location. Per-candidate generated PDFs live
    # at a stable key; legacy static templates use the column on the template
    # row. NEVER trust client bytes.
    from app.services.signing_templates import get_schema
    if get_schema(template.code) is not None:
        unsigned_key = f"onboarding/{ob.id}/signables/{template.code}.pdf"
    elif template.signing_template_s3_key:
        unsigned_key = template.signing_template_s3_key
    else:
        raise ValueError(f"No source PDF available for template '{template.code}'")

    try:
        unsigned_pdf = s3svc.get_object_bytes(unsigned_key)
    except Exception:
        raise ValueError(
            "The unsigned document hasn't been prepared yet. "
            "Open the document preview before signing so it can be generated."
        )
    unsigned_hash = hashlib.sha256(unsigned_pdf).hexdigest()

    # 2. Stamp.
    signed_at = datetime.now(timezone.utc)
    signed_pdf = stamp_signature_onto_pdf(
        unsigned_pdf,
        typed_name=typed_name,
        signature_png=signature_png,
        signed_at=signed_at,
    )
    signed_hash = hashlib.sha256(signed_pdf).hexdigest()

    # 3. Persist artefacts to S3.
    sig_id = str(uuid.uuid4())
    signed_key = f"onboarding/{ob.id}/signed/{template.code}/{sig_id}.pdf"
    signature_png_key = f"onboarding/{ob.id}/signed/{template.code}/{sig_id}.png"
    s3svc.put_object_bytes(signed_key, signed_pdf, content_type="application/pdf")
    s3svc.put_object_bytes(signature_png_key, signature_png, content_type="image/png")

    # 4. Supersede the previous current document on this template, if any.
    prev = (
        db.query(OnboardingDocument)
        .filter(
            OnboardingDocument.onboarding_id == ob.id,
            OnboardingDocument.template_id == template.id,
            OnboardingDocument.current == True,  # noqa: E712
        )
        .first()
    )
    version = 1
    if prev:
        prev.current = False
        if prev.status not in ("approved",):
            prev.status = "superseded"
        version = (prev.version or 1) + 1

    # 5. Write the OnboardingDocument (signed PDF) — auto-approved.
    filename = f"{template.code}_signed_{signed_at.strftime('%Y%m%d_%H%M%S')}.pdf"
    doc = OnboardingDocument(
        onboarding_id=ob.id,
        template_id=template.id,
        version=version,
        current=True,
        s3_key=signed_key,
        filename=filename,
        content_type="application/pdf",
        size=len(signed_pdf),
        uploaded_by_id=signer_user_id,
        status="approved",
        reviewer_id=signer_user_id,
        reviewed_at=signed_at,
        review_note="Signed in-app",
    )
    db.add(doc)
    db.flush()

    # 6. Write the audit row.
    signature = OnboardingSignature(
        id=sig_id,
        onboarding_id=ob.id,
        template_id=template.id,
        document_id=doc.id,
        signer_user_id=signer_user_id,
        typed_name=typed_name.strip(),
        signature_png_s3_key=signature_png_key,
        unsigned_pdf_sha256=unsigned_hash,
        signed_pdf_sha256=signed_hash,
        signed_pdf_s3_key=signed_key,
        signer_ip=signer_ip,
        user_agent=(user_agent or "")[:1000] or None,
        signed_at=signed_at,
    )
    db.add(signature)
    db.flush()

    # 7. Audit log step + maybe advance onboarding status.
    log_step(
        db, ob.id, "doc_uploaded", signer_user_id,
        note=f"In-app signature: {template.name}",
        diff={
            "template_id": template.id,
            "document_id": doc.id,
            "signature_id": signature.id,
            "via": "inapp_signature",
        },
    )
    log_step(
        db, ob.id, "doc_approved", signer_user_id,
        note="Auto-approved on signing",
        diff={"document_id": doc.id, "template_id": template.id, "action": "approve"},
    )
    maybe_advance_after_doc_change(db, ob, signer_user_id)

    return signature, doc
