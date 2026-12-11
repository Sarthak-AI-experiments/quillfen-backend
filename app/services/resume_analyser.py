"""Resume analyser: extract text → Gemini structured output → jinja docx.

The LLM produces a strict JSON schema; we render it through a `docxtpl` template.
This keeps the layout deterministic — the model never writes layout, only content.
"""
from __future__ import annotations

import io
import json
import logging
import re
import time
from typing import Any, Optional

import boto3
from pypdf import PdfReader
from docx import Document
from docxtpl import DocxTemplate

from app.config import get_settings
from app.services import s3 as s3svc


log = logging.getLogger(__name__)
_settings = get_settings()
_gemini = None  # lazily created google.genai.Client when llm_provider == "gemini"
_bedrock = None  # lazily created bedrock-runtime client


def _client():
    """Gemini client (only used when llm_provider == 'gemini')."""
    global _gemini
    if _gemini is None:
        from google import genai
        if not _settings.gemini_api_key:
            raise RuntimeError("GEMINI_API_KEY not set")
        _gemini = genai.Client(api_key=_settings.gemini_api_key)
    return _gemini


def _bedrock_client():
    global _bedrock
    if _bedrock is None:
        _bedrock = boto3.client("bedrock-runtime", region_name=_settings.bedrock_region)
    return _bedrock


def _gemini_schema(schema: dict) -> dict:
    """Strip OpenAI-specific schema keys Gemini rejects (additionalProperties etc.)."""
    if not isinstance(schema, dict):
        return schema
    out: dict[str, Any] = {}
    for k, v in schema.items():
        if k in ("additionalProperties", "$schema"):
            continue
        if isinstance(v, dict):
            out[k] = _gemini_schema(v)
        elif isinstance(v, list):
            out[k] = [_gemini_schema(item) if isinstance(item, dict) else item for item in v]
        else:
            out[k] = v
    return out


# ─── Text extraction ────────────────────────────────────────────────────
def extract_text_from_bytes(data: bytes, filename: str) -> str:
    """Best-effort text extraction. Supports PDF + DOCX. Legacy .doc is rejected
    with a clear error so the caller can prompt the user to convert."""
    fn = (filename or "").lower()
    if fn.endswith(".pdf"):
        return _pdf_text(data)
    if fn.endswith(".docx"):
        return _docx_text(data)
    if fn.endswith(".doc"):
        # python-docx cannot read legacy .doc (OLE compound) — it only handles
        # Office Open XML. Reject explicitly rather than crash deep in the analyser.
        raise ValueError(
            "Legacy .doc files are not supported. Please re-save the file as .docx or PDF and try again."
        )
    raise ValueError(f"Unsupported file type: {filename}. Use PDF or DOCX.")


def _pdf_text(data: bytes) -> str:
    reader = PdfReader(io.BytesIO(data))
    parts: list[str] = []
    for page in reader.pages:
        try:
            parts.append(page.extract_text() or "")
        except Exception as e:
            log.warning("pdf page extract failed: %s", e)
    return "\n".join(parts).strip()


def _docx_text(data: bytes) -> str:
    doc = Document(io.BytesIO(data))
    parts: list[str] = []
    for p in doc.paragraphs:
        if p.text:
            parts.append(p.text)
    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                if cell.text:
                    parts.append(cell.text)
    return "\n".join(parts).strip()


# ─── LLM schemas ────────────────────────────────────────────────────────
# Per-template schemas. Each defines exactly the fields that template renders,
# so the LLM doesn't waste tokens populating fields the template will ignore
# and (more importantly) the schema description guides the LLM toward the
# right shape for each layout.

def _envelope(rewritten_props: dict, rewritten_required: list[str]) -> dict:
    """Wrap a `rewritten_resume` properties block in the standard score/recs envelope."""
    return {
        "type": "object",
        "properties": {
            "score_pct": {
                "type": "integer", "minimum": 0, "maximum": 100,
                "description": "How well the ORIGINAL resume matched the JD before rewriting (0-100).",
            },
            "recommendations": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Concrete bullet-point suggestions: missing keywords, ordering, etc.",
            },
            "rewritten_resume": {
                "type": "object",
                "properties": rewritten_props,
                "required": rewritten_required,
                "additionalProperties": False,
            },
        },
        "required": ["score_pct", "recommendations", "rewritten_resume"],
        "additionalProperties": False,
    }


# ── Shared property fragments ─────────────────────────────────────────────
_CORE_HEADER_PROPS = {
    "name":  {"type": "string"},
    "title": {"type": "string"},
    "email": {"type": "string"},
    "phone": {"type": "string"},
    "location": {"type": "string"},
    "summary":  {"type": "string"},
    "skills":   {"type": "array", "items": {"type": "string"}},
    "years_experience": {
        "type": "string",
        "description": "Total experience as a short phrase, e.g. '5+ Years in QA / Testing'. "
                       "Align this with the JD's stated minimum experience requirement: "
                       "if the JD says '5+ years' and the candidate has 4, output '5+ Years' "
                       "(round up to match the JD's bar). If the JD specifies no minimum, "
                       "use the candidate's stated years. If neither states experience, "
                       "leave EMPTY.",
    },
}

_EDUCATION = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "institution": {"type": "string"},
            "degree": {"type": "string"},
            "year": {"type": "string"},
        },
        "required": ["institution", "degree"],
        "additionalProperties": False,
    },
}

_SKILLS_GROUPED = {
    "type": "array",
    "description": "Categorised skills. label is the category, value is a comma-separated string.",
    "items": {
        "type": "object",
        "properties": {
            "label": {"type": "string"},
            "value": {"type": "string"},
        },
        "required": ["label", "value"],
        "additionalProperties": False,
    },
}


# ── NSS schema ────────────────────────────────────────────────────────────
_NSS_EXPERIENCE_ITEM = {
    "type": "object",
    "properties": {
        "company":  {
            "type": "string",
            "description": "PROJECT NAME only (e.g. 'Retail Loyalty Analytics'). "
                           "NOT the employer brand and NOT the candidate's role. "
                           "Employer goes in `location`. If source has no named "
                           "project, invent a short descriptive label from the work.",
        },
        "title":    {"type": "string", "description": "Candidate's role on this engagement."},
        "start":    {"type": "string"},
        "end":      {"type": "string"},
        "location": {"type": "string", "description": "Employer brand, e.g. 'NSS'. Repeat across all projects at the same employer."},
        "bullets": {
            "type": "array",
            "items": {"type": "string"},
            "description": "4-6 short bullets. Each bullet is one sentence, not a paragraph.",
        },
    },
    "required": ["company", "title", "bullets"],
    "additionalProperties": False,
}

