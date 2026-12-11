"""Per-document input schemas for HR-filled signable templates.

Each entry maps a doc-template `code` (matching OnboardingDocTemplate.code) to:
  • `schema`  — JSON-Schema-lite dict describing the fields HR fills in. The
                frontend renders a form from this; the backend validates a
                submission against it. Kept deliberately small (we don't need
                full JSON Schema semantics — just enough to drive a form
                renderer and a server-side required-field check).
  • `defaults` — values pre-populated from the Onboarding row when HR opens
                 the form for the first time. Each value is a callable taking
                 the Onboarding row and returning the default (or None).
  • `template` — filename of the Jinja PDF template under
                 crm-api/app/templates/legal/jinja/.

Adding a new signable doc = new entry here + new Jinja template. No new
endpoints, no new tables.
"""
from __future__ import annotations

from datetime import date
from typing import Any, Callable, Optional, TypedDict


class FieldSchema(TypedDict, total=False):
    type: str           # "string" | "number" | "integer" | "date" | "enum"
    label: str
    required: bool
    enum: list[str]
    default: Any
    placeholder: str
    description: str
    min: float
    max: float
    candidate_fillable: bool  # candidate can fill this themselves (not HR-only)


class TemplateSchema(TypedDict):
    fields: dict[str, FieldSchema]
    template: str


# Defaults are pulled from the Onboarding row at form-open time. The HR form
# accepts the suggested value but lets the reviewer change it before save.
def _ob_role(ob) -> Optional[str]:    return ob.role_title
def _ob_dept(ob) -> Optional[str]:    return ob.department
def _ob_loc(ob) -> Optional[str]:     return ob.location
def _ob_start(ob) -> Optional[str]:
    return ob.start_date.isoformat() if isinstance(ob.start_date, date) else ob.start_date


# ─── Field-set definitions ───────────────────────────────────────────────
_OFFER_LETTER: TemplateSchema = {
    "template": "offer_letter.html",
    "fields": {
        "role_title": {
            "type": "string", "label": "Role title", "required": True,
            "placeholder": "e.g. Software Engineer II",
        },
        "department": {
            "type": "string", "label": "Department",
        },
        "location": {
            "type": "string", "label": "Work location",
            "placeholder": "e.g. Bengaluru, India",
        },
        "work_arrangement": {
            "type": "enum", "label": "Work arrangement",
            "enum": ["remote", "hybrid", "onsite"], "default": "hybrid",
        },
        "joining_date": {
            "type": "date", "label": "Joining date", "required": True,
        },
        "reporting_manager": {
            "type": "string", "label": "Reporting manager",
            "placeholder": "Manager's full name",
        },
        "ctc_annual_inr": {
            "type": "integer", "label": "Annual CTC (INR)", "required": True,
            "min": 0,
            "description": "Whole number in rupees, e.g. 2400000 for ₹24,00,000.",
        },
        "notice_period_days": {
            "type": "integer", "label": "Notice period (days)",
            "default": 60, "min": 0, "max": 365,
        },
        "probation_months": {
            "type": "integer", "label": "Probation (months)",
            "default": 6, "min": 0, "max": 24,
        },
    },
}


_BGV_CONSENT: TemplateSchema = {
    "template": "bgv_consent.html",
    "fields": {
        "father_or_guardian_name": {
            "type": "string", "label": "Father / guardian's full name",
            "required": True, "candidate_fillable": True,
        },
        "date_of_birth": {
            "type": "date", "label": "Date of birth",
            "required": True, "candidate_fillable": True,
        },
        "permanent_address": {
            "type": "string", "label": "Permanent address", "required": True,
            "placeholder": "House no., street, city, state, PIN",
            "candidate_fillable": True,
        },
    },
}


_NDA: TemplateSchema = {
    "template": "nda.html",
    "fields": {
        "engagement_type": {
            "type": "enum", "label": "Engagement type",
            "enum": ["FTE", "Contractor", "Intern"], "default": "FTE",
        },
        "confidentiality_term_years": {
            "type": "integer", "label": "Confidentiality term (years post-engagement)",
            "default": 3, "min": 1, "max": 10,
        },
        "governing_jurisdiction": {
            "type": "string", "label": "Governing jurisdiction",
            "default": "New Delhi, India",
        },
    },
}


_MSA: TemplateSchema = {
    "template": "msa.html",
    "fields": {
        "engagement_type": {
            "type": "enum", "label": "Engagement type",
            "enum": ["FTE", "Contractor", "Intern"], "default": "FTE",
        },
        "governing_jurisdiction": {
            "type": "string", "label": "Governing jurisdiction",
            "default": "New Delhi, India",
        },
    },
}


