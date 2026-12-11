from pydantic import BaseModel, EmailStr, Field
from typing import Optional, List, Dict, Any, Literal
from datetime import date, datetime


OnboardingStatus = Literal[
    "invited", "started", "docs_in_progress", "docs_submitted",
    "bgv_in_progress", "bgv_completed", "hr_review", "completed",
    "rejected", "withdrawn",
]
BgvStatus = Literal[
    "not_started", "initiated", "in_progress", "cleared", "discrepancy", "failed",
]
DocStatus = Literal["pending_review", "approved", "rejected", "resubmit_requested", "superseded"]
DocCategory = Literal["identity", "employment", "education", "financial", "bgv", "nda", "asset", "misc", "exit"]
OnboardingKind = Literal["onboarding", "offboarding"]


# ─── Doc templates ────────────────────────────────────────────────────────
class DocTemplateBase(BaseModel):
    code: str = Field(min_length=1, max_length=60)
    name: str = Field(min_length=1, max_length=200)
    description: Optional[str] = None
    category: Optional[DocCategory] = None
    kind: OnboardingKind = "onboarding"
    required: bool = True
    multi_file: bool = False
    hr_uploaded: bool = False
    outbound: bool = False
    inapp_signable: bool = False
    signing_template_s3_key: Optional[str] = None
    allowed_mime_types: Optional[List[str]] = None
    max_size_mb: Optional[int] = Field(default=None, ge=1, le=200)
    order: int = 0
    active: bool = True
    # Jinja-style HTML for HR-generated letters. Present → row is renderable.
    html_body: Optional[str] = None
    merge_vars: List[str] = Field(default_factory=list)


class DocTemplateCreate(DocTemplateBase):
    pass


class DocTemplateUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    category: Optional[DocCategory] = None
    kind: Optional[OnboardingKind] = None
    required: Optional[bool] = None
    multi_file: Optional[bool] = None
    hr_uploaded: Optional[bool] = None
    outbound: Optional[bool] = None
    inapp_signable: Optional[bool] = None
    signing_template_s3_key: Optional[str] = None
    allowed_mime_types: Optional[List[str]] = None
    max_size_mb: Optional[int] = None
    order: Optional[int] = None
    active: Optional[bool] = None
    html_body: Optional[str] = None
    merge_vars: Optional[List[str]] = None


class DocTemplateOut(DocTemplateBase):
    id: str
    custom_fields: Dict[str, Any] = {}
    created_at: datetime
    updated_at: datetime


# ─── Onboarding ───────────────────────────────────────────────────────────
class OnboardingInvite(BaseModel):
    """HR creates the candidate user + onboarding + invite token in one shot."""
    email: EmailStr
    name: str = Field(min_length=1, max_length=100)
    phone: Optional[str] = Field(default=None, max_length=40)
    role_title: Optional[str] = None
    department: Optional[str] = None
    start_date: Optional[date] = None
    location: Optional[str] = None
    due_date: Optional[date] = None
    custom_fields: Optional[Dict[str, Any]] = None
    send_email: bool = True
    project_ids: list[str] = []   # placed on these projects at invite, so the first timesheet is not empty


class OffboardingInitiate(BaseModel):
    """HR initiates an offboarding for an existing employee."""
    user_id: str
    last_working_day: Optional[date] = None
    notes: Optional[str] = None
    custom_fields: Optional[Dict[str, Any]] = None


class OnboardingUpdate(BaseModel):
    role_title: Optional[str] = None
    department: Optional[str] = None
    start_date: Optional[date] = None
    last_working_day: Optional[date] = None
    location: Optional[str] = None
    phone: Optional[str] = Field(default=None, max_length=40)
    due_date: Optional[date] = None
    notes: Optional[str] = None
    hr_owner_id: Optional[str] = None
    custom_fields: Optional[Dict[str, Any]] = None


class OnboardingOut(BaseModel):
    id: str
    candidate_user_id: str
    candidate_name: Optional[str] = None
    candidate_email: Optional[str] = None
    hr_owner_id: Optional[str] = None
    hr_owner_name: Optional[str] = None
    hr_owner_email: Optional[str] = None
    kind: str = "onboarding"
    role_title: Optional[str] = None
    department: Optional[str] = None
    start_date: Optional[date] = None
    last_working_day: Optional[date] = None
    location: Optional[str] = None
    phone: Optional[str] = None
    status: str
    bgv_status: str
    invited_at: Optional[datetime] = None
    started_at: Optional[datetime] = None
    docs_submitted_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    due_date: Optional[date] = None
    notes: Optional[str] = None
    custom_fields: Dict[str, Any] = {}
    # Derived rollups for the admin list. Both are best-effort and the
    # candidate-side `/me` route doesn't bother populating them.
    kyc_status: Optional[str] = None
    face_match_decision: Optional[str] = None   # match | mismatch | indeterminate | hr_match | hr_mismatch | null
    created_at: datetime
    updated_at: datetime