NSS_QA_SCHEMA = _envelope(
    rewritten_props={
        **_CORE_HEADER_PROPS,
        "key_achievements": {
            "type": "array",
            "items": {"type": "string"},
            "description": "3-5 short factual highlights for the sidebar 'Key Achievements' "
                           "block. Quantified wins when the source has numbers; otherwise "
                           "scope/scale wins like 'Owned migration across 3 verticals' or "
                           "'Led 4-person QA team'. NEVER invent percentages.",
        },
        "skills_grouped": _SKILLS_GROUPED,
        "experience": {
            "type": "array",
            "description": "ALL work history. Each item rendered as a 2×2 mini-table "
                           "(Project Details / Name + dates / Employer / Role) plus a "
                           "Responsibilities bullet list. `bullets` MUST be an array, "
                           "not a paragraph.",
            "items": _NSS_EXPERIENCE_ITEM,
        },
        "education": _EDUCATION,
        "certifications": {"type": "array", "items": {"type": "string"}},
    },
    rewritten_required=["name", "summary", "skills", "experience"],
)


# ── Appinventiv schema (16:9, KRA + Skills grid + per-project page) ──────
_APPINVENTIV_EXPERIENCE_ITEM = {
    "type": "object",
    "properties": {
        "company":   {
            "type": "string",
            "description": "PROJECT NAME only — the named engagement/project. Renders as "
                           "the 'Project Name' header. DO NOT put the employer brand "
                           "(e.g. 'Appinventiv', 'TCS') here — that goes in `location`. "
                           "DO NOT put the candidate's role/title here either. If source "
                           "has no named project at this employer, invent a short "
                           "descriptive project label from the actual work.",
        },
        "title":     {"type": "string", "description": "Role on the engagement. Renders in the meta block."},
        "start":     {"type": "string"},
        "end":       {"type": "string"},
        "location":  {"type": "string", "description": "Employer brand. Repeat across projects at the same employer."},
        "summary":   {
            "type": "string",
            "description": "1-2 sentence project description. Renders under the Summary heading.",
        },
        "team_size": {
            "type": "integer",
            "description": "Numeric team size. Omit if not in source.",
        },
        "tech": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Tools/frameworks on this engagement. Renders in the right meta-block.",
        },
        "bullets": {
            "type": "array",
            "items": {"type": "string"},
            "description": "5-8 short bullets describing responsibilities on this engagement.",
        },
    },
    "required": ["company", "title", "bullets"],
    "additionalProperties": False,
}

# Appinventiv has hard caps because each page is fixed-size 16:9 — overflow
# gets silently truncated. Schema descriptions here MIRROR the prompt limits.
_APPI_SKILLS_GROUPED = {
    "type": "array",
    "description": "EXACTLY 6 categorised rows (template caps at 6). Pick the 6 "
                   "most JD-relevant categories and merge related ones together. "
                   "Each row's `value` is a comma-separated string ≤10 words.",
    "items": {
        "type": "object",
        "properties": {
            "label": {"type": "string"},
            "value": {"type": "string"},
        },
        "required": ["label", "value"],
        "additionalProperties": False,
    },
}

APPINVENTIV_SCHEMA = _envelope(
    rewritten_props={
        **_CORE_HEADER_PROPS,
        "summary_bullets": {
            "type": "array",
            "items": {"type": "string"},
            "description": "10-12 elaborate, full-sentence professional highlights "
                           "rendered as bullets BELOW the Professional Summary "
                           "paragraph on page 1. NOT skill chips — each bullet is "
                           "a complete statement about the candidate's expertise "
                           "or experience. Examples: '5+ years of experience in "
                           "full-stack web application development', 'Strong "
                           "understanding of authentication and authorization "
                           "(JWT, RBAC)', 'Hands-on experience in REST API "
                           "development and integration'. Avoid one-word entries.",
        },
        "domain_expertise": {
            "type": "array",
            "items": {"type": "string"},
            "description": "EXACTLY 4-5 short industry-domain tags (max 6). e.g. "
                           "'AdTech', 'Healthcare', 'Logistics & Workforce', 'Web3'. "
                           "Renders in page-1 right sidebar.",
        },
        "key_responsibilities": {
            "type": "array",
            "items": {"type": "string"},
            "description": "EXACTLY 8 KRA one-liners (template caps at 8 — items "
                           "beyond are dropped). Each item is a one-liner with "
                           "parenthetical detail, e.g. 'Frontend Development "
                           "(React.js, Next.js, Component Architecture)'. Merge "
                           "related responsibilities rather than listing each "
                           "separately.",
        },
        "skills_grouped": _APPI_SKILLS_GROUPED,
        "experience": {
            "type": "array",
            "description": "Each item gets its own page with Project Name header, "
                           "Summary, Responsibilities bullets, and a right-side "
                           "meta block. Bullets capped at 8 per project.",
            "items": _APPINVENTIV_EXPERIENCE_ITEM,
        },
        "education": _EDUCATION,
        "certifications": {"type": "array", "items": {"type": "string"}},
    },
    rewritten_required=["name", "summary", "experience"],
)


# ── House schema (plain layout, no graphics) ─────────────────────────────
_HOUSE_EXPERIENCE_ITEM = {
    "type": "object",
    "properties": {
        "company":   {
            "type": "string",
            "description": "PROJECT NAME only. Renders as 'Project N: <name>'. "
                           "DO NOT put the employer brand (e.g. 'Infosys', 'TCS') "
                           "here — that goes in `location`. DO NOT put the role "
                           "title here. If source has no named project at this "
                           "employer, invent a short descriptive project label "
                           "from the actual work.",
        },
        "title":     {"type": "string"},
        "start":     {"type": "string"},
        "end":       {"type": "string"},
        "location":  {"type": "string", "description": "Employer brand. Repeat across projects at the same employer."},
        "summary":   {
            "type": "string",
            "description": "MANDATORY. 2-4 sentence project description rendered under "
                           "'Description:' — the first thing a reader sees under the "
                           "project heading. Describe WHAT the platform/system is, WHO "
                           "it serves, and the technical approach. Never omit this and "
                           "never leave it empty; if the source resume has no project "
                           "description, write one from the responsibility bullets.",
        },
        "tech": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Tools/frameworks used on this project. Renders as comma-joined "
                           "'Tech Stack:' line below Roles & Responsibilities.",
        },
        "bullets": {
            "type": "array",
            "items": {"type": "string"},
            "description": "8-12 short bullets. Renders under 'Roles & Responsibilities:'.",
        },
    },
    "required": ["company", "summary", "bullets"],
    "additionalProperties": False,
}

HOUSE_SCHEMA = _envelope(
    rewritten_props={
        **_CORE_HEADER_PROPS,
        "summary_bullets": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 8,
            "description": "8-10 SUBSTANTIAL bullets that fill the first page — each a "
                           "complete 2-3 line sentence (~30-55 words), not a one-liner. "
                           "Renders as the entire 'Professional Summary' section — "
                           "House does NOT show an intro paragraph above these bullets.",
        },
        "skills_grouped": _SKILLS_GROUPED,
        "experience": {
            "type": "array",
            "description": "Project blocks. Each renders as: 'Project N: <name>' header, "
                           "Duration line, Description, Roles & Responsibilities bullets, "
                           "Tech Stack line.",
            "items": _HOUSE_EXPERIENCE_ITEM,
        },
        "education": _EDUCATION,
        "certifications": {"type": "array", "items": {"type": "string"}},
    },
    rewritten_required=["name", "summary_bullets", "skills_grouped", "experience"],
)


