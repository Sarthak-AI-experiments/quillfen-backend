"""Schemas for floating requirements to vendors (Phase 1)."""
from datetime import date, datetime
from typing import List, Optional

from pydantic import BaseModel


class VendorContactOut(BaseModel):
    """A reachable address on a vendor — the SPOC plus any L1/L2/L3 contacts."""
    email: str
    name: Optional[str] = None
    label: str  # "SPOC" | "L1" | "L2" | "L3"


class VendorOption(BaseModel):
    """A vendor the recruiter can tick, with its contacts and past activity."""
    company_id: str
    name: str
    priority: Optional[str] = None
    contacts: List[VendorContactOut] = []
    # Prior performance, so the pick is informed rather than alphabetical.
    shares_sent: int = 0
    profiles_received: int = 0
    last_shared_at: Optional[datetime] = None
    # True when this vendor already has a live share on THIS requirement.
    # Carried so the vendor-side float can preview the REAL email body; the
    # preview endpoint renders exactly what it is given, so omitting this
    # would show the recruiter an email missing its description.
    description: Optional[str] = None
    already_shared: bool = False


class VendorActivityRow(BaseModel):
    """Float activity for one vendor, for the Vendors list."""
    vendor_company_id: str
    shares_sent: int = 0
    responded: int = 0
    last_shared_at: Optional[datetime] = None


class VendorAgreement(BaseModel):
    """An NDA or MSA on a vendor, and where it has got to.

    Not a new table: these are Document rows with doc_type set, reusing the
    status/sent_at/signed_at columns the opportunity documents already use.
    """
    kind: str                       # 'nda' | 'msa'
    # 'missing' | 'sent' | 'pending_review' | 'signed' | 'rejected'
    status: str
    document_id: Optional[str] = None
    name: Optional[str] = None
    sent_at: Optional[datetime] = None
    signed_at: Optional[datetime] = None
    uploaded_by_name: Optional[str] = None
    # Something the vendor returned that nobody has confirmed yet. Carried
    # separately so a second reply is still visible when a signed copy is
    # already on file.
    pending_document_id: Optional[str] = None
    pending_name: Optional[str] = None
    pending_received_at: Optional[datetime] = None


class VendorAgreementsOut(BaseModel):
    """Both agreements plus whether the vendor is clear to work.

    `blocking` is always false — the product owner's call is to warn, never block: work
    sometimes moves before paperwork, and blocking pushes people back to
    personal email where nothing is tracked.
    """
    nda: VendorAgreement
    msa: VendorAgreement
    warnings: List[str] = []


class AgreementTemplateOut(BaseModel):
    id: str
    kind: str
    name: str
    description: Optional[str] = None
    filename: str
    version: int
    active: bool
    uploaded_by_name: Optional[str] = None
    created_at: datetime
    # What this template asks for that the app cannot supply — a template
    # referencing an unknown name renders it BLANK, so a contract would ship
    # with a hole in it and no error. Surfaced at upload time instead.
    unknown_placeholders: List[str] = []
    # Placeholders the system default has that this one is missing. Only
    # meaningful on a custom template.
    lost_placeholders: List[str] = []
    vendor_company_id: Optional[str] = None


class AgreementTemplateRegister(BaseModel):
    kind: str                       # 'nda' | 'msa' | 'sow'
    name: str
    description: Optional[str] = None
    filename: str
    s3_key: str
    # Set = this vendor's own template; omitted = the system default.
    vendor_company_id: Optional[str] = None


class CommissionOut(BaseModel):
    """A one-time commission owed to a recruitment vendor."""
    id: str
    vendor_company_id: str
    vendor_name: Optional[str] = None
    candidate_id: str
    contractor_name: Optional[str] = None
    jd_id: Optional[str] = None
    jd_code: Optional[str] = None
    status: str
    rate_value: Optional[float] = None
    rate_unit: Optional[str] = None
    annual_ctc: Optional[float] = None
    amount: Optional[float] = None
    currency: Optional[str] = None
    invoice_ref: Optional[str] = None
    invoiced_on: Optional[date] = None
    paid_on: Optional[date] = None
    due_on: Optional[date] = None
    notes: Optional[str] = None
    # Negative once payment is overdue.
    days_to_due: Optional[int] = None
    created_at: datetime


class CommissionUpdate(BaseModel):
    status: Optional[str] = None
    annual_ctc: Optional[float] = None
    amount: Optional[float] = None
    invoice_ref: Optional[str] = None
    invoiced_on: Optional[date] = None
    paid_on: Optional[date] = None
    notes: Optional[str] = None


