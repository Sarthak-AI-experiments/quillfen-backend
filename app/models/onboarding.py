"""Candidate onboarding.

Lifecycle: invited -> started -> docs_in_progress -> docs_submitted -> bgv_in_progress
           -> bgv_completed -> hr_review -> completed
                                          \\-> rejected (terminal)
                                          \\-> withdrawn (candidate dropped)

A candidate is a row in `users` with role='candidate', linked from the onboarding.
Each onboarding has a checklist instantiated from `onboarding_doc_templates`.
Documents are versioned — re-uploads create a new `onboarding_documents` row.
"""
import uuid
from sqlalchemy import Column, String, Text, DateTime, Date, ForeignKey, Index, Boolean, Integer, Float
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


class OnboardingDocTemplate(Base):
    """Admin-defined checklist item. Each onboarding instantiates these."""
    __tablename__ = "onboarding_doc_templates"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    code = Column(String, nullable=False, unique=True)
    name = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    category = Column(String, nullable=True)  # identity | employment | education | financial | bgv | nda | asset | misc | exit
    kind = Column(String, nullable=False, default="onboarding")  # onboarding | offboarding
    required = Column(Boolean, nullable=False, default=True)
    multi_file = Column(Boolean, nullable=False, default=False)
    hr_uploaded = Column(Boolean, nullable=False, default=False)  # true = HR uploads (e.g. final BGV report or relieving letter)
    outbound = Column(Boolean, nullable=False, default=False)     # true = HR uploads, candidate counter-signs and re-uploads
    # true = candidate signs this doc in-app (signature pad). Phase 2 signing UI
    # only surfaces templates with this flag. Defaults false so existing rows
    # (NDA/offer letter) keep their outbound-upload behaviour until migrated.
    inapp_signable = Column(Boolean, nullable=False, default=False)
    # S3 key of the unsigned template PDF the candidate is signing. Only used
    # when inapp_signable=true. Server fetches this, stamps signature + audit,
    # writes the signed result back as the OnboardingDocument.
    signing_template_s3_key = Column(String, nullable=True)
    allowed_mime_types = Column(JSONB, nullable=True)             # ["application/pdf", "image/*"] — null = any
    max_size_mb = Column(Integer, nullable=True)
    order = Column(Integer, nullable=False, default=0)
    active = Column(Boolean, nullable=False, default=True)
    # Jinja-style HTML for HR-generated letters (relieving, experience, etc.).
    # When present, the row exposes a "Generate PDF" action that merges the
    # target user's data into this body and returns a PDF. `merge_vars` lists
    # the variables the template references — used by the FE to validate that
    # the target user has the data we need before kicking off the render.
    html_body = Column(Text, nullable=True)
    merge_vars = Column(JSONB, nullable=False, default=list, server_default="[]")

    custom_fields = Column(JSONB, nullable=False, default=dict, server_default="{}")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("onboarding_doc_templates_category_idx", "category"),
        Index("onboarding_doc_templates_kind_idx", "kind"),
    )