class OnboardingDecision(BaseModel):
    action: Literal["complete", "reject", "withdraw", "reopen"]
    note: Optional[str] = None
    # When `action == "complete"`, the server runs a soft precondition check
    # (KYC approved + face-match HR-override recorded). Set `force=True` to
    # bypass those preconditions — the bypass reason is captured in the audit
    # log so a future reviewer can see why completion happened without ID
    # verification. Ignored for other actions.
    force: bool = False


class OnboardingListRequest(BaseModel):
    hr_owner_id: Optional[str] = None  # "me" -> self
    kind: Optional[OnboardingKind] = None  # filter onboarding|offboarding (None = both)
    status: Optional[List[OnboardingStatus]] = None
    bgv_status: Optional[List[BgvStatus]] = None
    only_overdue: bool = False
    limit: int = 100
    offset: int = 0


# ─── Documents ────────────────────────────────────────────────────────────
class DocumentRegister(BaseModel):
    """After client uploads to S3 via presigned URL, register the resulting key."""
    template_id: str
    s3_key: str
    filename: str
    content_type: Optional[str] = None
    size: Optional[int] = None
    candidate_note: Optional[str] = None
    custom_fields: Optional[Dict[str, Any]] = None


class DocumentReview(BaseModel):
    action: Literal["approve", "reject", "request_resubmit"]
    note: Optional[str] = None


class DocumentOut(BaseModel):
    id: str
    onboarding_id: str
    template_id: str
    template_code: Optional[str] = None
    template_name: Optional[str] = None
    version: int
    current: bool
    s3_key: str
    filename: str
    content_type: Optional[str] = None
    size: Optional[int] = None
    uploaded_by_id: Optional[str] = None
    uploaded_at: datetime
    status: str
    reviewer_id: Optional[str] = None
    review_note: Optional[str] = None
    reviewed_at: Optional[datetime] = None
    candidate_note: Optional[str] = None
    custom_fields: Dict[str, Any] = {}


class ChecklistItem(BaseModel):
    """Combined view: a template plus the candidate's current upload state.

    For backwards compatibility we keep `current_document` (singular = the
    newest current row) and add `current_documents` (plural = every current
    row, in upload-time descending order). Single-file templates still have
    exactly one entry in `current_documents`; multi-file templates can have
    many. `history` lists every non-current row (versions superseded by a
    re-upload or invalidated by HR).
    """
    template: DocTemplateOut
    current_document: Optional[DocumentOut] = None
    current_documents: List[DocumentOut] = []
    # For `inapp_signable` templates with a registered Jinja schema, surfaces
    # whether HR has filled the required fields. When false, the candidate's
    # signing modal shows a "Waiting on HR" state instead of trying to render
    # the document. Non-signable templates leave this true.
    ready_to_sign: bool = True
    missing_required: List[str] = []
    candidate_can_fill: bool = False
    history: List[DocumentOut] = []


# ─── BGV ─────────────────────────────────────────────────────────────────
class BgvUpdate(BaseModel):
    bgv_status: BgvStatus
    note: Optional[str] = None


# ─── Steps ───────────────────────────────────────────────────────────────
class OnboardingStepOut(BaseModel):
    id: str
    onboarding_id: str
    step: str
    actor_id: Optional[str] = None
    note: Optional[str] = None
    diff: Dict[str, Any] = {}
    snapshot: Optional[Dict[str, Any]] = None
    created_at: datetime


# ─── Signing-doc inputs (HR fills, candidate signs) ─────────────────────
class SigningInputsOut(BaseModel):
    """Returned by GET /onboarding/{id}/signing-inputs/{code}. Bundles the
    schema (so the frontend can render the form), the candidate-defaults
    (suggested values pulled from the Onboarding row on first open), the
    HR-saved values (if any), and a readiness summary so the candidate can
    short-circuit to a 'Waiting on HR' state when required fields are missing."""
    template_code: str
    schema_fields: Dict[str, Any]   # JSON-Schema-lite as defined in signing_templates.py
    defaults: Dict[str, Any]
    inputs: Dict[str, Any]
    ready_to_sign: bool
    missing_required: List[str] = []


class SigningInputsUpdate(BaseModel):
    """HR submits the form. Server validates against the template's schema
    and merges into `Onboarding.signing_doc_inputs[template_code]`."""
    inputs: Dict[str, Any]


# ─── In-app signing (Phase 2) ───────────────────────────────────────────
class SignPrepareRequest(BaseModel):
    """Candidate asks the server which template they're about to sign and
    receives a short-lived presigned-GET for the unsigned template PDF so
    they can read it before drawing their signature."""
    template_id: str


class SignPrepareOut(BaseModel):
    template_id: str
    template_name: str
    template_code: str
    # When `ready_to_sign` is false the URL + hash are empty strings — the UI
    # should show a "Waiting on HR" state instead of trying to preview a PDF.
    ready_to_sign: bool
    missing_required: List[str] = []
    unsigned_pdf_url: str = ""
    unsigned_pdf_sha256: str = ""
    # When all missing fields are candidate_fillable, we surface the field
    # schema here so the frontend can render a fill-in form for the candidate.
    candidate_fields: Dict[str, Any] = {}
    candidate_inputs: Dict[str, Any] = {}