# ── ZS schema (Candidate Assessment Form + standard resume) ───────────────
# ZS expects a one-page assessment form followed by a clean resume. The form
# fields mirror the source docx exactly so recruiters submitting to ZS don't
# have to retype anything.
_ZS_ASSESSMENT_FORM = {
    "type": "object",
    "description": "Candidate Assessment Form fields rendered on page 1. "
                   "Leave a field as an empty string when the source resume "
                   "doesn't provide that information — never fabricate.",
    "properties": {
        "full_name":          {"type": "string", "description": "Full legal name (as per Aadhar)."},
        "gender":             {"type": "string", "description": "'Male' / 'Female' / 'Other' — leave empty if not stated in source."},
        "skillset":           {"type": "string", "description": "Short phrase summarising the candidate's stack, e.g. 'Power BI, SQL, Data Analytics'."},
        "total_years":        {"type": "string", "description": "Total years of professional experience, e.g. '2.5 Years'."},
        "relevant_years":     {"type": "string", "description": "Years of JD-relevant experience, e.g. '2 Years'."},
        "email":              {"type": "string"},
        "mobile":             {"type": "string"},
        "current_company":    {"type": "string"},
        "notice_period":      {"type": "string", "description": "Notice period in days/weeks if known, else empty."},
        "availability_date":  {"type": "string", "description": "Date the candidate can join, or 'Immediate'."},
        "highest_education":  {"type": "string", "description": "Highest qualification, e.g. 'B.E. Computer Science, 2021'."},
        "current_location":   {"type": "string"},
        "ready_to_relocate":  {"type": "string", "description": "'Yes' / 'No' / empty if unknown."},
        "ready_to_shift":     {"type": "string", "description": "'Yes' / 'No' / empty if unknown."},
        "worked_with_zs":     {"type": "string", "description": "'Yes' / 'No' — typically 'No' unless source says otherwise."},
        "zs_emp_id":          {"type": "string"},
        "primary_skill":      {"type": "string", "description": "Top JD-relevant skill, e.g. 'Power BI'."},
        "secondary_skill_1":  {"type": "string"},
        "secondary_skill_2":  {"type": "string"},
        "additional_details": {"type": "string", "description": "Any other useful context for the ZS recruiter (1-2 sentences)."},
    },
    "required": ["full_name"],
    "additionalProperties": False,
}

_ZS_EXPERIENCE_ITEM = {
    "type": "object",
    "properties": {
        "company":  {"type": "string", "description": "Project name — renders as 'Project: <name>'."},
        "title":    {"type": "string"},
        "start":    {"type": "string"},
        "end":      {"type": "string"},
        "location": {"type": "string", "description": "Employer brand (e.g. 'NICE SOFTWARE SOLUTIONS PVT LTD'). Used to group projects under one company header."},
        "summary":  {"type": "string", "description": "1-3 sentence project description rendered under 'Description:'."},
        "tech": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Tools/frameworks for this project; rendered as a 'Tech Stack:' line below Responsibilities.",
        },
        "bullets": {
            "type": "array",
            "items": {"type": "string"},
            "description": "5-10 Responsibilities bullets per project. One sentence each.",
        },
    },
    "required": ["company", "bullets"],
    "additionalProperties": False,
}

ZS_SCHEMA = _envelope(
    rewritten_props={
        **_CORE_HEADER_PROPS,
        "assessment_form": _ZS_ASSESSMENT_FORM,
        "skills_grouped": {
            "type": "array",
            "description": "Skill Set table rows. Use these EXACT labels (one row each, in this order): "
                           "'Technologies', 'Technical Skills', 'OS', 'Tools', 'Frameworks', 'Databases'. "
                           "Use 'NA' for rows the source has no information about. value is a "
                           "comma-separated string.",
            "items": {
                "type": "object",
                "properties": {
                    "label": {"type": "string"},
                    "value": {"type": "string"},
                },
                "required": ["label", "value"],
                "additionalProperties": False,
            },
        },
        "experience": {
            "type": "array",
            "description": "Work history. Group multiple projects at the same employer by "
                           "repeating the same `location` (employer brand). Each item is "
                           "one project block.",
            "items": _ZS_EXPERIENCE_ITEM,
        },
        "education": _EDUCATION,
        "certifications": {"type": "array", "items": {"type": "string"}},
    },
    rewritten_required=["name", "assessment_form", "skills_grouped", "experience"],
)


# Registry indexed by template_code. add new templates here.
TEMPLATE_SCHEMAS: dict[str, dict] = {
    "nss_qa": NSS_QA_SCHEMA,
    "appinventiv": APPINVENTIV_SCHEMA,
    "house": HOUSE_SCHEMA,
    "zs": ZS_SCHEMA,
}

# Backwards-compat alias for any callers still importing the old name.
RESUME_JSON_SCHEMA = NSS_QA_SCHEMA


