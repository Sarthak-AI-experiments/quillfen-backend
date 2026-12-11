"""Seed the default onboarding doc templates if none exist.

Idempotent: only inserts a template if its `code` is not already present.
"""
from sqlalchemy.orm import Session
from app.models.onboarding import OnboardingDocTemplate


DEFAULT_TEMPLATES = [
    # Identity. Multi-file so the candidate can upload front + back (or multiple
    # scans) without one supersede the other. Face-match still targets the
    # most recent file under each code.
    {"code": "aadhaar", "name": "Aadhaar card", "category": "identity",
     "required": True, "multi_file": True, "order": 10,
     "description": "Front + back, or multiple scans. PDF or clear photos.",
     "allowed_mime_types": ["application/pdf", "image/jpeg", "image/png"], "max_size_mb": 10},
    {"code": "pan", "name": "PAN card", "category": "identity",
     "required": True, "multi_file": True, "order": 11,
     "description": "Clear photo or PDF scan of your PAN card. Multiple files allowed.",
     "allowed_mime_types": ["application/pdf", "image/jpeg", "image/png"], "max_size_mb": 10},
    {"code": "address_proof", "name": "Address proof", "category": "identity",
     "required": True, "multi_file": True, "order": 12,
     "description": "Recent utility bill, rent agreement, or bank statement. Multiple pages allowed."},
    {"code": "photograph", "name": "Photograph", "category": "identity",
     "required": True, "multi_file": True, "order": 13,
     "description": "Passport-size photo for ID and HRIS. Upload more than one if you want HR to pick.",
     "allowed_mime_types": ["image/jpeg", "image/png"], "max_size_mb": 5},

    # Employment history — already multi.
    {"code": "offer_letter_prev", "name": "Previous offer letter(s)", "category": "employment",
     "required": True, "multi_file": True, "order": 20,
     "description": "Offer letter(s) from your previous employer(s)."},
    {"code": "experience_letter", "name": "Experience letter(s)", "category": "employment",
     "required": True, "multi_file": True, "order": 21,
     "description": "Letter(s) confirming your tenure and role."},
    {"code": "relieving_letter", "name": "Relieving letter(s)", "category": "employment",
     "required": True, "multi_file": True, "order": 22,
     "description": "Letter(s) confirming your last working day."},
    {"code": "payslips_6m", "name": "Last 6 months payslips", "category": "financial",
     "required": True, "multi_file": True, "order": 23,
     "description": "Most recent 6 monthly payslips from your previous employer."},
    {"code": "bank_details", "name": "Bank account details", "category": "financial",
     "required": True, "multi_file": True, "order": 24,
     "description": "Cancelled cheque + passbook front page, etc. Multiple files allowed."},

    # Education
    {"code": "edu_10th", "name": "10th certificate", "category": "education",
     "required": True, "multi_file": True, "order": 30,
     "description": "Certificate + marksheet (front and back if applicable)."},
    {"code": "edu_12th", "name": "12th certificate", "category": "education",
     "required": True, "multi_file": True, "order": 31,
     "description": "Certificate + marksheet (front and back if applicable)."},
    {"code": "edu_graduation", "name": "Graduation degree + marksheet", "category": "education",
     "required": True, "multi_file": True, "order": 32},

    # BGV. Consent is now in-app signed (HR pre-fills name/address/DOB, the
    # candidate counter-signs in the signature pad). No file upload — the
    # generated PDF is the canonical record.
    {"code": "bgv_consent", "name": "BGV consent form", "category": "bgv",
     "required": True, "multi_file": False, "order": 40,
     "inapp_signable": True,
     "description": "Read and sign the BGV consent in-app. HR fills the personal details first; you counter-sign."},
    {"code": "bgv_report", "name": "BGV report", "category": "bgv",
     "required": True, "multi_file": False, "order": 41,
     "hr_uploaded": True,
     "description": "Final background verification report. HR uploads this on your behalf once the BGV vendor returns it."},

    # NDA / MSA — signed in-app via signature pad. The unsigned template PDF
    # lives at `signing_template_s3_key`; the signed result is written back as
    # the OnboardingDocument and auto-approved when the audit row is created.
    {"code": "nda_signed", "name": "NDA / Confidentiality agreement", "category": "nda",
     "required": True, "multi_file": False, "order": 50,
     "inapp_signable": True,
     "signing_template_s3_key": "legal/templates/nda.pdf",
     "description": "Read and sign the NDA in-app using the signature pad."},
    {"code": "msa_signed", "name": "MSA / Master Service Agreement", "category": "nda",
     "required": True, "multi_file": False, "order": 51,
     "inapp_signable": True,
     "signing_template_s3_key": "legal/templates/msa.pdf",
     "description": "Read and sign the MSA in-app using the signature pad."},
    # Offer letter — HR fills the per-candidate form (role/CTC/joining date),
    # server renders the PDF on demand, candidate counter-signs in-app.
    {"code": "offer_letter_ours", "name": "Acme offer letter", "category": "nda",
     "required": True, "multi_file": False, "order": 52,
     "inapp_signable": True,
     "description": "Your personalised offer letter. Review and counter-sign in-app once HR finalises the details."},

    # Forms
    {"code": "emergency_contact", "name": "Emergency contact form", "category": "misc",
     "required": True, "multi_file": True, "order": 60,
     "description": "Name, relationship, phone number(s), address. Add more if your form spans multiple pages."},

    # Asset (post-arrival, optional but on by default)
    {"code": "asset_acknowledgement", "name": "Asset acknowledgement", "category": "asset",
     "required": False, "multi_file": False, "order": 70, "outbound": True,
     "description": "Sign and re-upload after laptop/badge are issued."},
]


