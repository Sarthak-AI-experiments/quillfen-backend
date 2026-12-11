"""Video KYC: presign upload, register a submission, HR review.

KYC is intentionally decoupled from the doc-checklist state machine — the
onboarding's `status` doesn't reference KYC at all. Submitting or rejecting
a KYC video never moves the onboarding through `docs_in_progress` /
`docs_submitted` etc.; that pipeline keeps its own pace. The HR completion
step (`decide_onboarding(action="complete")`) is where both streams meet —
HR is expected to manually verify KYC is approved before clicking Complete.

The optional `snapshot_png_data_url` on submit is the still frame the
browser captures alongside the video. We keep it as a separate S3 object so
Phase 4 (face-match) doesn't need to ffmpeg the WebM apart later.
"""
from __future__ import annotations

import base64
import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.models.onboarding import KycVideo, Onboarding
from app.services import s3 as s3svc
from app.services.onboarding import log_step


log = logging.getLogger(__name__)


def _ext_for_content_type(ct: Optional[str]) -> str:
    if not ct:
        return "webm"
    ct = ct.lower()
    if "webm" in ct:
        return "webm"
    if "mp4" in ct:
        return "mp4"
    if "quicktime" in ct or "mov" in ct:
        return "mov"
    if "ogg" in ct:
        return "ogg"
    return "bin"


def make_upload_key(onboarding_id: str, content_type: Optional[str]) -> str:
    """Server-issued S3 key for a fresh KYC recording. Includes a uuid so
    re-records never collide."""
    return f"onboarding/{onboarding_id}/kyc/{uuid.uuid4()}.{_ext_for_content_type(content_type)}"


def _decode_png_data_url(data_url: str) -> bytes:
    """Local copy of the helper in onboarding_signing — kept here so the KYC
    module has no cross-dependency on signing."""
    payload = data_url
    if "," in payload and payload.lstrip().lower().startswith("data:"):
        payload = payload.split(",", 1)[1]
    raw = base64.b64decode(payload, validate=False)
    if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("snapshot_png_data_url is not a PNG image")
    return raw


# Sanity bounds for a KYC submission. The frontend already enforces these,
# but the server is the only authority — a malicious client could PUT a
# 1-second blob and submit, or upload a 500MB recording. Keep ranges
# slightly looser than the UI so honest edge cases pass.
KYC_MIN_DURATION_MS = 5_000           # 5s — anything shorter isn't useful
KYC_MAX_DURATION_MS = 120_000         # 2 min — recorder's max plus headroom
KYC_MAX_SIZE_BYTES = 100 * 1024 * 1024  # 100 MB — well above expected sizes


def register_submission(
    db: Session,
    ob: Onboarding,
    *,
    candidate_user_id: str,
    s3_key: str,
    content_type: Optional[str],
    size: Optional[int],
    duration_ms: Optional[int],
    snapshot_png_data_url: Optional[str],
    capture_ip: Optional[str],
    user_agent: Optional[str],
) -> KycVideo:
    """Register an already-uploaded recording (client PUT to presigned URL,
    then calls this with the resulting key). Marks any previous KycVideo
    row for this onboarding as `superseded`."""
    # Server-side sanity guard. Client values are passed in optionally so
    # we only reject when we actually have a value to check against.
    if duration_ms is not None and duration_ms < KYC_MIN_DURATION_MS:
        raise ValueError(
            f"Recording too short ({duration_ms} ms). Please record at least "
            f"{KYC_MIN_DURATION_MS // 1000} seconds."
        )
    if duration_ms is not None and duration_ms > KYC_MAX_DURATION_MS:
        raise ValueError(
            f"Recording too long ({duration_ms} ms). Maximum is "
            f"{KYC_MAX_DURATION_MS // 1000} seconds."
        )
    if size is not None and size > KYC_MAX_SIZE_BYTES:
        raise ValueError(
            f"Recording too large ({size} bytes). Maximum is "
            f"{KYC_MAX_SIZE_BYTES // (1024 * 1024)} MB."
        )

    # Supersede any previous current row.
    prev_rows = (
        db.query(KycVideo)
        .filter(KycVideo.onboarding_id == ob.id, KycVideo.current == True)  # noqa: E712
        .all()
    )
    for p in prev_rows:
        p.current = False
        if p.status not in ("approved",):
            p.status = "superseded"

    snapshot_key = None
    if snapshot_png_data_url:
        try:
            png = _decode_png_data_url(snapshot_png_data_url)
            snapshot_key = f"onboarding/{ob.id}/kyc/{uuid.uuid4()}.png"
            s3svc.put_object_bytes(snapshot_key, png, content_type="image/png")
        except Exception as e:
            # Don't fail the whole submission if the snapshot is malformed —
            # the recording itself is the primary artefact.
            log.warning("KYC snapshot upload failed for onboarding %s: %s", ob.id, e)
            snapshot_key = None

    row = KycVideo(
        onboarding_id=ob.id,
        candidate_user_id=candidate_user_id,
        s3_key=s3_key,
        content_type=content_type,
        size=size,
        duration_ms=duration_ms,
        snapshot_s3_key=snapshot_key,
        capture_ip=capture_ip,
        user_agent=(user_agent or "")[:1000] or None,
        captured_at=datetime.now(timezone.utc),
        status="pending_review",
        current=True,
    )
    db.add(row)
    db.flush()

    log_step(
        db, ob.id, "edited", candidate_user_id,
        note="KYC video submitted",
        diff={"kyc_video_id": row.id, "via": "browser_capture"},
    )
    return row


def review(
    db: Session, kyc: KycVideo, *, actor_id: str, action: str, note: Optional[str],
) -> KycVideo:
    if kyc.status in ("approved", "rejected", "superseded"):
        raise ValueError(f"KYC video is {kyc.status} and cannot be reviewed again")
    kyc.reviewer_id = actor_id
    kyc.review_note = note
    kyc.reviewed_at = datetime.now(timezone.utc)
    if action == "approve":
        kyc.status = "approved"
    elif action == "reject":
        kyc.status = "rejected"
        kyc.current = False  # rejection invalidates the row — candidate must re-record
    elif action == "request_resubmit":
        kyc.status = "resubmit_requested"
        kyc.current = False
    else:
        raise ValueError(f"Unknown action: {action}")
    log_step(
        db, kyc.onboarding_id, "edited", actor_id,
        note=note,
        diff={"kyc_video_id": kyc.id, "action": action, "status": kyc.status},
    )
    return kyc