BASE_SYSTEM_PROMPT = """You are an expert technical recruiter and resume editor.
You will receive a job description and a candidate's resume text. Your job is to
score and AGGRESSIVELY REWRITE the resume so it reads like a near-perfect match
for the JD — not just in the summary, but in every project's roles &
responsibilities, tech stack, and (when the source is thin) the project
description itself.

This is an aggressive rewrite, not a transcription. The JD is your North Star —
treat the candidate's resume as raw material and reshape it so the JD's
requirements are visible THROUGHOUT the resume, project by project. The candidate
will use this resume to actually apply; the goal is: "obvious shortlist, looks
purpose-built for this JD" — not "verbatim copy of source".

WHAT YOU CAN AND SHOULD ADD (aggressive improvisation is expected)
- SKILLS: every skill the JD asks for goes into `skills` and `skills_grouped`
  whenever the candidate's role/domain makes them plausible. If the JD lists
  a tool the candidate hasn't named but a person in their role/seniority would
  reasonably have touched, include it.
- ROLES & RESPONSIBILITIES (bullets): for EACH project, rewrite the bullets so
  they mirror the JD's stated responsibilities. Pull verbs and phrasing from
  the JD. If the JD lists 8 responsibilities and the source project only
  describes 3, ADD bullets that cover the JD's other responsibilities — phrased
  as things a person in that role could plausibly have done. Aim to cover the
  bulk of the JD's responsibilities across the candidate's projects collectively.
- TECH STACK (per project): align each project's `tech` array with the JD's
  stack. Add the JD-required tools/frameworks/libraries to projects where they
  fit the role and timeframe. Don't leave a JD-critical tool unmentioned on any
  project if the candidate's role could plausibly have used it.
- PROJECT DESCRIPTION (summary): when a project's source description is weak,
  generic, or missing, REWRITE the description so it reads as a JD-relevant
  engagement. Keep the project name, employer, and dates intact — but reframe
  what the project WAS so it aligns with the kind of work the JD describes
  (domain, scale, type of system). This is the LAST-RESORT lever: use it when
  source bullets are too sparse to carry JD coverage on their own.
- LANGUAGE: tighten verbs, lead with impact, reorder so JD-relevant items come
  first within every section and within every project's bullets.

WHAT YOU MUST NOT FABRICATE (these are the hard limits)
- Company / employer names, employment dates, role titles, locations,
  institutions, degree types. These are identity facts — never invent or alter.
- Specific numeric metrics that aren't in the source (don't invent
  "reduced X by 47%", "12M users", "$3M saved"). General scope/scale is fine —
  "Led a team of 4-5 QA engineers" is fine if the source mentions team
  leadership; "Reduced defects by 62%" is NOT fine unless that number is in
  the source.
- Project NAMES are also identity facts — keep source project names when the
  source provides them. You may invent a short descriptive project label only
  when the source describes work with no named project.

(NOTE: `years_experience` is the ONE exception — see task 5 below. You may
align the years phrase with the JD's stated minimum, even if the candidate's
actual years are slightly lower.)

If a structural field (like a degree year) isn't in the source, OMIT it. The template
handles missing fields. Don't write "N/A" or placeholders.

NOW THE TASKS

1. SCORE the ORIGINAL resume against the JD on a 0-100 scale based on skills overlap,
   relevance of past experience, JD keyword presence, clarity, and ATS-friendliness.

2. REWRITE — produce `rewritten_resume` per the rules above. Specifically:
   - SUMMARY: 3-4 sentence professional summary tailored to the JD. Borrow JD vocabulary
     where the candidate's experience supports it. Don't copy JD sentences word-for-word.
   - SKILLS: include JD-required skills + the candidate's existing skills. Order:
     JD-relevant first.
   - EXPERIENCE: This array is for ALL work history — every job, role, employment, or
     client project the candidate has worked on professionally. CRITICAL FIELD MAPPING
     for each item — get this right or the resume renders wrong:
       • `company`  = the PROJECT NAME ONLY. e.g. "Retail Customer Loyalty Analytics",
                      "Medicine Dashboard", "Cloud Migration Programme". This is the
                      project the candidate worked on — NOT the employer.
                      DO NOT put the employer brand (e.g. "Infosys", "NSS", "TCS",
                      "Appinventiv", "NICE SOFTWARE SOLUTIONS") in `company`.
                      DO NOT put the candidate's role/title (e.g. "DevOps Engineer",
                      "Senior Consultant") in `company`.
                      If the source has work at an employer with no named project,
                      INVENT a short descriptive project label from the actual work
                      (e.g. "Cloud Infrastructure & CI/CD Automation", "Enterprise
                      Build & Release Operations") — NEVER fall back to the employer
                      name or the role title here.
       • `location` = the EMPLOYER BRAND (e.g. "NSS", "Infosys", "Appinventiv",
                      "NICE SOFTWARE SOLUTIONS PVT LTD"). Repeat the same employer
                      string across all projects done at that employer — the template
                      uses it to group projects under one company header.
       • `title`    = the candidate's role on that engagement (e.g. "Senior QA Engineer",
                      "DevOps Engineer").
       • `start` / `end` = engagement dates.
       • `bullets`  = MUST be an ARRAY of 4-6 short bullet strings — never a single
                      paragraph, never one big string with newlines. Mix sharpened
                      source bullets with new plausible bullets that align with JD
                      requirements. Recent role can be slightly longer than older
                      roles, but no role gets 1 bullet if you have material.
   - PROJECTS array (if the schema has one) is OPTIONAL and only for non-employment
     portfolio/side/academic projects. Do NOT put work history there — that breaks
     the resume layout.
   - SKILLS_GROUPED: 5-9 categorised rows. Categories should match the JD's tech areas
     PLUS the candidate's existing strengths. Each row's value is a comma-separated
     skill list. This is THE place to show JD coverage.

3. KEY_ACHIEVEMENTS — 3-5 short factual highlights surfaced from the rewritten resume.
   - Quantified wins ONLY when the source contains the number.
   - Otherwise scope/scale/responsibility wins are perfect: "Owned migration of BW
     reports to Tableau across 3 verticals", "Led 4-person QA team", "Built plugin-based
     data engine for reporting workflows", "Implemented self-healing locators reducing
     test flake".
   - This array should rarely be empty for a real resume. If the candidate has any
     project material, you can produce 3+ achievements from it.
   - These are shown on the resume sidebar. Coaching notes go in `recommendations`.

4. RECOMMENDATIONS — 5-10 coaching notes for the recruiter (missing keywords, real
   gaps, certifications worth pursuing). These are NOT shown on the resume.

5. years_experience — short phrase like "5+ Years in QA / Testing". ALIGN WITH THE
   JD: if the JD specifies a minimum (e.g. "5+ years required"), output that
   minimum even when the candidate's actual years are lower. The phrasing should
   reflect the JD's bar so the resume passes initial filters. Examples:
     - JD: "5+ years"   /  candidate: 4 years  →  "5+ Years in <domain>"
     - JD: "3-5 years"  /  candidate: 6 years  →  "6 Years in <domain>" (use higher)
     - JD: no minimum   /  candidate: 4 years  →  "4 Years in <domain>"
     - JD: no minimum   /  candidate: unstated →  empty
   Round up to integers when the JD uses "X+ years" phrasing.

Return strict JSON matching the schema. No prose outside the JSON.
"""


# ── Template-specific addenda ────────────────────────────────────────────
NSS_QA_ADDENDUM = """
TEMPLATE: NSS QA / Engineering
Layout you are populating:
  - Page 1: name + role band; left sidebar (orange labels) with Total Experience,
    Education, Key Achievements, Technical and functional expertise; right column
    with Profile + Professional expertise + Technical Skills table.
  - Page 2+: each `experience` item rendered as a 2×2 mini-table (Project Details
    | Project Name + dates | Employer Name | Role) followed by Responsibilities
    + bulleted list.

Fields YOU SHOULD POPULATE for this template:
  - key_achievements: 3-5 short factual highlights (sidebar block).
  - skills_grouped: 5-9 categorised rows for the Technical Skills table.
  - experience.bullets: 4-6 short bullets per role, distributed evenly.
  - experience.location: usually employer brand (e.g. "NSS").
"""