# ─── Offboarding templates ─────────────────────────────────────────────
DEFAULT_OFFBOARDING_TEMPLATES = [
    {"code": "offb_resignation_letter", "name": "Resignation letter", "category": "exit", "kind": "offboarding",
     "required": True, "multi_file": False, "order": 10,
     "description": "Signed resignation letter with last working day."},
    {"code": "offb_handover_doc", "name": "Knowledge transfer / handover doc", "category": "exit", "kind": "offboarding",
     "required": True, "multi_file": True, "order": 20,
     "description": "Hand-off notes, runbooks, credentials, contacts. Anything your replacement needs."},
    {"code": "offb_asset_return", "name": "Asset return acknowledgement", "category": "exit", "kind": "offboarding",
     "required": True, "multi_file": False, "order": 30, "outbound": True,
     "description": "HR shares the asset list — counter-sign once you've returned all company assets."},
    {"code": "offb_exit_interview", "name": "Exit interview form", "category": "exit", "kind": "offboarding",
     "required": False, "multi_file": False, "order": 40,
     "description": "Optional. Help us improve — share your honest feedback."},
    {"code": "offb_relieving_letter", "name": "Relieving letter", "category": "exit", "kind": "offboarding",
     "required": True, "multi_file": False, "order": 50, "hr_uploaded": True,
     "description": "Issued by HR after clearance is complete."},
    {"code": "offb_experience_letter", "name": "Experience letter", "category": "exit", "kind": "offboarding",
     "required": True, "multi_file": False, "order": 51, "hr_uploaded": True,
     "description": "Issued by HR. Confirms tenure and role."},
    {"code": "offb_fnf_settlement", "name": "Full & final settlement", "category": "exit", "kind": "offboarding",
     "required": True, "multi_file": False, "order": 52, "hr_uploaded": True,
     "description": "Final salary, leave encashment, and settlement breakdown."},
    {"code": "offb_form_16", "name": "Form 16 / Tax certificate", "category": "exit", "kind": "offboarding",
     "required": False, "multi_file": False, "order": 53, "hr_uploaded": True,
     "description": "Tax document for the financial year. Issued at year-end."},
]


def _bootstrap_legal_templates_to_s3() -> None:
    """Upload the dummy NDA/MSA PDFs that ship in the repo to the keys the
    inapp_signable templates expect. Idempotent — skips if the object already
    exists. Best-effort: if S3 isn't reachable we log and move on so the seed
    can still succeed against a local dev DB."""
    from pathlib import Path
    import logging
    log = logging.getLogger(__name__)
    try:
        from app.services import s3 as s3svc
    except Exception:
        return

    repo_dir = Path(__file__).resolve().parent.parent / "templates" / "legal"
    pairs = [
        (repo_dir / "nda.pdf", "legal/templates/nda.pdf"),
        (repo_dir / "msa.pdf", "legal/templates/msa.pdf"),
    ]
    for local_path, s3_key in pairs:
        if not local_path.exists():
            continue
        try:
            if hasattr(s3svc, "head_object") and s3svc.head_object(s3_key):
                continue
        except Exception:
            pass  # head_object may not exist or may 404 — fall through to PUT
        try:
            s3svc.put_object_bytes(s3_key, local_path.read_bytes(),
                                   content_type="application/pdf")
        except Exception as e:
            log.warning("Could not bootstrap %s to S3: %s", s3_key, e)


def seed_default_templates(db: Session) -> int:
    _bootstrap_legal_templates_to_s3()
    existing_codes = {row.code for row in db.query(OnboardingDocTemplate.code).all()}
    inserted = 0
    for t in DEFAULT_TEMPLATES + DEFAULT_OFFBOARDING_TEMPLATES:
        if t["code"] in existing_codes:
            continue
        db.add(OnboardingDocTemplate(**t))
        inserted += 1
    if inserted:
        db.commit()
    return inserted