class DeploymentOut(BaseModel):
    """A vendor resource actually working."""
    id: str
    vendor_company_id: Optional[str] = None
    vendor_name: Optional[str] = None
    payroll: str = "vendor"
    ended_reason: Optional[str] = None        # set when the status is derived from an expired end date
    candidate_id: str
    contractor_name: Optional[str] = None
    jd_id: Optional[str] = None
    jd_code: Optional[str] = None
    status: str
    archived_at: Optional[datetime] = None
    origin: str
    previous_deployment_id: Optional[str] = None
    monthly_rate: Optional[float] = None
    rate_currency: Optional[str] = None
    role: Optional[str] = None
    work_location: Optional[str] = None
    onboarding_date: Optional[date] = None
    billing_start: Optional[date] = None
    billing_end: Optional[date] = None
    notes: Optional[str] = None
    # Has a SOW been generated / signed for THIS deployment?
    sow_status: str = "missing"          # missing | draft | sent | signed
    sow_document_id: Optional[str] = None
    # Days until billing_end. Negative once it has passed.
    days_remaining: Optional[int] = None
    rm_owner_id: Optional[str] = None
    rm_owner_name: Optional[str] = None
    # The RM team's latest word on the engagement (health + when).
    last_checkin_health: Optional[str] = None   # good | watch | problem
    last_checkin_date: Optional[date] = None
    created_at: datetime


class DeploymentUpdate(BaseModel):
    """The three things a human has to supply before a SOW can be generated,
    plus the rate if it was renegotiated."""
    monthly_rate: Optional[float] = None
    role: Optional[str] = None
    work_location: Optional[str] = None
    onboarding_date: Optional[date] = None
    billing_start: Optional[date] = None
    billing_end: Optional[date] = None
    notes: Optional[str] = None
    status: Optional[str] = None
    rm_owner_id: Optional[str] = None
    payroll: Optional[str] = None            # in_house | vendor
    vendor_company_id: Optional[str] = None  # with payroll=vendor: the vendor company


class CheckinCreate(BaseModel):
    """One check-in: the colour is the index, the note is the record."""
    health: str          # good | watch | problem
    note: str


class CheckinOut(BaseModel):
    id: str
    health: str
    note: str
    checkin_date: date
    author_name: Optional[str] = None
    created_at: datetime


class DeploymentFollowOn(BaseModel):
    """An extension, redeployment or replacement — always a NEW deployment."""
    origin: str                      # extension | redeployment | replacement
    billing_start: date
    billing_end: date
    monthly_rate: Optional[float] = None
    work_location: Optional[str] = None
    # Only for a replacement: the person taking over.
    contractor_id: Optional[str] = None


class TemplateBlock(BaseModel):
    kind: str                       # 'paragraph' | 'table'
    # Which existing paragraph/table this is. None on a paragraph the editor
    # added — there is nothing yet for it to point at.
    index: Optional[int] = None
    # True for a clause added in this edit, so the writer clones a neighbour
    # for its style and numbering rather than looking up an index.
    new: bool = False
    text: Optional[str] = None      # paragraphs, plain — kept for readers
    # Paragraph content with its inline marks (<strong>/<em>/<u>). This is what
    # the editor round-trips; `text` alone cannot carry a bolded defined term.
    html: Optional[str] = None
    style: Optional[str] = None
    heading: bool = False
    # Clause nesting depth; -1 when the paragraph carries no Word numbering.
    list_level: int = -1
    rows: Optional[List[List[str]]] = None   # tables


class TemplateContent(BaseModel):
    """A template's editable text, plus where it stands."""
    kind: str
    state: str                      # 'draft' | 'published'
    version: int
    name: str
    blocks: List[TemplateBlock]
    # True when a draft exists that differs from what is published.
    has_draft: bool = False
    published_version: Optional[int] = None
    # Placeholders this draft dropped relative to the published one.
    dropped_placeholders: List[str] = []


class TemplateSave(BaseModel):
    blocks: List[TemplateBlock]


class VendorTemplateStatus(BaseModel):
    """Which template a vendor is using for one kind."""
    kind: str
    using: str                      # 'custom' | 'default' | 'none'
    name: Optional[str] = None
    filename: Optional[str] = None
    updated_at: Optional[datetime] = None
    # Placeholders the default has that this custom template dropped — a
    # contract would render them blank.
    lost_placeholders: List[str] = []


class VendorAgreementRegister(BaseModel):
    kind: str                       # 'nda' | 'msa'
    name: str
    s3_key: str
    content_type: Optional[str] = None
    signed_at: Optional[datetime] = None


class AgreementReject(BaseModel):
    """Why a returned document was not accepted, or why we are asking again.

    Optional: sometimes the right move is a phone call, and forcing a typed
    reason would just produce "n/a".
    """
    reason: Optional[str] = None


class VendorTimelineEvent(BaseModel):
    """One thing that happened with this vendor, in plain language.

    Deliberately pre-rendered on the server: the generic ActivityTab shows raw
    action slugs and a JSON dump, which answers "what row changed" rather than
    "what happened with this vendor".
    """
    at: datetime
    kind: str            # floated | replied | profiles | resent | declined | record
    title: str           # the sentence a human reads
    detail: Optional[str] = None
    jd_id: Optional[str] = None
    jd_code: Optional[str] = None
    actor_name: Optional[str] = None