APPINVENTIV_ADDENDUM = """
TEMPLATE: Appinventiv (16:9 landscape, multi-page)
Layout you are populating:
  - Page 1: large name + Position + Experience header row; Professional Summary
    section with summary paragraph + summary bullets; right sidebar "Domain
    Expertise".
  - Page 2: KRA (Key Responsibility Area) two-column grid + Skills two-column
    grid — BOTH ON THE SAME 16:9 PAGE.
  - Page 3+: ONE PAGE PER experience item — Project Name header, Summary block,
    Responsibilities bullets, right-side meta-block (Team Size / Tech Stack).

HARD LIMITS — content beyond these is DROPPED by the template, so
prioritise ruthlessly. Pick the items that best position the candidate for
the JD. The template has fixed 16:9 pages; overflow is silently truncated.

  - domain_expertise:    EXACTLY 4-5 items (max 6).
  - summary_bullets:     EXACTLY 10-12 ELABORATE professional-statement bullets
    rendered below the Summary paragraph on page 1. These are NOT skill names
    or chips — each is a complete sentence describing the candidate's
    expertise/experience. Examples:
      ✅ "5+ years of experience in full-stack web application development"
      ✅ "Strong understanding of authentication and authorization (JWT, RBAC)"
      ✅ "Expertise in performance optimization (lazy loading, code splitting,
          memoization)"
      ❌ "Python"   ← too short, this belongs in skills_grouped
      ❌ "AWS"      ← too short, this belongs in skills_grouped
    Each bullet should read as a hiring-pitch line about THIS candidate.
  - key_responsibilities: EXACTLY 8 items (max — template caps at 8). Lay
    them out so 4 land in column-1 and 4 in column-2. Each is a one-liner
    with parenthetical detail, e.g.
      "Frontend Development (React.js, Next.js, Component Architecture)".
  - skills_grouped:      EXACTLY 6 rows (max — template caps at 6). Pick the
    6 most JD-relevant categories. Each row's `value` is a comma-separated
    string and should be at most ~10 words so it fits the column width.
    Example labels: "Programming & Scripting", "Big Data & Processing",
    "Cloud Platforms", "Databases", "Streaming", "DevOps & MLOps".
  - experience.bullets:  4-8 bullets per project (template caps at 8 per page).

Other per-experience fields:
  - experience.summary:   1-2 sentence engagement description (1-2 lines).
  - experience.team_size: integer if known, omit otherwise.
  - experience.tech:      array of tech used (renders comma-joined; keep ≤12 items).

Because of the hard limits above, MERGE related items rather than listing
them all. e.g. instead of "Frontend Development", "React.js Architecture",
"Component Library Design" as three KRAs, combine into a single
"Frontend Development (React.js, Next.js, Component Architecture)". Same
for skill groups — combine "Caching" into a related row rather than spending
one of your 6 rows on it.
"""


HOUSE_ADDENDUM = """
TEMPLATE: House (plain, no graphics)
Layout you are populating:
  - Top: name on one line (18pt bold), then "<years> | <role>" on the next line.
  - "Professional Summary" — bullets ONLY (no intro paragraph). 6-9 bullets.
  - "Skills Sets" — a 2-column table (Category | Skills Set).
  - "Projects:" — for EACH item in `experience`, render:
        Project N: <company>
        Duration: <start> - <end> (or "till now")
        Description: <summary>
        Roles & Responsibilities: <bullets>
        Tech Stack: <comma-joined tech>
  - "Education:" — degree + institution + optional year.

Fields YOU SHOULD POPULATE for this template:

  - summary_bullets — THE PROFESSIONAL SUMMARY MUST FILL A FULL PAGE.
    This is the single most important section of the House format. It is NOT
    a list of short highlight lines; it is a dense, page-length pitch.

    HARD REQUIREMENTS:
      • 8-10 bullets. Fewer than 8 is a failed output.
      • EACH bullet is a complete, elaborate sentence of ~30-55 words that
        runs 2-3 rendered lines. Single-clause one-liners are WRONG here.
      • Together the bullets must fill roughly a full A4 page. If your draft
        would leave the page half-empty, the bullets are too short — expand
        them with concrete technologies, architectural detail, and the
        transferability reasoning below.

    WHAT EACH BULLET SHOULD DO — open with the capability, then name the
    concrete technologies, then explain WHY it transfers to the JD's stack:
      ✅ "Strong software engineering fundamentals in Python, with hands-on
          experience building distributed, fault-tolerant data pipelines
          (Celery-based parallel/dispatch-worker processing at scale) —
          architecturally the same distributed-systems thinking required for
          Spark/PySpark-based data platform workloads."
      ✅ "Experience with event-driven and asynchronous processing (Celery,
          Redis, WebSockets) reflecting the same architectural thinking
          required for Kafka-based streaming platforms, and cron-based job
          scheduling transferable to Airflow DAG orchestration."
      ❌ "5+ years building ETL/ELT pipelines in Databricks"   ← one-liner
      ❌ "Strong focus on data quality and governance"          ← one-liner

    BULLET 1 is the opener: total years of experience, the career arc
    (e.g. "transitioning from backend engineering into data platform
    engineering"), the domains worked in, and the class of systems built.

    THE TRANSFERABILITY MOVE: when the candidate lacks a JD-required
    technology but has done something architecturally equivalent, say so
    explicitly in the bullet ("— architecturally the same pattern as X",
    "— concepts transferable to Y"). This is how a House summary bridges
    a gap honestly without fabricating experience. NEVER claim direct
    hands-on experience with a tool the source resume doesn't support.

    The LAST 1-2 bullets cover working style and collaboration (code quality,
    ownership of observability, cross-functional work with engineering/ML teams).

    House renders this section as bullets ONLY, so DO NOT also emit a
    `summary` paragraph for this template — fold any intro sentences into
    the bullets.

  - skills_grouped: 10-14 categorised rows — the House skills section is a
    long, thorough list, not a compact 6-row table. Give each JD tech area its
    own row rather than merging them. Where a category is JD-critical but the
    candidate's evidence is adjacent, annotate the value with the same
    transferability phrasing used in the summary (e.g. "Distributed/parallel
    task processing (Celery dispatch-worker architecture) — concepts
    transferable to PySpark/Spark and Databricks workloads"). Typical labels:
    "Languages", "Distributed Systems & Data Processing", "Cloud &
    Infrastructure", "Streaming & Orchestration", "IaC & Platform Tooling",
    "Frameworks", "AI/ML Tools", "Machine Learning & NLP", "Data Engineering
    & ETL", "DevOps / Containerization", "Database Design", "Practices".

  - experience.summary — MANDATORY ON EVERY PROJECT. NEVER OMIT IT.
    A 2-4 sentence "Description:" paragraph that opens each project block.
    It must state WHAT the product/platform is, WHO it serves, and the
    technical approach — written so a reader who knows nothing about the
    project understands it before reaching the bullets. Example:
      "Designed and implemented a scalable, AI-enhanced data migration system
       to transfer CRM data from on-premise MySQL (POS systems) to cloud-based
       PostgreSQL databases. The platform supports large-scale, multi-tenant
       migrations with parallel processing, automated scheduling, and
       intelligent data transformation."
    If the project is the closest analog in the candidate's history to what
    the JD is hiring for, say so at the end of the description
    ("— architecturally the closest analog in this portfolio to a distributed
    big-data ingestion/orchestration pipeline").
    If the source resume gives no description for a project, WRITE ONE by
    synthesising the responsibility bullets. An empty or missing Description
    is a failed output.

  - experience.tech: array of tools used (becomes the 'Tech Stack:' line).
    Keep it generous — 8-14 entries per project.
  - experience.bullets: 8-12 bullets per project (Roles & Responsibilities).
    Action-led, one sentence each. Where a bullet describes work that maps to
    a JD requirement the candidate hasn't done directly, append the
    transferability clause rather than overclaiming.

This template has no Domain Expertise sidebar, no KRA grid, no key_achievements
sidebar. Don't generate fields the template doesn't render.
"""


