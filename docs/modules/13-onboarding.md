# 13 — Onboarding

## Purpose

Replace the "email PDF + chase forever" hiring paperwork with a
candidate-facing checklist, HR review queue, BGV (background
verification) tracking, versioned document uploads, and per-step custom
fields. Auto-promotes the candidate user to `member` on completion.

## Audience & roles

| Role | Capability |
|---|---|
| **admin** | Manage templates; reopen any onboarding; act as HR |
| **manager** | HR review queue for owned onboardings |
| **member** | Read own historical onboarding (if applicable) |
| **candidate** | Sees only `/onboarding` until completion |

## Key concepts

- **Onboarding** — single row per (user, kind=onboarding) tracking the
  candidate's progress through a checklist.
- **Document template** — admin-defined item on the checklist (govt ID,
  payslip, NDA, BGV report, …).
- **Document** — a candidate's (or HR's) actual uploaded file against a
  template. **Versioned** — re-uploads create new rows; old rows go
  `superseded`.
- **BGV** — background verification status: `not_started → initiated →
  in_progress → cleared | discrepancy | failed`.
- **Lifecycle** —
  ```
  invited → started → docs_in_progress → docs_submitted
        → bgv_in_progress → bgv_completed → hr_review → completed
                                                     → rejected (terminal)
                                                     → withdrawn
  ```

## Workflows

### W1 — HR: invite candidate

1. `/admin/onboarding` → **+ Invite Candidate**.
2. Form: name, email, target role, joining date, owner (default = me),
   custom fields.
3. On submit (see [09, W3](09-auth-users.md#w3)):
   - `users` row created, role `candidate`
   - `onboardings` row in state `invited`
   - `candidate_invite_tokens` row, 14-day TTL
   - SES email sent with magic link
4. Onboarding appears in HR queue as `invited`.

### W2 — Candidate: accept invite

1. Click magic link → `/onboarding/accept` → set password.
2. Token consumed, user logged in, redirected to `/onboarding`.
3. Onboarding state auto-moves to `started`.

### W3 — Candidate: upload docs

1. `/onboarding` shows the checklist with status icons + due hints.
2. Click a row → upload modal:
   - Presigned PUT to S3
   - Optional note
   - Server validates MIME + max size
3. First upload moves state `started → docs_in_progress`.
4. Re-uploading a doc creates a new version (`version + 1`); old row
   marked `superseded`. Nothing destroyed.
5. When **every required, candidate-uploaded** template has a current
   non-rejected document, state auto-moves to `docs_submitted`.

### W4 — HR: review docs

1. HR queue (`/admin/onboarding`) filterable by state.
2. Drawer shows full checklist, audit timeline, decision actions per
   doc:
   - **Approve** → moves the onboarding forward
   - **Reject** → candidate sees the rejection note, must re-upload
   - **Request resubmit** → softer than reject; asks for clearer copy

### W5 — HR: BGV tracking

1. Drawer's BGV section: dropdown for current status.
2. Each change writes `bgv_status_changed` audit step (before/after).
3. `initiated|in_progress` → onboarding state `bgv_in_progress`.
4. `cleared|discrepancy|failed` → state `bgv_completed`.
5. HR uploads the BGV report file (which is itself an `hr_uploaded`
   template).

### W6 — Outbound docs (NDA, offer letter)

1. Templates flagged `outbound = true`: HR shares the doc, candidate
   counter-signs and re-uploads.
2. HR initial upload appears in candidate's checklist with **Download**
   + **Sign & re-upload** prompt.
3. Versioning preserves the chain (HR original → candidate signed
   version).

### W7 — HR: mark complete

1. Drawer → **Mark Complete** button (allowed from any non-terminal
   state — no order requirement).
2. System:
   - State → `completed`
   - User role flips `candidate → member`
   - `hire_date` stamped if not already
   - SES welcome email + in-app pings
   - Sidebar populates on candidate's next nav

### W8 — HR: reject / candidate withdrawal

| Path | Effect |
|---|---|
| HR rejects | State → `rejected`; user `active=false`; account locked |
| Candidate withdraws (HR records this) | State → `withdrawn`; same lockout |

### W9 — Admin: reopen

1. Admin opens a `completed | rejected | withdrawn` onboarding.
2. **Reopen** action → state reverts to `hr_review`.
3. If user was deactivated on rejection, they're re-activated.

### W10 — Admin: template management

1. `/admin/settings/onboarding-templates` (admin only).
2. CRUD on templates: code, name, description, category, kind
   (`onboarding|offboarding`), required, multi_file, hr_uploaded,
   outbound, allowed_mime_types, max_size_mb, order.
3. **Seed defaults** button installs the standard 17-template checklist
   (govt IDs, payslips, NDA, offer letter, BGV consent, …).

## Screens

| URL | Audience | Purpose |
|---|---|---|
| `/onboarding` | candidate | Active checklist |
| `/onboarding/accept?token=…` | public | Set password from invite |
| `/admin/onboarding` | admin/manager | HR queue + drawer |
| `/admin/settings/onboarding-templates` | admin | Template CRUD + seed |

## Data model

- `onboardings` — main row, `kind='onboarding'`, FK `user_id`,
  `owner_id`, state machine columns.
- `onboarding_documents` — versioned uploads (`version`, `superseded`).
- `onboarding_doc_templates` — kind-discriminated template catalogue.
- `onboarding_steps` — audit log.
- `candidate_invite_tokens` — magic-link tokens.
- Custom field sets: `onboarding`, `onboarding_document`,
  `onboarding_doc_template`.

## APIs

- `POST /api/onboardings` — invite a candidate
- `GET /api/onboardings?state=…&owner_id=…` — HR queue
- `GET /api/onboardings/{id}` — drawer detail
- `PATCH /api/onboardings/{id}` — edit any field (HR/admin)
- `POST /api/onboardings/{id}/mark-complete`
- `POST /api/onboardings/{id}/reject`
- `POST /api/onboardings/{id}/withdraw`
- `POST /api/onboardings/{id}/reopen` (admin)
- `POST /api/onboarding-documents` — upload (multipart-or-presigned)
- `POST /api/onboarding-documents/{id}/decide` — approve/reject/resubmit
- `PATCH /api/onboardings/{id}/bgv` — set BGV status

## Validations & edge cases

- Document MIME + size enforced server-side per template.
- Versioning ensures full document history; nothing is hard-deleted.
- `docs_submitted` calc looks only at **required** + **candidate-uploaded**
  templates (HR-uploaded ones don't gate this transition).
- Reopen re-activates deactivated users automatically.

## Notifications & emails fired

- Invite (SES) — magic link
- Document approved / rejected / resubmit-requested → in-app + SES to
  candidate
- HR queue updates (new uploads) → in-app to HR owner
- Welcome email on completion (SES)

## Audit trail

`onboarding_steps` rows for: created, invited, started, doc_uploaded,
doc_approved, doc_rejected, resubmit_requested, docs_submitted,
bgv_status_changed, hr_review, completed, rejected, withdrawn, edited,
reopened. Append-only with JSONB diffs.

## Reports

- Funnel (counts per state)
- Per-HR workload
- Stuck list (idle ≥ N days)
- BGV pipeline (status counts)

## Configuration

- `/admin/settings/onboarding-templates` (admin) — templates + seed
- Custom fields under `/admin/settings/custom-fields`
