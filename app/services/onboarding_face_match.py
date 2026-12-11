"""Face-match service: compare the candidate's KYC video snapshot to their
Aadhaar + PAN photos using a Gemini vision call.

Why GPT/Gemini vision rather than a dedicated face-match API:
  • Zero new vendor / contract.
  • Multi-image prompting handles the framing problems naturally (cropping
    the photo region out of an Aadhaar scan, ignoring background text).
  • Cost per call is tiny vs Rekognition's per-image price at our volume.

Trade-off: the model returns a self-reported similarity rather than a
calibrated face-distance. We treat it as advisory and require an HR override
before any onboarding decision is made.
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from typing import Optional

from google import genai
from google.genai import types as genai_types
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.onboarding import (
    Onboarding, OnboardingDocTemplate, OnboardingDocument, KycVideo, FaceMatchResult,
)
from app.services import s3 as s3svc

log = logging.getLogger(__name__)
_settings = get_settings()


# Match the schema names from resume_analyser._gemini_schema — Gemini rejects
# `additionalProperties` and `$schema` so we strip them recursively.
def _strip_unsupported(schema: dict) -> dict:
    if not isinstance(schema, dict):
        return schema
    out: dict = {}
    for k, v in schema.items():
        if k in ("additionalProperties", "$schema"):
            continue
        if isinstance(v, dict):
            out[k] = _strip_unsupported(v)
        elif isinstance(v, list):
            out[k] = [_strip_unsupported(item) if isinstance(item, dict) else item for item in v]
        else:
            out[k] = v
    return out


# Strict response schema — keeps Gemini from wandering into prose.
_RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "similarity_pct": {
            "type": "integer", "minimum": 0, "maximum": 100,
            "description": "Confidence (0-100) that the SAME person appears in "
                           "the KYC frame and both ID photos. Use 0 if any image "
                           "has no detectable face.",
        },
        "decision": {
            "type": "string", "enum": ["match", "mismatch", "indeterminate"],
            "description": "'match' when you are confident the same person appears "
                           "in the KYC frame and at least one ID photo, 'mismatch' "
                           "when you are confident they are different people, "
                           "'indeterminate' if either ID photo has no clear face, "
                           "or the KYC frame is too blurry/dark to compare.",
        },
        "rationale": {
            "type": "string",
            "description": "ONE SHORT SENTENCE explaining the decision. No PII. "
                           "Examples: 'Same person, clear match.' / 'Aadhaar photo "
                           "unreadable, indeterminate.' / 'Different jawline and "
                           "ear shape; likely mismatch.'",
        },
        "aadhaar_face_detected": {"type": "boolean"},
        "pan_face_detected": {"type": "boolean"},
        "kyc_face_detected": {"type": "boolean"},
    },
    "required": ["similarity_pct", "decision", "rationale",
                 "aadhaar_face_detected", "pan_face_detected", "kyc_face_detected"],
    "additionalProperties": False,
}


_SYSTEM_PROMPT = """You are a forensic face-matching assistant.

You will receive three images, in this order:
  1. AADHAAR — a photograph of the candidate's Aadhaar card. The face photo
     occupies a portion of the card; identity text surrounds it.
  2. PAN — a photograph of the candidate's PAN card. The face photo sits in
     the top-left area; ignore signature and printed text.
  3. KYC — a still frame from the candidate's live KYC recording, taken in
     their browser. This shows the candidate's actual face right now.

Your job:
  1. Locate the face in each image and IGNORE the surrounding card layout
     and text.
  2. Compare the three faces along stable structural features (eye spacing,
     nose bridge, jawline, ear shape, hairline). Ignore differences in age,
     lighting, glasses, facial hair, expression — those vary across years.
  3. Output a similarity score 0-100 and a decision.

DECISION RULES
  • match — at least one of (Aadhaar, PAN) clearly matches the KYC frame.
    Treat as match even if the other ID is unreadable.
  • mismatch — both readable ID photos show a clearly different person from
    the KYC frame.
  • indeterminate — neither ID photo has a clear face, or the KYC frame is
    too blurry/dark to compare.

NEVER guess identity from text on the card. NEVER include the candidate's
name, DOB, Aadhaar number, or PAN number in your rationale. Keep the
rationale to one short sentence.