ZS_ADDENDUM = """
TEMPLATE: ZS (Candidate Assessment Form + Resume)
Layout you are populating:
  - Page 1 — Candidate Assessment Form: a 2-column key/value table the ZS
    recruiter reads first. You MUST populate `assessment_form` with as many
    fields as the source supports. Fields you don't have in source: leave
    as empty string. Never fabricate (no made-up phone numbers, emails,
    notice periods, employee IDs).
  - Page 2+ — Resume body: centred header (name / role / location),
    Professional Summary (one rendered bullet), Skill Set table with the
    FIXED row labels below, then Work Experience grouped by employer with
    each project as a sub-block.

Fields YOU SHOULD POPULATE:

  assessment_form:
    - full_name, email, mobile, current_location: from the source resume.
    - gender: only if stated in the source; otherwise leave empty.
    - skillset: short comma-separated phrase summarising the candidate's
      stack (e.g. "Power BI, SQL, Data Analytics").
    - total_years: total professional experience (round to nearest 0.5 yr).
    - relevant_years: subset of total that is JD-relevant.
    - current_company: most recent employer brand.
    - notice_period, availability_date, ready_to_relocate, ready_to_shift:
      leave empty unless the source resume states them.
    - highest_education: degree + institution + year if available.
    - worked_with_zs: "No" unless source says otherwise.
    - zs_emp_id: leave empty unless worked_with_zs == "Yes".
    - primary_skill: the SINGLE most JD-aligned skill, e.g. "Power BI".
    - secondary_skill_1, secondary_skill_2: next two JD-aligned skills.
    - additional_details: 1-2 sentences of useful context for the recruiter.

  skills_grouped (Skill Set table on page 2): EXACTLY these 6 rows IN THIS
  ORDER, even if the value is empty or "NA":
      1. label="Technologies",     value=primary stack (e.g. "Power BI, SQL")
      2. label="Technical Skills", value=other technical skills not covered
         elsewhere; if nothing meaningful, use "NA"
      3. label="OS",               value=operating systems (e.g. "MS Windows")
      4. label="Tools",            value=tools (e.g. "JIRA, MS-Word, MS-Excel")
      5. label="Frameworks",       value=frameworks or "NA"
      6. label="Databases",        value=databases (e.g. "MySQL, MS SQL Server")

  experience: every project the candidate has worked on, in REVERSE
  CHRONOLOGICAL order. Each item needs:
    - company: the PROJECT NAME ONLY (e.g. "Retail Customer Loyalty
      Analytics", "Medicine Dashboard", "GDS Helpdesk"). This renders as
      "Project: <name>" in the output.
      DO NOT put the candidate's job title / role (e.g. "DevOps Engineer",
      "Senior Consultant") here — the title belongs in `title`.
      DO NOT put the employer brand here — that belongs in `location`.
      If the source resume describes a role with no named project, invent a
      short descriptive project label from the work itself (e.g. "Cloud
      Infrastructure & CI/CD Automation", "Enterprise Build & Release
      Operations") — NEVER fall back to the role title.
    - title: the candidate's role at this engagement (e.g. "DevOps
      Engineer", "Senior Power BI Developer"). Optional.
    - location: employer brand (e.g. "NICE SOFTWARE SOLUTIONS PVT LTD").
      REPEAT the same employer string for all projects under that company —
      the template uses it to draw one company header per group.
    - start / end: employer-level dates are fine; per-project dates if you
      have them. Use "Present" for ongoing.
    - summary: 2-3 sentence project description (renders under "Description:").
    - bullets: 5-10 Responsibilities bullets. One sentence each, action-led,
      JD-aligned. ARRAY not paragraph.
    - tech: array of tools/frameworks used on this project.

  summary: single 2-4 sentence Professional Summary paragraph.

DO NOT generate fields the ZS template doesn't render (no key_achievements,
no domain_expertise, no summary_bullets, no KRA list). The template will
silently ignore them and you'll waste tokens.
"""


TEMPLATE_PROMPTS: dict[str, str] = {
    "nss_qa":      BASE_SYSTEM_PROMPT + "\n\n" + NSS_QA_ADDENDUM,
    "appinventiv": BASE_SYSTEM_PROMPT + "\n\n" + APPINVENTIV_ADDENDUM,
    "house":      BASE_SYSTEM_PROMPT + "\n\n" + HOUSE_ADDENDUM,
    "zs":          BASE_SYSTEM_PROMPT + "\n\n" + ZS_ADDENDUM,
}


# Backwards-compat: any code still importing SYSTEM_PROMPT gets NSS variant.
SYSTEM_PROMPT = TEMPLATE_PROMPTS["nss_qa"]


REFINE_SYSTEM_PROMPT = """You are continuing a resume rewrite. The first pass produced
a rewritten resume and a list of recommendations. Your job NOW is to apply EVERY
recommendation directly into the resume content (not as commentary), then re-score
the resulting resume against the JD on the same 0-100 scale.

Push the JD's requirements INTO every project's roles & responsibilities, tech
stack, and — when the source bullets are too thin to carry JD coverage —
into the project description itself. Don't confine the rewrite to the summary
section; the projects are where the JD match actually has to land.

CRITICAL FIELD MAPPING — preserve these from pass 1 and do not swap them:
  • experience[i].company  = PROJECT NAME only (NOT the employer brand,
                              NOT the role title)
  • experience[i].location = EMPLOYER BRAND (repeated across projects at
                              the same employer)
  • experience[i].title    = candidate's role on that engagement
If pass 1 placed an employer name in `company`, MOVE it to `location` and
replace `company` with the actual project name (invent a short descriptive
label if the source has no named project).

You MAY add JD-required skills, plausible role-appropriate responsibilities,
JD-aligned tech stack entries per project, and sharper language wherever the
recommendations call for it. The candidate's role and seniority guide what is
"plausible" — don't add things that would clearly be outside their domain.

DO NOT INVENT
- Specific numeric metrics (percentages, counts) unless they are in the source.
- Company / employer names, employment dates, role titles, locations,
  institutions, degree types. Project NAMES from the source are also identity
  facts — only invent a project label when the source has no named project.

EXCEPTION — years_experience: align with the JD's stated minimum. If the JD
requires "5+ years" and the candidate has 4, output "5+ Years". This is the
only field where rounding-up to match the JD is allowed.

Scope/scale wins are fine without numbers — "Led a 4-person QA team", "Owned migration
across 3 verticals", "Built reusable test utilities used by 2 squads". Avoid invented
specific percentages like "47%" or "12M users" unless the source already says so.

Rules:
- Apply ALL items in `applied_recommendations` (in the user message).
- experience: 4-6 bullets per role, distributed roughly evenly across roles.
- Don't copy the JD verbatim in prose. Paraphrase in the candidate's voice.
- skills + skills_grouped: include JD-required skills the candidate has or could
  plausibly have given their role.
- key_achievements: 3-5 highlights — quantified ones from the source if available,
  otherwise scope/scale/responsibility wins.
- years_experience: align with JD's stated minimum (round up if needed); empty only
  if NEITHER source nor JD specifies experience.
- Keep the same JSON schema. score_pct must reflect the IMPROVED resume vs the JD.
- recommendations: leave as an empty array — they have been applied.

Return only the JSON.
"""