class Onboarding(Base):
    __tablename__ = "onboardings"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    candidate_user_id = Column(String, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    hr_owner_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    kind = Column(String, nullable=False, default="onboarding")  # onboarding | offboarding
    role_title = Column(String, nullable=True)
    department = Column(String, nullable=True)
    start_date = Column(Date, nullable=True)  # for onboarding = first day; for offboarding = notice start
    last_working_day = Column(Date, nullable=True)  # offboarding only
    location = Column(String, nullable=True)
    # Contact phone captured at invite time. Stored here (not on User) because
    # it's hire-specific contact info, not the user's permanent profile phone.
    phone = Column(String, nullable=True)

    status = Column(String, nullable=False, default="invited")
    # invited | started | docs_in_progress | docs_submitted | bgv_in_progress
    # | bgv_completed | hr_review | completed | rejected | withdrawn

    bgv_status = Column(String, nullable=False, default="not_started")
    # not_started | initiated | in_progress | cleared | discrepancy | failed

    invited_at = Column(DateTime(timezone=True), nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    docs_submitted_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    due_date = Column(Date, nullable=True)
    notes = Column(Text, nullable=True)

    custom_fields = Column(JSONB, nullable=False, default=dict, server_default="{}")

    # HR-filled inputs for each per-candidate signable document. Keyed by
    # the template `code` (e.g. "offer_letter_ours", "nda_signed"). Each value
    # is a flat dict of fields the corresponding Jinja PDF template expects.
    # Empty / missing keys mean "HR hasn't prepared this doc yet" — the
    # candidate sees a "Waiting on HR" state instead of the sign button.
    signing_doc_inputs = Column(JSONB, nullable=False, default=dict, server_default="{}")

    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        # One onboarding + one offboarding per user is allowed; not two of the same kind.
        Index("onboardings_candidate_kind_uniq", "candidate_user_id", "kind", unique=True),
        Index("onboardings_status_idx", "status"),
        Index("onboardings_kind_idx", "kind"),
        Index("onboardings_hr_idx", "hr_owner_id"),
        Index("onboardings_custom_fields_gin_idx", "custom_fields", postgresql_using="gin"),
    )


class OnboardingDocument(Base):
    """A single uploaded document (versioned).

    Re-upload after rejection writes a new row with version+1; the old row
    stays for audit. `current` flags the latest version per (onboarding, template).
    """
    __tablename__ = "onboarding_documents"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    onboarding_id = Column(String, ForeignKey("onboardings.id", ondelete="CASCADE"), nullable=False)
    template_id = Column(String, ForeignKey("onboarding_doc_templates.id", ondelete="RESTRICT"), nullable=False)
    version = Column(Integer, nullable=False, default=1)
    current = Column(Boolean, nullable=False, default=True)

    s3_key = Column(String, nullable=False)
    filename = Column(String, nullable=False)
    content_type = Column(String, nullable=True)
    size = Column(Integer, nullable=True)

    uploaded_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    uploaded_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    status = Column(String, nullable=False, default="pending_review")
    # pending_review | approved | rejected | resubmit_requested | superseded
    reviewer_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    review_note = Column(Text, nullable=True)
    reviewed_at = Column(DateTime(timezone=True), nullable=True)

    candidate_note = Column(Text, nullable=True)
    custom_fields = Column(JSONB, nullable=False, default=dict, server_default="{}")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("onboarding_docs_onboarding_idx", "onboarding_id"),
        Index("onboarding_docs_template_idx", "template_id"),
        Index("onboarding_docs_status_idx", "status"),
        Index("onboarding_docs_current_idx", "onboarding_id", "template_id", "current"),
        Index("onboarding_docs_custom_fields_gin_idx", "custom_fields", postgresql_using="gin"),
    )


class OnboardingStep(Base):
    """Append-only audit log of every action on an onboarding.

    `step` values:
      created | invited | started | doc_uploaded | doc_approved | doc_rejected
      | resubmit_requested | docs_submitted | bgv_status_changed | hr_review
      | completed | rejected | withdrawn | edited | reopened | completion_bypass
    """
    __tablename__ = "onboarding_steps"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    onboarding_id = Column(String, ForeignKey("onboardings.id", ondelete="CASCADE"), nullable=False)
    step = Column(String, nullable=False)
    actor_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    note = Column(Text, nullable=True)
    diff = Column(JSONB, nullable=False, default=dict, server_default="{}")
    snapshot = Column(JSONB, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("onboarding_steps_onb_idx", "onboarding_id"),
        Index("onboarding_steps_step_idx", "step"),
    )


class OnboardingSignature(Base):
    """Immutable audit row for an in-app signature.

    One row per signing event. The corresponding `OnboardingDocument` (signed
    PDF) is created in the same transaction; both reference each other so HR
    review can jump from one to the other. Signatures are append-only — a
    re-sign creates a new pair of (signature, document) rows; the old ones
    stay for audit.
    """
    __tablename__ = "onboarding_signatures"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    onboarding_id = Column(String, ForeignKey("onboardings.id", ondelete="CASCADE"), nullable=False)
    template_id = Column(String, ForeignKey("onboarding_doc_templates.id", ondelete="RESTRICT"), nullable=False)
    document_id = Column(String, ForeignKey("onboarding_documents.id", ondelete="SET NULL"), nullable=True)
    signer_user_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    # What the candidate typed under "I, ___, agree to this document."
    typed_name = Column(String, nullable=False)
    # S3 key of the raw signature PNG drawn on the pad (kept for audit).
    signature_png_s3_key = Column(String, nullable=True)
    # S3 key of the SHA-256 of the unsigned template + the resulting signed PDF.
    # Storing both lets us prove later that the template wasn't swapped under us.
    unsigned_pdf_sha256 = Column(String, nullable=True)
    signed_pdf_sha256 = Column(String, nullable=False)
    signed_pdf_s3_key = Column(String, nullable=False)

    # Audit metadata captured server-side at submit time.
    signer_ip = Column(String, nullable=True)
    user_agent = Column(Text, nullable=True)
    signed_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("onboarding_signatures_onb_idx", "onboarding_id"),
        Index("onboarding_signatures_template_idx", "template_id"),
        Index("onboarding_signatures_signer_idx", "signer_user_id"),
    )


