"""Vision checks for the AI screener — Bedrock Nova Lite multimodal.

Two jobs, both advisory evidence for a human reviewer:
 - compare_faces: lobby selfie vs the recruiter-supplied reference photo.
 - scan_frame:    mid-interview webcam frame vs the lobby selfie — person
                  swap, extra people in the room, no face at camera.

Verdicts are never used to auto-reject or to block the interview; a mismatch
is recorded, the candidate is told, and the recruiter decides. Frames are
JPEG bytes, capped by the callers.
"""
import json
import logging

import boto3

from app.config import get_settings
from app.services.resume_analyser import _loads_lenient

log = logging.getLogger(__name__)

_client = None


def _bedrock():
    global _client
    if _client is None:
        _client = boto3.client("bedrock-runtime", region_name=get_settings().bedrock_region)
    return _client


_COMPARE_SCHEMA_HINT = (
    'Respond ONLY with JSON: {"same_person": true|false|null, "confidence": 0-100, '
    '"people_count": <int, people visible in the SECOND image>, '
    '"gaze": "screen"|"away_side"|"away_down"|"eyes_closed"|"no_face", '
    '"gaze_confidence": 0-100, "phone_visible": true|false, '
    '"face_obscured": true|false, "notes": "<short>"}\n'
    "gaze definitions — judge the SECOND image only. Judge where the EYES point,"
    " not just the head; do NOT default to screen when unsure:\n"
    "- screen: eyes directed at the camera/screen area (looking slightly up while"
    " recalling counts as screen)\n"
    "- away_side: head OR eyes turned left/right of the screen — reading something"
    " beside it, checking another monitor, glancing sideways\n"
    "- away_down: eyes down at a desk, lap, phone, notes or keyboard"
    " (typing posture with eyes down counts)\n"
    "- eyes_closed / no_face: as named.\n"
    "phone_visible=true only when a phone or second screen is clearly in frame or in hand.\n"
    "face_obscured=true when the mouth or a large part of the face is covered by a"
    " hand or object (whispering/earpiece posture). A hand resting on the chin"
    " with the mouth visible is NOT obscured."
)

def _vision_call(prompt: str, images: list[bytes]) -> dict:
    content: list[dict] = []
    for img in images:
        content.append({"image": {"format": "jpeg", "source": {"bytes": img}}})
    content.append({"text": prompt + "\n" + _COMPARE_SCHEMA_HINT})
    resp = _bedrock().converse(
        modelId=get_settings().bedrock_model_id,
        messages=[{"role": "user", "content": content}],
        inferenceConfig={"temperature": 0.1, "maxTokens": 400},
    )
    text = resp["output"]["message"]["content"][0]["text"]
    usage = resp.get("usage", {})
    out = _loads_lenient(text)
    # normalise
    gaze = str(out.get("gaze") or "screen")
    gconf = max(0, min(100, int(out.get("gaze_confidence") or 0)))
    return {
        "same_person": out.get("same_person"),
        "confidence": max(0, min(100, int(out.get("confidence") or 0))),
        "people_count": int(out.get("people_count") or 0),
        "gaze": gaze,
        "gaze_confidence": gconf,
        # flag on a real off-screen read with moderate confidence — the old
        # "CLEARLY turned well away" wording meant the model almost never fired
        "looking_away": gaze in ("away_side", "away_down") and gconf >= 45,
        "phone_visible": bool(out.get("phone_visible")),
        "face_obscured": bool(out.get("face_obscured")),
        "notes": str(out.get("notes") or "")[:300],
        # image tokens are the screener's second-biggest cost line (measured
        # ~3.6K input tokens per two-image scan) — callers accumulate these
        # onto the session so cost_usd reflects reality
        "prompt_tokens": int(usage.get("inputTokens") or 0),
        "completion_tokens": int(usage.get("outputTokens") or 0),
    }


def compare_faces(reference_jpeg: bytes, selfie_jpeg: bytes) -> dict:
    """Is the person in the selfie (2nd image) the person in the reference?"""
    return _vision_call(
        "Image 1 is a reference photo of a job candidate. Image 2 is a live selfie"
        " taken just before their interview. Judge ONLY whether they show the same"
        " person. Ignore lighting, glasses, hairstyle and image quality; focus on"
        " stable facial structure. Be conservative: if unsure, same_person=null.",
        [reference_jpeg, selfie_jpeg],
    )


def scan_frame(selfie_jpeg: bytes, frame_jpeg: bytes) -> dict:
    """Mid-interview frame check against the lobby selfie."""
    return _vision_call(
        "Image 1 is a selfie the interview candidate took at the start of a video"
        " interview. Image 2 is a frame captured mid-interview from the same webcam."
        " Judge whether the visible person in image 2 is the same person, and count"
        " ALL people visible in image 2 (0 if nobody is clearly visible).",
        [selfie_jpeg, frame_jpeg],
    )