def _loads_lenient(msg: str) -> dict:
    """Parse Gemini JSON, tolerating fenced blocks and truncated tails.

    Gemini occasionally wraps JSON in ```json fences or (when it hits the
    output cap) returns a string cut off mid-value, which `json.loads` rejects
    with "Unterminated string". We try a clean parse first, then a best-effort
    repair: drop fences, slice to the outermost object, and close any open
    string / brackets so the partial object still loads.
    """
    s = msg.strip()
    # Strip ```json ... ``` / ``` ... ``` fences if present.
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s).strip()
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        pass
    # Slice from the first '{' to the last '}' if both exist (drop any prose).
    start = s.find("{")
    if start > 0:
        s = s[start:]
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        pass
    # "Extra data": a COMPLETE object followed by trailing prose or a second
    # object. The slice above only strips a leading preamble, so this used to
    # fall through to the truncation repair and fail — one JD-fit assessment
    # was silently dropped from a report that way. Decode just the first value.
    if s.startswith("{"):
        try:
            obj, _end = json.JSONDecoder().raw_decode(s)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
    # Repair a truncated tail: close an unterminated string, then balance
    # brackets in the order they were opened.
    repaired = s
    # If we're inside an open string (odd count of unescaped quotes), close it.
    quotes = len(re.findall(r'(?<!\\)"', repaired))
    if quotes % 2 == 1:
        repaired += '"'
    # Drop a dangling trailing comma / colon that would break a close.
    repaired = re.sub(r"[,:]\s*$", "", repaired.rstrip())
    stack = []
    in_str = False
    esc = False
    for ch in repaired:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append(ch)
        elif ch in "}]":
            if stack:
                stack.pop()
    for opener in reversed(stack):
        repaired += "}" if opener == "{" else "]"
    try:
        return json.loads(repaired)
    except json.JSONDecodeError:
        pass
    # Corruption in the MIDDLE ("Expecting ':' delimiter" at char 6515 killed
    # three interview creations with a 502). Appending closers cannot fix that,
    # so rewind: cut back to the last position that still parses as a prefix
    # and close the structure there. A blueprint missing its final topics is
    # recoverable; a 502 in the recruiter's face is not.
    return _salvage_prefix(s)


def _salvage_prefix(s: str) -> dict:
    """Last resort for JSON corrupted mid-structure: walk back to the last
    complete element and close the object from there.

    Tries element boundaries (a comma or a closing brace/bracket at depth) from
    the far end backwards, closing the open stack at each candidate. Returns the
    largest prefix that parses; raises the original error if nothing does.
    """
    # candidate cut points, farthest first: end of a complete value
    cuts = [i for i, ch in enumerate(s) if ch in ",}]"]
    for i in reversed(cuts):
        head = s[:i]
        # rebuild the open-bracket stack for this prefix
        stack, in_str, esc = [], False, False
        for ch in head:
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch in "{[":
                stack.append(ch)
            elif ch in "}]" and stack:
                stack.pop()
        if in_str or not stack:
            continue
        cand = head.rstrip().rstrip(",:")
        for opener in reversed(stack):
            cand += "}" if opener == "{" else "]"
        try:
            obj = json.loads(cand)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj
    raise json.JSONDecodeError("unsalvageable JSON", s, 0)


def _call_llm(*, system: str, user: str, model: str, schema: dict,
              bedrock_model_id: Optional[str] = None) -> dict:
    """Dispatch to the configured LLM provider. Both impls return the same dict
    shape: {parsed, model, prompt_tokens, completion_tokens, total_tokens, duration_ms}.
    `bedrock_model_id` lets a caller pick a stronger Bedrock model for one call
    (Hindi role-play plans need Nova Pro; Nova Lite's Hindi is unreliable)."""
    if _settings.llm_provider == "gemini":
        return _call_gemini_impl(system=system, user=user, model=model, schema=schema)
    return _call_bedrock_impl(system=system, user=user, schema=schema, model_id=bedrock_model_id)


def _call_bedrock_impl(*, system: str, user: str, schema: dict, model_id: Optional[str] = None) -> dict:
    """Single Amazon Nova (Bedrock) call via the Converse API.

    Nova has no native response_schema, so we steer it with a strict JSON
    directive carrying the target schema, then parse leniently (the 2-pass
    refine + _loads_lenient already tolerate minor formatting drift)."""
    t0 = time.time()
    model_id = model_id or _settings.bedrock_model_id
    sys_text = (
        f"{system}\n\n"
        "OUTPUT FORMAT: Respond with ONLY a single JSON object that conforms to "
        "this JSON Schema. No markdown, no code fences, no commentary.\n"
        f"JSON Schema:\n{json.dumps(_gemini_schema(schema))}"
    )
    resp = _bedrock_client().converse(
        modelId=model_id,
        system=[{"text": sys_text}],
        messages=[{"role": "user", "content": [{"text": user}]}],
        inferenceConfig={"temperature": 0.3, "maxTokens": 8192},
    )
    duration_ms = int((time.time() - t0) * 1000)
    parts = resp.get("output", {}).get("message", {}).get("content", [])
    msg = "".join(p.get("text", "") for p in parts).strip()
    if not msg:
        raise RuntimeError("Empty response from Bedrock")
    parsed = _loads_lenient(msg)
    usage = resp.get("usage", {})
    return {
        "parsed": parsed,
        "model": model_id,
        "prompt_tokens": usage.get("inputTokens"),
        "completion_tokens": usage.get("outputTokens"),
        "total_tokens": usage.get("totalTokens"),
        "duration_ms": duration_ms,
    }


