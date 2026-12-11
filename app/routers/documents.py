from datetime import datetime, timezone
from typing import List
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.auth.jwt import get_current_user, require_non_candidate
from app.models.document import Document
from app.services.candidate_duplicates import sha256_of_s3_object
from app.services import s3
from app.services.activity import log as log_activity
from app.schemas.document import (
    PresignRequest,
    PresignResponse,
    DocumentRegister,
    DocumentOut,
    DownloadUrlResponse,
)

router = APIRouter(prefix="/documents", tags=["Documents"])


def _to_out(d: Document) -> DocumentOut:
    return DocumentOut(
        id=d.id,
        entity_type=d.entity_type,
        entity_id=d.entity_id,
        comment_id=d.comment_id,
        name=d.name,
        s3_key=d.s3_key,
        content_type=d.content_type,
        size_bytes=d.size_bytes,
        uploaded_by=d.uploaded_by,
        created_at=d.created_at,
    )


@router.post("/presign", response_model=PresignResponse)
def presign(
    body: PresignRequest,
    _: dict = Depends(require_non_candidate),
):
    key = s3.make_key(body.entity_type, body.entity_id, body.filename)
    p = s3.presign_put(key, body.content_type)
    return PresignResponse(upload_url=p["upload_url"], s3_key=key, headers=p["headers"])


@router.post("", response_model=DocumentOut)
def register(
    body: DocumentRegister,
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    head = s3.head_object(body.s3_key)
    if head is None:
        raise HTTPException(status_code=400, detail="File not found in storage; upload it first")
    size = body.size_bytes or head.get("ContentLength")
    ctype = body.content_type or head.get("ContentType")

    d = Document(
        entity_type=body.entity_type,
        entity_id=body.entity_id,
        comment_id=body.comment_id,
        name=body.name,
        s3_key=body.s3_key,
        content_type=ctype,
        size_bytes=size,
        uploaded_by=current["id"],
        # Only for candidate resumes: the hash is a duplicate signal, and
        # reading every uploaded file would be wasteful.
        content_sha256=(
            sha256_of_s3_object(body.s3_key) if body.entity_type == "candidate" else None
        ),
    )
    db.add(d)
    db.commit()
    db.refresh(d)
    log_activity(db, entity_type=d.entity_type, entity_id=d.entity_id,
                 action="document_uploaded", actor_id=current["id"],
                 payload={"document_id": d.id, "name": d.name, "size_bytes": d.size_bytes})
    return _to_out(d)


@router.get("", response_model=List[DocumentOut])
def list_(
    entity_type: str | None = Query(None),
    entity_id: str | None = Query(None),
    comment_id: str | None = Query(None),
    db: Session = Depends(get_db),
    _: dict = Depends(require_non_candidate),
):
    q = db.query(Document).filter(Document.deleted_at.is_(None))
    if comment_id:
        q = q.filter(Document.comment_id == comment_id)
    else:
        if not entity_type or not entity_id:
            raise HTTPException(status_code=400, detail="entity_type+entity_id or comment_id required")
        q = q.filter(Document.entity_type == entity_type, Document.entity_id == entity_id)
    rows = q.order_by(Document.created_at.desc()).all()
    return [_to_out(r) for r in rows]


@router.get("/{doc_id}/download", response_model=DownloadUrlResponse)
def download(
    doc_id: str,
    inline: bool = False,
    db: Session = Depends(get_db),
    _: dict = Depends(require_non_candidate),
):
    d = db.query(Document).filter(Document.id == doc_id, Document.deleted_at.is_(None)).first()
    if not d:
        raise HTTPException(status_code=404, detail="Document not found")
    if d.entity_type == "deployment":
        # client SOWs are confidential — only the deployment's own gated route may hand them out (2026-09-22)
        raise HTTPException(status_code=403, detail="SOWs are confidential — open them from the deployment with your access code")
    # inline=true → the browser renders it (in-app viewer); default stays a download
    return DownloadUrlResponse(url=s3.presign_get(d.s3_key, d.name, inline=inline))


@router.delete("/{doc_id}")
def delete(
    doc_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    d = db.query(Document).filter(Document.id == doc_id, Document.deleted_at.is_(None)).first()
    if not d:
        raise HTTPException(status_code=404, detail="Document not found")
    d.deleted_at = datetime.now(timezone.utc)
    db.commit()
    log_activity(db, entity_type=d.entity_type, entity_id=d.entity_id,
                 action="document_deleted", actor_id=current["id"],
                 payload={"document_id": d.id, "name": d.name})
    # Object stays in S3 for now; lifecycle policy will purge after 30 days.
    return {"ok": True}