class KycVideo(Base):
    """Browser-captured video KYC submission for an onboarding.

    Stored server-side only — the candidate never sees the video again after
    submission. HR reviews it from the admin onboarding detail page. One
    onboarding can have multiple submissions over time (e.g. a re-record
    after a rejection); the latest `current=True` row is the live one.
    """
    __tablename__ = "kyc_videos"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    onboarding_id = Column(String, ForeignKey("onboardings.id", ondelete="CASCADE"), nullable=False)
    candidate_user_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    s3_key = Column(String, nullable=False)
    content_type = Column(String, nullable=True)   # video/webm, video/mp4
    size = Column(Integer, nullable=True)
    duration_ms = Column(Integer, nullable=True)   # client-reported recording length

    # Optional still frame extracted at capture time. Used in Phase 4 face-match.
    snapshot_s3_key = Column(String, nullable=True)

    # Audit metadata captured server-side.
    capture_ip = Column(String, nullable=True)
    user_agent = Column(Text, nullable=True)
    captured_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    # Review state — independent of the docs pipeline (KYC runs in parallel).
    status = Column(String, nullable=False, default="pending_review")
    # pending_review | approved | rejected | resubmit_requested | superseded
    reviewer_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    review_note = Column(Text, nullable=True)
    reviewed_at = Column(DateTime(timezone=True), nullable=True)
    current = Column(Boolean, nullable=False, default=True)

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("kyc_videos_onb_idx", "onboarding_id"),
        Index("kyc_videos_status_idx", "status"),
        Index("kyc_videos_current_idx", "onboarding_id", "current"),
    )


class FaceMatchResult(Base):
    """Result of an HR-triggered face-match run.

    Compares the candidate's KYC video snapshot against the photos on their
    Aadhaar / PAN. Advisory only — HR makes the final call, this just gives
    them a starting confidence and a side-by-side audit trail. We never auto-
    promote based on this score.

    `current` flags the latest run per onboarding so the UI doesn't have to
    sort. A re-run (e.g. after a KYC re-record) creates a new row.
    """
    __tablename__ = "face_match_results"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    onboarding_id = Column(String, ForeignKey("onboardings.id", ondelete="CASCADE"), nullable=False)
    kyc_video_id = Column(String, ForeignKey("kyc_videos.id", ondelete="SET NULL"), nullable=True)

    # Which document(s) the KYC frame was compared against. Multi-file ID
    # templates (gov_id) can have several documents — we store all keys used.
    aadhaar_doc_id = Column(String, ForeignKey("onboarding_documents.id", ondelete="SET NULL"), nullable=True)
    pan_doc_id = Column(String, ForeignKey("onboarding_documents.id", ondelete="SET NULL"), nullable=True)
    kyc_snapshot_s3_key = Column(String, nullable=True)

    provider = Column(String, nullable=False, default="gemini")     # gemini | rekognition | manual
    model = Column(String, nullable=True)                            # provider-specific model id
    # Model's confidence that the three faces are the same person, 0..100.
    similarity_pct = Column(Float, nullable=True)
    threshold_used = Column(Float, nullable=False, default=85.0)
    decision = Column(String, nullable=False, default="indeterminate")
    # match | mismatch | indeterminate (e.g. one of the docs had no face)
    # Free-text rationale the model returned, for the HR reviewer.
    rationale = Column(Text, nullable=True)
    raw_response = Column(JSONB, nullable=True)
    error = Column(Text, nullable=True)                              # set on provider failure

    requested_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    duration_ms = Column(Integer, nullable=True)

    # HR's override — independent of `decision`. Lets HR record "I disagree
    # with the model" without rewriting the model output. `final_decision`
    # falls back to `decision` when not overridden.
    hr_override = Column(String, nullable=True)        # match | mismatch | null
    hr_note = Column(Text, nullable=True)
    reviewer_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    reviewed_at = Column(DateTime(timezone=True), nullable=True)

    current = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("face_match_results_onb_idx", "onboarding_id"),
        Index("face_match_results_current_idx", "onboarding_id", "current"),
        Index("face_match_results_decision_idx", "decision"),
    )


class CandidateInviteToken(Base):
    """Single-use sign-up token sent in the invite email.

    The candidate already has a row in `users` (role='candidate', no password),
    they click the link and set their password — the token is consumed and they
    log in normally with email/password thereafter.
    """
    __tablename__ = "candidate_invite_tokens"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    candidate_user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    onboarding_id = Column(String, ForeignKey("onboardings.id", ondelete="CASCADE"), nullable=False)
    token = Column(String, nullable=False, unique=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    consumed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index("candidate_invite_tokens_token_idx", "token"),
        Index("candidate_invite_tokens_user_idx", "candidate_user_id"),
    )