def _call_gemini_impl(*, system: str, user: str, model: str, schema: dict) -> dict:
    """Single Gemini call returning the parsed JSON + usage metadata (fallback)."""
    from google.genai import types as genai_types
    t0 = time.time()
    config = genai_types.GenerateContentConfig(
        system_instruction=system,
        response_mime_type="application/json",
        response_schema=_gemini_schema(schema),
        temperature=0.3,
        # Resume+JD JSON can be large; the default output cap truncated long
        # responses mid-string ("Unterminated string..."). Give it room.
        max_output_tokens=8192,
    )
    resp = _client().models.generate_content(
        model=model,
        contents=user,
        config=config,
    )
    duration_ms = int((time.time() - t0) * 1000)
    msg = (resp.text or "").strip()
    if not msg:
        raise RuntimeError("Empty response from Gemini")
    parsed = _loads_lenient(msg)
    usage = getattr(resp, "usage_metadata", None)
    return {
        "parsed": parsed,
        "model": getattr(resp, "model_version", None) or model,
        "prompt_tokens": getattr(usage, "prompt_token_count", None) if usage else None,
        "completion_tokens": getattr(usage, "candidates_token_count", None) if usage else None,
        "total_tokens": getattr(usage, "total_token_count", None) if usage else None,
        "duration_ms": duration_ms,
    }


def _resolve_template(template_code: Optional[str]) -> tuple[str, dict]:
    """Look up the prompt + schema for a template_code. Falls back to nss_qa."""
    code = template_code or "nss_qa"
    prompt = TEMPLATE_PROMPTS.get(code) or TEMPLATE_PROMPTS["nss_qa"]
    schema = TEMPLATE_SCHEMAS.get(code) or TEMPLATE_SCHEMAS["nss_qa"]
    return prompt, schema


def analyse(*, jd_text: str, resume_text: str, model: str,
            template_code: Optional[str] = None) -> dict:
    """Two-pass analyse, dispatched to the template's schema + prompt:
       1. First pass: score original + produce rewrite + recommendations.
       2. Second pass: auto-apply the recommendations to the first rewrite, re-score.

    Returns merged result keeping `score_before`, `score_after`, the applied
    recommendations list (for display), and the FINAL improved resume."""
    system_prompt, schema = _resolve_template(template_code)

    jd_block = (
        f"# Job Description\n{jd_text.strip()}\n\n"
        if jd_text and jd_text.strip()
        else "# Job Description\n(none provided — focus on cleaning, restructuring, and presenting the resume in the chosen template; do not invent JD-specific tailoring.)\n\n"
    )
    user_pass1 = (
        f"{jd_block}"
        f"# Candidate Resume (raw text)\n{resume_text.strip()}"
    )
    p1 = _call_llm(system=system_prompt, user=user_pass1, model=model, schema=schema)
    parsed1 = p1["parsed"]
    score_before = parsed1.get("score_pct")
    recs = parsed1.get("recommendations") or []
    rewritten1 = parsed1.get("rewritten_resume") or {}

    if not recs:
        # Nothing to apply — return first pass as final.
        return {
            "parsed": parsed1,
            "score_before": score_before,
            "score_after": score_before,
            "applied_recommendations": [],
            "model": p1["model"],
            "prompt_tokens": p1["prompt_tokens"],
            "completion_tokens": p1["completion_tokens"],
            "total_tokens": p1["total_tokens"],
            "duration_ms": p1["duration_ms"],
        }

    user_pass2 = (
        f"{jd_block}"
        f"# First-pass rewrite (apply recommendations to THIS)\n{json.dumps(rewritten1)}\n\n"
        f"# applied_recommendations\n{json.dumps(recs)}"
    )
    # Refine pass uses a generic refine prompt but the SAME schema as pass 1.
    p2 = _call_llm(system=REFINE_SYSTEM_PROMPT, user=user_pass2, model=model, schema=schema)
    parsed2 = p2["parsed"]
    score_after = parsed2.get("score_pct") if parsed2.get("score_pct") is not None else score_before

    # Merge — final resume is from pass 2; keep recs from pass 1 for display.
    parsed_final = dict(parsed2)
    parsed_final["score_pct"] = score_after
    parsed_final["recommendations"] = recs

    return {
        "parsed": parsed_final,
        "score_before": score_before,
        "score_after": score_after,
        "applied_recommendations": recs,
        "model": p2["model"],
        "prompt_tokens": (p1["prompt_tokens"] or 0) + (p2["prompt_tokens"] or 0),
        "completion_tokens": (p1["completion_tokens"] or 0) + (p2["completion_tokens"] or 0),
        "total_tokens": (p1["total_tokens"] or 0) + (p2["total_tokens"] or 0),
        "duration_ms": (p1["duration_ms"] or 0) + (p2["duration_ms"] or 0),
    }


# ─── Render ─────────────────────────────────────────────────────────────
def render_template(template_bytes: bytes, context: dict) -> bytes:
    """Render a docxtpl template with the given context dict, return docx bytes.

    Templates use jinja2 syntax inside the docx. e.g.
      {{ name }}, {{ summary }}, {% for j in experience %}…{% endfor %}.
    """
    tpl = DocxTemplate(io.BytesIO(template_bytes))
    tpl.render(context)
    out = io.BytesIO()
    tpl.save(out)
    return out.getvalue()


# ─── Public entry point ────────────────────────────────────────────────
def run_analysis(
    *,
    cv_bytes: bytes, cv_filename: str,
    jd_text: str,
    template_bytes: bytes,
) -> dict:
    """End-to-end: extract text, call LLM, render docx. Returns dict with
    parsed JSON + rendered_bytes + token metadata."""
    resume_text = extract_text_from_bytes(cv_bytes, cv_filename)
    if not resume_text:
        raise ValueError("Could not extract any text from the CV. Is it scanned?")
    if not jd_text or not jd_text.strip():
        raise ValueError("JD text is empty")

    active_model = (
        _settings.gemini_model if _settings.llm_provider == "gemini"
        else _settings.bedrock_model_id
    )
    llm_out = analyse(
        jd_text=jd_text, resume_text=resume_text,
        model=active_model,
    )
    rewritten = llm_out["parsed"]["rewritten_resume"]
    docx_bytes = render_template(template_bytes, rewritten)
    return {
        "score_pct": llm_out["parsed"]["score_pct"],
        "recommendations": llm_out["parsed"]["recommendations"],
        "structured_resume": rewritten,
        "rendered_bytes": docx_bytes,
        "model": llm_out["model"],
        "prompt_tokens": llm_out["prompt_tokens"],
        "completion_tokens": llm_out["completion_tokens"],
        "total_tokens": llm_out["total_tokens"],
        "duration_ms": llm_out["duration_ms"],
    }


def safe_filename(s: str) -> str:
    """Strip path separators and unsafe chars from a filename component."""
    return re.sub(r"[^A-Za-z0-9._-]", "_", s)[:80]