class VendorShareProfile(BaseModel):
    """A profile that arrived from one share."""
    assignment_id: str
    candidate_id: str
    candidate_name: Optional[str] = None
    candidate_email: Optional[str] = None
    status: str
    quoted_monthly_rate: Optional[float] = None
    quoted_currency: Optional[str] = None
    resume_document_id: Optional[str] = None
    source: Optional[str] = None          # vendor_portal | vendor_email | …
    notes: Optional[str] = None
    submitted_at: datetime


class VendorShareDetail(BaseModel):
    """Everything a recruiter needs to read a vendor's response without
    leaving the requirement."""
    share: "VendorShareOut"
    profiles: List[VendorShareProfile] = []
    # Budget minus the rate we showed them — internal only.
    margin: Optional[float] = None


class VendorScorecardRow(BaseModel):
    """One vendor's track record. Activity counts are cheap; the ones that
    decide who you float to next are `selected` and `avg_margin`."""
    vendor_company_id: str
    vendor_name: str
    priority: Optional[str] = None
    # Reach
    requirements_sent: int = 0
    viewed: int = 0
    responded: int = 0
    # Output
    profiles: int = 0
    in_process: int = 0
    selected: int = 0
    # Quality / speed
    response_rate: Optional[float] = None      # responded / sent, 0-100
    selection_rate: Optional[float] = None     # selected / profiles, 0-100
    median_response_hours: Optional[float] = None
    # Commercials — internal only, never vendor-facing.
    avg_shared_rate: Optional[float] = None
    avg_margin: Optional[float] = None
    last_shared_at: Optional[datetime] = None


class VendorScorecardOut(BaseModel):
    rows: List[VendorScorecardRow] = []
    # What the numbers are computed over, so a reader knows the sample size.
    window_days: Optional[int] = None
    total_requirements: int = 0


class VendorShareTargets(BaseModel):
    vendor_company_id: str
    contact_email: str
    contact_name: Optional[str] = None


class VendorShareCreate(BaseModel):
    """Send one edited snapshot to N vendors. The rate is what THEY see."""
    targets: List[VendorShareTargets]
    sent_title: str
    sent_description: Optional[str] = None
    monthly_rate: Optional[float] = None
    rate_currency: Optional[str] = "INR"
    channel: str = "email"


class VendorOpenRequirement(BaseModel):
    """An open requirement this vendor could be sent, with whether they already
    have it — re-sending is allowed, but the recruiter should know."""
    jd_id: str
    code: str
    title: str
    client_name: Optional[str] = None
    location: Optional[str] = None
    priority: Optional[str] = None
    positions: int = 1
    filled: int = 0
    budget_monthly: Optional[float] = None
    budget_currency: Optional[str] = None
    # Carried so the vendor-side float can preview the REAL email body; the
    # preview endpoint renders exactly what it is given, so omitting this
    # would show the recruiter an email missing its description.
    description: Optional[str] = None
    already_shared: bool = False
    last_shared_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class VendorBulkShareItem(BaseModel):
    """One requirement in a vendor-side send. Each carries its own rate — the
    whole point of per-requirement negotiation."""
    jd_id: str
    monthly_rate: Optional[float] = None


class VendorBulkShareCreate(BaseModel):
    """Send N requirements to ONE vendor contact. Unlike the JD-side flow the
    text is not edited here: each requirement sends its own title and
    description, because there is no single message that fits all of them."""
    contact_email: str
    contact_name: Optional[str] = None
    items: List[VendorBulkShareItem]
    rate_currency: Optional[str] = "INR"
    channel: str = "email"
    note: Optional[str] = None  # one line prepended to each email


class VendorSharePreview(BaseModel):
    """Render the real email without sending it."""
    sent_title: str
    sent_description: Optional[str] = None
    monthly_rate: Optional[float] = None
    rate_currency: Optional[str] = "INR"
    contact_name: Optional[str] = None


class VendorSharePreviewOut(BaseModel):
    subject: str
    html: str
    text: str
    whatsapp_text: str


class VendorShareOut(BaseModel):
    id: str
    jd_id: str
    vendor_company_id: str
    vendor_name: Optional[str] = None
    contact_email: str
    contact_name: Optional[str] = None
    sent_title: str
    sent_description: Optional[str] = None
    monthly_rate: Optional[float] = None
    rate_currency: Optional[str] = None
    status: str
    channel: str
    sent_by_id: Optional[str] = None
    sent_by_name: Optional[str] = None
    sent_at: Optional[datetime] = None
    viewed_at: Optional[datetime] = None
    responded_at: Optional[datetime] = None
    response_note: Optional[str] = None
    profiles_received: int = 0
    # When this vendor's reply address stops working. Shown so a recruiter
    # knows to re-send rather than waiting on a reply that can't land.
    reply_expires_at: Optional[datetime] = None
    created_at: datetime

    class Config:
        from_attributes = True


class VendorShareListOut(BaseModel):
    rows: List[VendorShareOut] = []
    # Internal-only: budget minus what we're showing vendors. Never leaves an
    # authenticated response.
    budget_monthly: Optional[float] = None
    budget_currency: Optional[str] = None


class VendorShareStatusUpdate(BaseModel):
    status: Optional[str] = None
    response_note: Optional[str] = None
