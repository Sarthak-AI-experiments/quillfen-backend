"""S3 client wrapper. Works with AWS S3 or any S3-compatible service (MinIO).

Browser uploads use presigned PUT URLs so the file never transits the API server.
Downloads use presigned GET URLs (short TTL).
"""
import uuid
from functools import lru_cache
from typing import Optional
import boto3
from botocore.config import Config

from app.config import get_settings

settings = get_settings()


@lru_cache
def _client(public: bool = False):
    """Internal client (server-side) vs public-endpoint client (presigned URLs)."""
    endpoint = settings.s3_public_endpoint_url if public else settings.s3_endpoint_url
    return boto3.client(
        "s3",
        region_name=settings.s3_region,
        endpoint_url=endpoint,
        aws_access_key_id=settings.s3_access_key,
        aws_secret_access_key=settings.s3_secret_key,
        config=Config(signature_version="s3v4"),
    )


def make_key(entity_type: str, entity_id: str, filename: str) -> str:
    safe = filename.replace("/", "_").strip()
    return f"{entity_type}/{entity_id}/{uuid.uuid4()}-{safe}"


def presign_put(s3_key: str, content_type: Optional[str], expires: int = 600) -> dict:
    params = {"Bucket": settings.s3_bucket, "Key": s3_key}
    if content_type:
        params["ContentType"] = content_type
    url = _client(public=True).generate_presigned_url(
        "put_object", Params=params, ExpiresIn=expires
    )
    headers = {"Content-Type": content_type} if content_type else {}
    return {"upload_url": url, "headers": headers}


def presign_get(s3_key: str, filename: str, expires: int = 600, inline: bool = False) -> str:
    """Attachment by default. `inline` = the in-app viewer: the browser renders the object with its OWN
    stored content type (PDF, image, docx…) instead of the forced application/pdf a download uses."""
    disposition = f'inline; filename="{filename}"' if inline else f'attachment; filename="{filename}"'
    params = {"Bucket": settings.s3_bucket, "Key": s3_key, "ResponseContentDisposition": disposition}
    if not inline:
        params["ResponseContentType"] = "application/pdf"
    return _client(public=True).generate_presigned_url("get_object", Params=params, ExpiresIn=expires)


def presign_get_asset(s3_key: str, expires: int = 3600) -> str:
    """Presigned GET for inline assets (e.g. rich-text images).

    Unlike ``presign_get`` (tuned for PDFs/certificates), this does not force a
    content type — S3 serves the object's stored content-type — and always uses
    inline disposition so the asset renders in an <img>/<iframe> rather than
    downloading.
    """
    return _client(public=True).generate_presigned_url(
        "get_object",
        Params={
            "Bucket": settings.s3_bucket,
            "Key": s3_key,
            "ResponseContentDisposition": "inline",
        },
        ExpiresIn=expires,
    )


def head_object(s3_key: str) -> Optional[dict]:
    try:
        return _client().head_object(Bucket=settings.s3_bucket, Key=s3_key)
    except Exception:
        return None


def delete_object(s3_key: str) -> None:
    _client().delete_object(Bucket=settings.s3_bucket, Key=s3_key)


def put_object_bytes(s3_key: str, data: bytes, content_type: Optional[str] = None) -> None:
    kwargs = {"Bucket": settings.s3_bucket, "Key": s3_key, "Body": data}
    if content_type:
        kwargs["ContentType"] = content_type
    _client().put_object(**kwargs)


def get_object_bytes(s3_key: str) -> bytes:
    obj = _client().get_object(Bucket=settings.s3_bucket, Key=s3_key)
    return obj["Body"].read()