class SignSubmitRequest(BaseModel):
    """Candidate submits their typed name + base64-PNG of the drawn signature.
    The server stamps it onto the unsigned PDF, hashes the result, writes the
    signature audit row + an OnboardingDocument, and marks it approved."""
    template_id: str
    typed_name: str = Field(min_length=2, max_length=120)
    # data URL ("data:image/png;base64,...") or raw base64 — server accepts both.
    signature_png_data_url: str = Field(min_length=64)


class SignSubmitOut(BaseModel):
    signature_id: str
    document_id: str
    signed_pdf_url: str  # short-lived presigned-GET so the candidate can view the receipt


class OnboardingSignatureOut(BaseModel):
    id: str
    onboarding_id: str
    template_id: str
    document_id: Optional[str] = None
    signer_user_id: Optional[str] = None
    typed_name: str
    signature_png_s3_key: Optional[str] = None
    unsigned_pdf_sha256: Optional[str] = None
    signed_pdf_sha256: str
    signed_pdf_s3_key: str
    signer_ip: Optional[str] = None
    user_agent: Optional[str] = None
    signed_at: datetime


# ─── Video KYC (Phase 3) ────────────────────────────────────────────────
KycStatus = Literal["pending_review", "approved", "rejected", "resubmit_requested", "superseded"]


class KycPresignRequest(BaseModel):
    """Client knows the file extension + content type before recording so it
    can request a presigned URL up front. Keeping this server-issued (rather
    than letting the client compute the S3 key) keeps keys consistent with
    our `onboarding/{id}/kyc/...` naming convention."""
    content_type: str = Field(min_length=3, max_length=80)
    filename: Optional[str] = None  # purely cosmetic — used for downloads


class KycPresignOut(BaseModel):
    upload_url: str
    s3_key: str
    headers: Dict[str, str] = {}


class KycSubmitRequest(BaseModel):
    s3_key: str
    content_type: Optional[str] = None
    size: Optional[int] = None
    duration_ms: Optional[int] = None
    # Optional still frame captured at recording time (base64 PNG data URL).
    # Useful for Phase 4 face-match without needing to ffmpeg the WebM later.
    snapshot_png_data_url: Optional[str] = None


class KycReviewRequest(BaseModel):
    action: Literal["approve", "reject", "request_resubmit"]
    note: Optional[str] = None


class KycVideoOut(BaseModel):
    id: str
    onboarding_id: str
    candidate_user_id: Optional[str] = None
    s3_key: str
    content_type: Optional[str] = None
    size: Optional[int] = None
    duration_ms: Optional[int] = None
    snapshot_s3_key: Optional[str] = None
    capture_ip: Optional[str] = None
    user_agent: Optional[str] = None
    captured_at: datetime
    status: KycStatus
    reviewer_id: Optional[str] = None
    review_note: Optional[str] = None
    reviewed_at: Optional[datetime] = None
    current: bool


class KycStatusOut(BaseModel):
    """Lightweight view for the candidate dashboard — answers 'have I done KYC?'"""
    has_submission: bool
    status: Optional[KycStatus] = None
    review_note: Optional[str] = None
    captured_at: Optional[datetime] = None


# ─── Face match (Phase 4) ───────────────────────────────────────────────
FaceMatchDecision = Literal["match", "mismatch", "indeterminate"]


class FaceMatchRunRequest(BaseModel):
    """HR triggers a face-match run. Optional template_code overrides let HR
    point to a specific doc template if the candidate uploaded their Aadhaar
    or PAN under a non-standard template code (e.g. multiple gov_id files)."""
    aadhaar_template_code: Optional[str] = None
    pan_template_code: Optional[str] = None
    threshold_pct: Optional[float] = Field(default=None, ge=0, le=100)


class FaceMatchOverrideRequest(BaseModel):
    hr_override: Optional[Literal["match", "mismatch"]] = None
    hr_note: Optional[str] = None


class FaceMatchResultOut(BaseModel):
    id: str
    onboarding_id: str
    kyc_video_id: Optional[str] = None
    aadhaar_doc_id: Optional[str] = None
    pan_doc_id: Optional[str] = None
    kyc_snapshot_s3_key: Optional[str] = None
    provider: str
    model: Optional[str] = None
    similarity_pct: Optional[float] = None
    threshold_used: float
    decision: FaceMatchDecision
    rationale: Optional[str] = None
    error: Optional[str] = None
    requested_by_id: Optional[str] = None
    duration_ms: Optional[int] = None
    hr_override: Optional[str] = None
    hr_note: Optional[str] = None
    reviewer_id: Optional[str] = None
    reviewed_at: Optional[datetime] = None
    current: bool
    created_at: datetime


# ─── Invite token consumption ────────────────────────────────────────────
class InviteAccept(BaseModel):
    token: str
    new_password: str = Field(min_length=8, max_length=200)


class InviteVerify(BaseModel):
    token: str


class InviteVerifyOut(BaseModel):
    candidate_email: str
    candidate_name: str
    onboarding_id: str
    expires_at: datetime