# Map template code → schema. The keys must match OnboardingDocTemplate.code.
SIGNING_TEMPLATES: dict[str, TemplateSchema] = {
    "offer_letter_ours": _OFFER_LETTER,
    "bgv_consent": _BGV_CONSENT,
    "nda_signed": _NDA,
    "msa_signed": _MSA,
}


# Per-template default extractors. Keyed by (template_code, field_name).
# Anything not listed falls back to the schema's `default` value (if any) or
# stays None — HR fills it manually.
DEFAULT_EXTRACTORS: dict[str, dict[str, Callable[[Any], Any]]] = {
    "offer_letter_ours": {
        "role_title": _ob_role,
        "department": _ob_dept,
        "location":   _ob_loc,
        "joining_date": _ob_start,
    },
}


def get_schema(template_code: str) -> Optional[TemplateSchema]:
    """Return the schema for a signable template, or None if not registered."""
    return SIGNING_TEMPLATES.get(template_code)


def compute_defaults(template_code: str, ob: Any) -> dict[str, Any]:
    """Build the suggested-input dict for first-time form open. Callers should
    `dict(defaults) | (existing_saved_inputs or {})` so HR's saved values
    always win over the defaults."""
    schema = get_schema(template_code)
    if not schema:
        return {}
    out: dict[str, Any] = {}
    extractors = DEFAULT_EXTRACTORS.get(template_code, {})
    for name, field in schema["fields"].items():
        if name in extractors:
            v = extractors[name](ob)
            if v is not None:
                out[name] = v
                continue
        if "default" in field:
            out[name] = field["default"]
    return out


def validate_inputs(template_code: str, inputs: dict[str, Any]) -> list[str]:
    """Return a list of error strings (empty = valid). Light validation —
    full type coercion happens at render time. We only check required-field
    presence + enum membership here so HR gets immediate feedback."""
    schema = get_schema(template_code)
    if not schema:
        return [f"Unknown signing template: {template_code}"]

    errors: list[str] = []
    for name, field in schema["fields"].items():
        v = inputs.get(name)
        is_required = field.get("required", False)
        if is_required and (v is None or (isinstance(v, str) and not v.strip())):
            errors.append(f"{field.get('label', name)} is required.")
            continue
        if v is None or v == "":
            continue
        ftype = field.get("type")
        if ftype == "enum":
            allowed = field.get("enum", [])
            if v not in allowed:
                errors.append(f"{field.get('label', name)} must be one of: {', '.join(allowed)}.")
        elif ftype == "integer":
            try:
                iv = int(v)
            except (TypeError, ValueError):
                errors.append(f"{field.get('label', name)} must be a whole number.")
                continue
            lo = field.get("min")
            hi = field.get("max")
            if lo is not None and iv < lo:
                errors.append(f"{field.get('label', name)} must be at least {int(lo)}.")
            if hi is not None and iv > hi:
                errors.append(f"{field.get('label', name)} must be at most {int(hi)}.")
    return errors


def candidate_fillable_fields(template_code: str) -> dict[str, Any]:
    """Return field definitions that candidates can fill themselves."""
    schema = get_schema(template_code)
    if not schema:
        return {}
    return {
        name: field for name, field in schema["fields"].items()
        if field.get("candidate_fillable")
    }


def all_missing_are_candidate_fillable(template_code: str, inputs: dict[str, Any]) -> bool:
    """True when every required-but-missing field is candidate_fillable,
    meaning the candidate can unblock themselves without waiting for HR."""
    schema = get_schema(template_code)
    if not schema:
        return False
    for name, field in schema["fields"].items():
        if not field.get("required"):
            continue
        v = inputs.get(name)
        is_missing = v is None or (isinstance(v, str) and not v.strip())
        if is_missing and not field.get("candidate_fillable"):
            return False
    return True


def missing_required(template_code: str, inputs: dict[str, Any]) -> list[str]:
    """Return the field labels whose values are missing — used to compute
    the candidate's `ready_to_sign` flag in the checklist response."""
    schema = get_schema(template_code)
    if not schema:
        return []
    missing: list[str] = []
    for name, field in schema["fields"].items():
        if not field.get("required"):
            continue
        v = inputs.get(name)
        if v is None or (isinstance(v, str) and not v.strip()):
            missing.append(field.get("label", name))
    return missing
