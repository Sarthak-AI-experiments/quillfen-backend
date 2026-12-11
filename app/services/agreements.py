"""Filling a blank NDA / MSA / SOW from what the CRM already knows.

The templates are .docx with jinja placeholders, rendered through the same
`render_template` the resume analyser uses — one docx path in the codebase, not
two.

The SOW is where this earns its keep. Reading the real document the product owner supplied
("Statement of Work_Vendor Name_Acme Software.docx"), nine of its
twelve fields are already in the database: the vendor, the contractor, the role,
the monthly consideration, the payment terms, the governing MSA date, and the
client signatory. Only the onboarding date, the billing window and the work
location need a human. That is the difference between generating a document and
retyping one.

Placeholders are documented in PLACEHOLDERS below so whoever prepares a
template knows exactly what they can reference — a template referencing an
unknown name renders it blank rather than failing, which is the wrong kind of
quiet, so `missing_placeholders()` reports them up front.
"""
import io
import logging
import re
from datetime import date, datetime
from typing import Optional

from sqlalchemy.orm import Session

from app.models.agreement_template import AgreementTemplate
from app.models.company import Company
from app.services import s3 as s3svc
from app.services.resume_analyser import render_template

log = logging.getLogger(__name__)

# The client side is constant — it is us.
CLIENT = {
    "name": "Acme Software Private Limited",
    "address": "Corporate office address, City, State - 000000",
    "registration_no": "U00000XX0000PTC000002",
    "signatory_name": "Authorised Signatory",
    "signatory_title": "Head - Partnerships",
}

# What a template of each kind may reference. Kept here rather than in a doc
# because it is the contract between the template author and this code.
# Every placeholder a template may use, with where its value comes from.
# `source` drives the variables panel: "auto" fills itself from what the app
# already knows, "typed" needs a human on the deployment, "fixed" is us.
# Kept here rather than in a doc because it is the contract between whoever
# writes a template and the code that fills it.
FIELDS: dict[str, list[dict]] = {
    "vendor": [
        {"name": "vendor_name", "label": "Vendor name", "source": "auto"},
        {"name": "vendor_address", "label": "Vendor address", "source": "auto"},
        {"name": "agreement_date", "label": "Agreement date", "source": "auto"},
        {"name": "client_name", "label": "Our company name", "source": "fixed"},
        {"name": "client_address", "label": "Our registered office", "source": "fixed"},
        {"name": "client_registration_no", "label": "Our registration no.", "source": "fixed"},
        {"name": "client_signatory_name", "label": "Our signatory", "source": "fixed"},
        {"name": "client_signatory_title", "label": "Signatory title", "source": "fixed"},
    ],
    "sow_extra": [
        {"name": "contractor_name", "label": "Contractor", "source": "auto"},
        {"name": "role", "label": "Role", "source": "auto"},
        {"name": "consideration", "label": "Monthly rate", "source": "auto"},
        {"name": "consideration_words", "label": "Monthly rate, with /Month", "source": "auto"},
        {"name": "payment_terms_days", "label": "Payment terms (days)", "source": "auto"},
        {"name": "notice_period_days", "label": "Notice period (days)", "source": "fixed"},
        {"name": "work_location", "label": "Work location", "source": "typed"},
        {"name": "onboarding_date", "label": "Onboarding date", "source": "typed"},
        {"name": "billing_start", "label": "Billing start", "source": "typed"},
        {"name": "billing_end", "label": "Billing end / SOW expiry", "source": "typed"},
    ],
}


def fields_for(kind: str) -> list[dict]:
    """The placeholders a template of this kind may reference."""
    out = list(FIELDS["vendor"])
    if kind == "sow":
        out += FIELDS["sow_extra"]
    return out


# Back-compat for callers that only want the names.
PLACEHOLDERS = {k: [f["name"] for f in fields_for(k)] for k in ("nda", "msa", "sow")}

# The SOW's own text: "written notice of Thirty (30) days". Template text, not
# tracked state (Product owner: "Its just papers so I dont care about it").
NOTICE_PERIOD_DAYS = 30


def _fmt_date(d: Optional[date | datetime]) -> str:
    """"13th Aug 2026" — the form the supplied documents use."""
    if not d:
        return ""
    if isinstance(d, datetime):
        d = d.date()
    n = d.day
    suffix = "th" if 11 <= n <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix} {d.strftime('%b %Y')}"


def _money_words(amount: Optional[float], currency: str = "INR") -> str:
    """"1,55,000" in the Indian grouping the documents use."""
    if amount is None:
        return ""
    s = f"{int(amount):d}"
    if currency.upper() != "INR" or len(s) <= 3:
        return f"{int(amount):,}"
    head, tail = s[:-3], s[-3:]
    head = re.sub(r"(\d)(?=(\d\d)+$)", r"\1,", head)
    return f"{head},{tail}"


def vendor_context(vendor: Company, agreement_date: Optional[date] = None) -> dict:
    """Everything an NDA or MSA needs. Both are vendor-level and name only the
    two parties and a date."""
    return {
        "vendor_name": vendor.name or "",
        "vendor_address": " ".join(
            filter(None, [getattr(vendor, "hq_location", None), vendor.city, vendor.country])
        ),
        "agreement_date": _fmt_date(agreement_date or date.today()),
        "client_name": CLIENT["name"],
        "client_address": CLIENT["address"],
        "client_registration_no": CLIENT["registration_no"],
        "client_signatory_name": CLIENT["signatory_name"],
        "client_signatory_title": CLIENT["signatory_title"],
    }