Return strict JSON per the schema. No prose outside the JSON."""


_gemini: Optional[genai.Client] = None


def _client() -> genai.Client:
    global _gemini
    if _gemini is None:
        if not _settings.gemini_api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured")
        _gemini = genai.Client(api_key=_settings.gemini_api_key)
    return _gemini


def _provider() -> str:
    """Bedrock (Amazon Nova, instance role) unless LLM_PROVIDER=gemini — the
    same switch the Resume Analyser and screener planner honour. Moved off the
    Gemini-only path 2026-11-05 when the shared Gemini key died."""
    return "gemini" if _settings.llm_provider == "gemini" else "bedrock"


_BEDROCK_IMAGE_FORMATS = {
    "image/jpeg": "jpeg", "image/png": "png", "image/webp": "webp", "image/gif": "gif",
}


def _run_bedrock(blobs: list[tuple[str, bytes, str]]) -> tuple[dict, str]:
    """One Converse call with the three images inline. Nova has no response
    schema, so the schema rides in the system prompt and the reply is parsed
    leniently, as the Resume Analyser already does."""
    from app.services.resume_analyser import _bedrock_client, _loads_lenient
    model_id = _settings.bedrock_model_id
    content: list[dict] = []
    for label, data, mime in blobs:
        if mime == "application/pdf":
            content.append({"document": {"format": "pdf", "name": label,
                                         "source": {"bytes": data}}})
        else:
            fmt = _BEDROCK_IMAGE_FORMATS.get(mime, "jpeg")
            content.append({"image": {"format": fmt, "source": {"bytes": data}}})
        content.append({"text": f"[{label}]"})
    content.append({"text": "Compare the three images per the system instructions and return strict JSON."})
    sys_text = (
        f"{_SYSTEM_PROMPT}\n\n"
        "OUTPUT FORMAT: Respond with ONLY a single JSON object that conforms to "
        "this JSON Schema. No markdown, no code fences, no commentary.\n"
        f"JSON Schema:\n{json.dumps(_strip_unsupported(_RESPONSE_SCHEMA))}"
    )
    resp = _bedrock_client().converse(
        modelId=model_id,
        system=[{"text": sys_text}],
        messages=[{"role": "user", "content": content}],
        inferenceConfig={"temperature": 0.1, "maxTokens": 1024},
    )
    parts = resp.get("output", {}).get("message", {}).get("content", [])
    msg = "".join(p.get("text", "") for p in parts).strip()
    if not msg:
        raise RuntimeError("Empty response from Bedrock")
    return _loads_lenient(msg), model_id


def _guess_mime(s3_key: str, fallback: str = "image/jpeg") -> str:
    """Cheap mime guess from the extension — Gemini needs a mime type when we
    hand it raw bytes."""
    k = (s3_key or "").lower()
    if k.endswith(".png"):
        return "image/png"
    if k.endswith(".webp"):
        return "image/webp"
    if k.endswith(".gif"):
        return "image/gif"
    if k.endswith(".pdf"):
        return "application/pdf"
    if k.endswith(".jpg") or k.endswith(".jpeg"):
        return "image/jpeg"
    return fallback


def _find_id_document(
    db: Session, onboarding_id: str, codes: list[str], override_code: Optional[str] = None,
) -> Optional[OnboardingDocument]:
    """Look up the current approved (or pending) document the candidate
    uploaded under one of these template codes. Caller passes the candidate
    codes (e.g. ['aadhaar'] or ['pan']) — first hit wins. Aadhaar and PAN
    live under separate single-file templates so the two callers never
    collide on the same document."""
    if override_code:
        codes = [override_code]
    template = (
        db.query(OnboardingDocTemplate)
        .filter(OnboardingDocTemplate.code.in_(codes))
        .first()
    )
    if not template:
        return None
    return (
        db.query(OnboardingDocument)
        .filter(
            OnboardingDocument.onboarding_id == onboarding_id,
            OnboardingDocument.template_id == template.id,
            OnboardingDocument.current == True,  # noqa: E712
        )
        .order_by(OnboardingDocument.uploaded_at.desc())
        .first()
    )


def _latest_kyc_with_snapshot(db: Session, onboarding_id: str) -> Optional[KycVideo]:
    """Pick the most recent KYC submission that has a snapshot frame attached.
    Falls back to the latest current one even without a snapshot — the
    service-level check will then return indeterminate with an error."""
    row = (
        db.query(KycVideo)
        .filter(KycVideo.onboarding_id == onboarding_id, KycVideo.snapshot_s3_key.isnot(None))
        .order_by(KycVideo.captured_at.desc())
        .first()
    )
    if row:
        return row
    return (
        db.query(KycVideo)
        .filter(KycVideo.onboarding_id == onboarding_id)
        .order_by(KycVideo.captured_at.desc())
        .first()
    )


def run_face_match(
    db: Session,
    ob: Onboarding,
    *,
    requested_by_id: str,
    aadhaar_template_code: Optional[str] = None,
    pan_template_code: Optional[str] = None,
    threshold_pct: Optional[float] = None,
) -> FaceMatchResult:
    """End-to-end: locate Aadhaar + PAN + KYC snapshot, call the LLM, persist
    a `FaceMatchResult`. Marks any prior result for this onboarding as
    `current=false`.

    Never raises on provider failure — instead writes an `indeterminate` row
    with the error captured so HR can see why the run failed."""
    # Aadhaar and PAN live under their own template codes — never fall back to
    # a shared multi-file template, or both lookups resolve to the same doc and
    # the model compares the KYC frame to itself.
    aadhaar_doc = _find_id_document(
        db, ob.id, codes=["aadhaar"], override_code=aadhaar_template_code,
    )
    pan_doc = _find_id_document(
        db, ob.id, codes=["pan"], override_code=pan_template_code,
    )
    kyc = _latest_kyc_with_snapshot(db, ob.id)
    snapshot_key = kyc.snapshot_s3_key if kyc else None
    threshold = threshold_pct if threshold_pct is not None else 85.0

    # Supersede any prior row.
    db.query(FaceMatchResult).filter(
        FaceMatchResult.onboarding_id == ob.id, FaceMatchResult.current == True,  # noqa: E712
    ).update({"current": False}, synchronize_session=False)

    row = FaceMatchResult(
        onboarding_id=ob.id,
        kyc_video_id=kyc.id if kyc else None,
        aadhaar_doc_id=aadhaar_doc.id if aadhaar_doc else None,
        pan_doc_id=pan_doc.id if pan_doc else None,
        kyc_snapshot_s3_key=snapshot_key,
        provider=_provider(),
        threshold_used=threshold,
        requested_by_id=requested_by_id,
        current=True,
    )

    if not aadhaar_doc and not pan_doc:
        row.decision = "indeterminate"
        row.error = "No Aadhaar or PAN document uploaded yet."
        db.add(row); db.flush()
        return row
    if not snapshot_key:
        row.decision = "indeterminate"
        row.error = (
            "KYC snapshot not found. The candidate must complete video KYC "
            "before face-match can run."
        )
        db.add(row); db.flush()
        return row

    # Fetch the three image blobs (best-effort — any failure surfaces as an
    # error on the row, not an exception out of this function).
    blobs: list[tuple[str, bytes, str]] = []  # (label, bytes, mime)
    try:
        if aadhaar_doc:
            blobs.append((
                "AADHAAR",
                s3svc.get_object_bytes(aadhaar_doc.s3_key),
                _guess_mime(aadhaar_doc.s3_key, aadhaar_doc.content_type or "image/jpeg"),
            ))
        if pan_doc:
            blobs.append((
                "PAN",
                s3svc.get_object_bytes(pan_doc.s3_key),
                _guess_mime(pan_doc.s3_key, pan_doc.content_type or "image/jpeg"),
            ))
        blobs.append((
            "KYC",
            s3svc.get_object_bytes(snapshot_key),
            _guess_mime(snapshot_key, "image/png"),
        ))
    except Exception as e:
        row.decision = "indeterminate"
        row.error = f"Could not fetch one of the source images: {e}"
        db.add(row); db.flush()
        return row

    t0 = time.time()
    try:
        if row.provider == "bedrock":
            parsed, row.model = _run_bedrock(blobs)
            row.duration_ms = int((time.time() - t0) * 1000)
        else:
            model_id = _settings.gemini_model or "gemini-2.5-flash"
            parts: list = []
            for label, data, mime in blobs:
                parts.append(genai_types.Part.from_bytes(data=data, mime_type=mime))
                parts.append(genai_types.Part.from_text(text=f"[{label}]"))
            parts.append(genai_types.Part.from_text(
                text="Compare the three images per the system instructions and return strict JSON.",
            ))

            config = genai_types.GenerateContentConfig(
                system_instruction=_SYSTEM_PROMPT,
                response_mime_type="application/json",
                response_schema=_strip_unsupported(_RESPONSE_SCHEMA),
                temperature=0.1,
            )
            resp = _client().models.generate_content(
                model=model_id,
                contents=parts,
                config=config,
            )
            row.duration_ms = int((time.time() - t0) * 1000)
            row.model = getattr(resp, "model_version", None) or model_id

            msg = (resp.text or "").strip()
            if not msg:
                raise RuntimeError("Empty response from Gemini")
            parsed = json.loads(msg)
        row.raw_response = parsed
        sim = parsed.get("similarity_pct")
        decision = parsed.get("decision")
        row.similarity_pct = float(sim) if sim is not None else None
        row.rationale = parsed.get("rationale")

        # Reconcile the model's declared decision against the threshold.
        # If the model says "match" but sim < threshold, downgrade to
        # indeterminate so HR knows to look closely.
        if decision in ("match", "mismatch", "indeterminate"):
            if decision == "match" and (row.similarity_pct or 0) < threshold:
                row.decision = "indeterminate"
            else:
                row.decision = decision
        else:
            row.decision = "indeterminate"
    except Exception as e:
        log.exception("Face match %s call failed for onboarding %s", row.provider, ob.id)
        row.duration_ms = int((time.time() - t0) * 1000)
        row.decision = "indeterminate"
        row.error = f"{type(e).__name__}: {e}"[:2000]

    db.add(row)
    db.flush()
    return row


def apply_hr_override(
    db: Session,
    row: FaceMatchResult,
    *,
    reviewer_id: str,
    hr_override: Optional[str],
    hr_note: Optional[str],
) -> FaceMatchResult:
    """HR records their final call. `hr_override` of None clears the override."""
    if hr_override is not None and hr_override not in ("match", "mismatch"):
        raise ValueError("hr_override must be 'match', 'mismatch', or null")
    row.hr_override = hr_override
    row.hr_note = hr_note
    row.reviewer_id = reviewer_id
    row.reviewed_at = datetime.now(timezone.utc)
    return row
