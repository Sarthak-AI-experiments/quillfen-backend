# 03 — Candidates

## Purpose

Manage the talent pool — sourced through vendors or directly — from first
profile capture through interview cycles and final hire / reject. The
candidate record is the spine that connects résumés, vendors, clients,
interviews, and outcomes.

## Audience & roles

| Role | Capability |
|---|---|
| **admin** | Full CRUD, bulk-import résumés, configure custom fields |
| **manager** | CRUD on team's candidates |
| **member** | CRUD on own; read on shared |

## Key concepts

- **Candidate** — person record: contact info, current employer, skills,
  experience, résumé(s), vendor (if sourced via one).
- **Stage** — `new → screening → submitted → interviewing → offered →
  hired / rejected / on_hold / withdrawn`.
- **Engagement linkage** — when a candidate is submitted to a Client's
  open role, an Engagement is associated.
- **Résumé** — file attached to the candidate; current vs historical
  versions tracked.
- **Resume Renderer** — system can produce a branded DOCX/HTML résumé
  from a candidate's structured profile (`resume_renderer_docx.py`).

## Workflows

### W1 — Add a candidate manually

1. `/admin/candidates` → **+ New Candidate**.
2. Form: name, email, phone, current company, skills (tag picker),
   experience years, location, source, vendor (optional), owner, custom
   fields.
3. Save. Activity row written, owner notified.

### W2 — Bulk-import résumés

1. Admin uploads a folder of PDF/DOCX résumés on `/admin/candidates` →
   **Import résumés**.
2. Each file is parsed (name + email + phone extraction); candidate rows
   created. Failed parses listed for manual entry.
3. Cap: 200 résumés per batch.

### W3 — Submit a candidate to a client engagement

1. Open candidate drawer → **Submit to engagement** action.
2. Picks a Client + active Engagement.
3. Stage moves to `submitted`. A submission record links candidate ↔
   engagement. Client owner notified.
4. Branded résumé (DOCX) auto-rendered and attached to the submission
   email if "Send résumé" is checked.

### W4 — Run an interview cycle

See [04 — Engagements & Interviews](04-engagements-interviews.md). From
the candidate side: each interview moves the stage forward and writes
activity. Final disposition (hired / rejected) is recorded on the
interview, which propagates to the candidate.

### W5 — Hire (mark as joined)

1. From the drawer, action **Mark Hired**.
2. Modal: joining date, salary, role title, billing details.
3. Stage → `hired`. A `Conversion` record is created (candidate → hire).
4. Optionally triggers an Onboarding (admin checks "Start onboarding").

### W6 — Reject / withdraw / hold

1. Action menu → choose reason (admin-configured) + free-text note.
2. Stage updated. If `rejected`, candidate flagged — re-engagement
   needs override.

### W7 — Re-engage a previously rejected candidate

1. Open archived candidate.
2. **Re-open** action (admin/manager only).
3. Stage reset to `new`. Audit row records the reopen + reason.

### W8 — Render branded résumé

1. From the drawer → **Render résumé**.
2. System collates structured profile (summary, experience, education,
   skills, achievements) and renders DOCX (or HTML preview).
3. The DOCX renderer derives 3-4 achievement highlights from project
   bullets when `key_achievements` is empty (length 20–120 chars), so
   the section never disappears (see
   [resume_renderer_docx.py:381](../../crm-api/app/services/resume_renderer_docx.py#L381)).
4. Output downloaded or attached to outgoing email.

## Screens

| URL | Audience | Purpose |
|---|---|---|
| `/admin/candidates` | All | Grid + filters |
| `/admin/candidates?id=…` | All | Drawer |
| `/admin/candidates/import` *(admin)* | admin | Résumé bulk-import |
| `/admin/settings/custom-fields` *(admin)* | admin | `candidate` defs |

## Data model

- `candidates` — main row. FKs: `owner_id`, `vendor_id → companies (kind=vendor)`.
- `candidate_resumes` — versioned files (S3 keys + uploaded_at + label).
- `candidate_submissions` — join to engagements with submitted_at, status.
- `activity` — entity_type `'candidate'`.

## APIs

- `GET /api/candidates?stage=…&owner_id=…&q=…`
- `POST /api/candidates`
- `PATCH /api/candidates/{id}`
- `POST /api/candidates/{id}/submit` — submit to engagement
- `POST /api/candidates/{id}/hire` — mark hired
- `POST /api/candidates/{id}/render-resume` — return DOCX presigned URL
- `POST /api/candidates/import` — multipart résumé upload

## Validations & edge cases

- Email soft-unique (warn).
- Vendor must have `kind=vendor` (enforced FK + check).
- Hiring without a parent engagement allowed (direct hire) — Conversion
  still created with `engagement_id = null`.
- Résumé file size cap: 10 MB. Allowed: PDF, DOC, DOCX.

## Notifications & emails fired

- Submission → in-app to client owner
- Hired → in-app to admin & owner; SES email if `start_onboarding=true`
  (delegated to onboarding module)
- Rejected → in-app to owner

## Audit trail

`activity` rows for every state transition + résumé upload + submission
+ hire. Append-only.

## Reports

- Funnel (stage counts)
- Time-in-stage (aging)
- Source / vendor performance
- Hire vs. reject ratio per recruiter

## Configuration

- Stages, sources, rejection reasons at `/admin/settings/candidates`
- Skill taxonomy (tag autocomplete) at `/admin/settings/candidates`
- Custom fields at `/admin/settings/custom-fields` (set: `candidate`)