def sow_context(
    *,
    vendor: Company,
    contractor_name: str,
    role: str,
    monthly_rate: Optional[float],
    currency: str = "INR",
    work_location: str = "",
    onboarding_date: Optional[date] = None,
    billing_start: Optional[date] = None,
    billing_end: Optional[date] = None,
    msa_date: Optional[date] = None,
) -> dict:
    """A SOW names one resource on one deployment.

    `msa_date` is the governing agreement the SOW cites — the document says
    "governed by the general terms and conditions specified in the Agreement
    dated ___". Without a signed MSA there is nothing to cite, which is why
    the caller checks for one first.
    """
    ctx = vendor_context(vendor, agreement_date=msa_date)
    ctx.update({
        "contractor_name": contractor_name or "",
        "role": role or "",
        "consideration": _money_words(monthly_rate, currency),
        "consideration_words": (
            f"{_money_words(monthly_rate, currency)} /Month" if monthly_rate else ""
        ),
        "work_location": work_location or "",
        "onboarding_date": _fmt_date(onboarding_date),
        "billing_start": _fmt_date(billing_start),
        "billing_end": _fmt_date(billing_end),
        "payment_terms_days": vendor.payment_terms_days or 45,
        "notice_period_days": NOTICE_PERIOD_DAYS,
    })
    return ctx


def default_template(db: Session, kind: str) -> Optional[AgreementTemplate]:
    """The system default for a kind — the one with no vendor attached."""
    return (
        db.query(AgreementTemplate)
        .filter(
            AgreementTemplate.kind == kind,
            AgreementTemplate.vendor_company_id.is_(None),
            AgreementTemplate.active.is_(True),
            AgreementTemplate.deleted_at.is_(None),
        )
        .order_by(AgreementTemplate.version.desc())
        .first()
    )


def custom_template(db: Session, kind: str, vendor_id: str) -> Optional[AgreementTemplate]:
    """This vendor's own template for a kind, if they have one."""
    return (
        db.query(AgreementTemplate)
        .filter(
            AgreementTemplate.kind == kind,
            AgreementTemplate.vendor_company_id == vendor_id,
            AgreementTemplate.active.is_(True),
            AgreementTemplate.deleted_at.is_(None),
        )
        .order_by(AgreementTemplate.version.desc())
        .first()
    )


def active_template(
    db: Session, kind: str, vendor_id: Optional[str] = None
) -> Optional[AgreementTemplate]:
    """The template to actually use: the vendor's own if they have one, else
    the system default.

    Two levels, no layering — the whole resolution is this function.
    """
    if vendor_id:
        own = custom_template(db, kind, vendor_id)
        if own:
            return own
    return default_template(db, kind)


def missing_placeholders(template_bytes: bytes, context: dict) -> list[str]:
    """Placeholders the template asks for that the context cannot supply.

    docxtpl renders an unknown name as blank, which would ship a contract with
    a hole in it and no error. Surfacing them lets the caller refuse or warn.
    """
    from docxtpl import DocxTemplate

    try:
        tpl = DocxTemplate(io.BytesIO(template_bytes))
        wanted = tpl.get_undeclared_template_variables()
    except Exception:
        log.exception("could not inspect template placeholders")
        return []
    return sorted(w for w in wanted if w not in context or context.get(w) in (None, ""))


def placeholders_in(template_bytes: bytes) -> set[str]:
    """Every placeholder a template references."""
    from docxtpl import DocxTemplate

    try:
        return set(DocxTemplate(io.BytesIO(template_bytes)).get_undeclared_template_variables())
    except Exception:
        log.exception("could not inspect template placeholders")
        return set()


def lost_placeholders(db: Session, kind: str, custom_bytes: bytes) -> list[str]:
    """Placeholders the DEFAULT has that a custom template has dropped.

    This is the failure mode that matters when someone downloads the standard
    template, edits it in Word and re-uploads it: autocorrect mangles
    `{{ vendor_name }}` into smart quotes, or the paragraph holding it gets
    deleted with a clause. Neither raises — docxtpl just renders nothing — so
    the contract goes out with the vendor's name silently missing.
    """
    base = default_template(db, kind)
    if not base:
        return []
    try:
        base_bytes = s3svc.get_object_bytes(base.s3_key)
    except Exception:
        log.exception("could not read default %s template for comparison", kind)
        return []
    return sorted(placeholders_in(base_bytes) - placeholders_in(custom_bytes))


def render(
    db: Session, kind: str, context: dict, vendor_id: Optional[str] = None
) -> tuple[bytes, AgreementTemplate]:
    """Render the template that applies to this vendor — their own if they have
    one, else the system default. Raises ValueError if neither exists.

    Returns the row as well as the bytes so the caller can record WHICH
    template produced the document.
    """
    tpl_row = active_template(db, kind, vendor_id)
    if not tpl_row:
        raise ValueError(f"No active {kind.upper()} template — upload one in Settings first")
    blob = s3svc.get_object_bytes(tpl_row.s3_key)
    return render_template(blob, context), tpl_row
