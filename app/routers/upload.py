"""Generic upload presigner — files that aren't tied to a CRM entity (e.g. email attachments).
Files land under attachments/<uuid>-<filename> in S3.
"""
import uuid
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import Optional

from app.auth.jwt import get_current_user
from app.services import s3 as s3svc

router = APIRouter(prefix="/uploads", tags=["Uploads"])


class PresignRequest(BaseModel):
    filename: str
    content_type: Optional[str] = None


class PresignResponse(BaseModel):
    upload_url: str
    s3_key: str
    headers: dict


@router.post("/presign", response_model=PresignResponse)
def presign(body: PresignRequest, _: dict = Depends(get_current_user)):
    safe = body.filename.replace("/", "_").strip()
    key = f"attachments/{uuid.uuid4()}-{safe}"
    p = s3svc.presign_put(key, body.content_type)
    return PresignResponse(upload_url=p["upload_url"], s3_key=key, headers=p["headers"])


class AssetUrlResponse(BaseModel):
    url: str


@router.get("/asset-url", response_model=AssetUrlResponse)
def asset_url(key: str, _: dict = Depends(get_current_user)):
    """Presigned GET URL for an inline asset (e.g. an image embedded in
    rich-text content). Restricted to the generic-upload prefix so callers
    can't mint URLs for entity-scoped documents."""
    if not key.startswith("attachments/"):
        raise HTTPException(status_code=400, detail="Invalid asset key")
    return AssetUrlResponse(url=s3svc.presign_get_asset(key))
