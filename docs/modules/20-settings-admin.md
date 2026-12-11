# 20 — Settings & Administration

## Purpose

The admin control plane: user management, integrations, security
posture, module-specific configuration, and the operational levers HR
and admins need to run the platform day-to-day.

## Audience & roles

Most settings pages are **admin-only**; a handful are visible to
managers (read-only) so they can see the rules they operate under.

## Settings page catalogue

| URL | Audience | What it controls |
|---|---|---|
| `/admin/settings/users` | admin | User CRUD; role; manager; gender; hire/exit; probation; active flag |
| `/admin/settings/security` | admin | Password policy; session TTLs; MFA toggle (roadmap) |
| `/admin/settings/integrations` | admin | Gmail, Google Calendar, SES status |
| `/admin/settings/notifications` | admin | Per-event in-app + SES toggles |
| `/admin/settings/custom-fields` | admin | All definition sets ([19](19-custom-fields.md)) |
| `/admin/settings/leads` | admin | Statuses, sources, loss reasons |
| `/admin/settings/companies` | admin | Statuses, industries, sizes |
| `/admin/settings/candidates` | admin | Stages, sources, rejection reasons, skill taxonomy |
| `/admin/settings/engagements` | admin | Engagement statuses, lost reasons, interview modes |
| `/admin/settings/tasks` | admin | Priorities + colors |
| `/admin/settings/email-templates` | admin | Email + cadence templates |
| `/admin/settings/email` | admin | Inbound auto-link rules |
| `/admin/settings/cadences` | admin | Working hours, send window, cap/day |
| `/admin/settings/conversions` | admin | Reversal reasons |
| `/admin/settings/attendance` | admin | Leave types, policies, holidays, comp-off, CSV import |
| `/admin/settings/projects` | admin | Default colors |
| `/admin/settings/timesheets` | admin | Default work hours |
| `/admin/settings/onboarding-templates` | admin | Onboarding + offboarding templates (kind toggle); seed defaults |
| `/admin/settings/offboarding` | admin | Reason categories |
| `/admin/settings/lms` | admin | Default thresholds, cooldown |

## Workflows

### W1 — Onboard a new admin

1. Existing admin opens `/admin/settings/users`.
2. **+ New User** → email, name, role `admin`, manager (optional).
3. Set initial password or trigger a reset email.
4. New admin signs in, lands on `/admin`. Has access to every settings
   page automatically.

### W2 — Connect SES (one-time)

1. AWS-side: verify domain (DKIM), request prod-access (sandbox exit).
2. Set env vars on EB:
   - `SES_FROM_EMAIL=contact@example.com`
   - `SES_REGION=us-west-2`
   - `EMAIL_DRY_RUN=false`
3. Restart app via EB.
4. `/admin/settings/integrations` will show "SES: connected".
5. Run `POST /api/admin/notifications/test-send` to confirm delivery.

### W3 — Configure leave catalogue (Day-1 setup)

See [10, W1-W3](10-attendance-leave.md). Roughly: define types →
attach policies → import balances via CSV → create holidays. Done in
a single sitting.

### W4 — Seed onboarding templates

1. `/admin/settings/onboarding-templates`.
2. Click **Seed defaults** to install the standard 17-template
   checklist (govt IDs, payslips, NDA, BGV consent, …).
3. Adjust per organisation: toggle `required`, change `max_size_mb`,
   reorder, add custom templates.

### W5 — Configure security policy

1. `/admin/settings/security` → password complexity (min length, mixed
   case, digits), reset TTL, refresh-token TTL.
2. Changes take effect on the next login / refresh cycle. No bulk
   invalidation of existing sessions.

### W6 — Roll out a new field globally

1. `/admin/settings/custom-fields` → pick set → **+ New Field**.
2. Field renders immediately on every relevant form.
3. (Optional) Toggle the field as a column in the entity grid.
4. Notify users via in-app system message (one-off broadcast feature is
   roadmap; meanwhile, a Slack / email update outside the app).

### W7 — Reset / rotate a user's access

1. `/admin/settings/users` → row menu → **Send password reset**.
2. SES email goes out with single-use token (1-hour TTL).
3. To force logout right now: deactivate (`active=false`) then
   reactivate; in-flight tokens are invalidated on the next request.

### W8 — Deactivate a leaving employee

The supported path is the offboarding flow ([14](14-offboarding.md))
which sets `active=false` + `exit_date` automatically on **Mark
Complete**. Using `/admin/settings/users` to flip `active` directly is
allowed but bypasses the audit / paperwork that offboarding captures.

### W9 — Roll out templates / cadences org-wide

1. `/admin/settings/email-templates` — create template; pin to a
   category.
2. `/admin/cadences` — author a cadence using these templates; publish.
3. Managers / admins can then enroll their team's leads/candidates.

### W10 — Configure per-event notification preferences

1. `/admin/settings/notifications` → table of event kinds × channels.
2. Toggle in-app / SES per row.
3. Saved instantly; affects future fires only.

## Screens

See the full table at the top of this document.

## Data model

- `users`, `password_reset_tokens`, `refresh_tokens` — auth/identity.
- `notification_events` — per-event toggles.
- Module-specific config tables (`leave_types`, `leave_policies`,
  `holidays`, `onboarding_doc_templates`, `lms_categories`,
  `email_templates`, `cadences`, `custom_field_definitions`, …).

## APIs

Per-page CRUD endpoints; representative samples already covered in
each module's doc. Admin-only ones include:

- `POST /api/admin/notifications/test-send`
- `POST /api/admin/users/{id}/send-reset`
- `POST /api/admin/audit/export`

## Validations & edge cases

- Cannot demote the only remaining admin to a lower role.
- Cannot deactivate the only remaining admin.
- Setting changes never auto-rerun historical workflows (e.g. tightening
  a leave policy doesn't retro-invalidate already-approved leaves).
- Some module-specific settings (e.g. removing a leave type that has
  active balances) are blocked with a clear error.

## Notifications & emails fired

- Password reset (SES)
- Role change → in-app to user
- Account deactivated → in-app to user (best effort; if active=false
  takes effect first, the user sees a logout instead)

## Audit trail

Admin actions are written to `activity` with entity_type matching the
target (`user`, `custom_field_definition`, `leave_type`, etc.). Diffs
JSONB.

## Reports

- Admin action log (filtered `activity` view by actor role = admin)
- Setting-change frequency
- Stale invites (sent > 7 days, not accepted)
- Inactive users (no login > 90 days)

## Operational reference

- **Tech stack**: FastAPI 0.115, SQLAlchemy 2.0, Alembic, Pydantic 2,
  Postgres on RDS, Celery + Redis (cadence sender, ad-hoc jobs),
  Next.js 15, React 19 RC, Ant Design, Tailwind, ag-grid, `@dnd-kit`.
- **Email**: SES v2 (50k/day) for system; Gmail OAuth for user.
- **Files**: S3 with presigned upload/download.
- **PDFs**: ReportLab.
- **Auth**: JWT (access ~60m, refresh 7d, concurrency-guarded refresh).
- **Hosting**: Elastic Beanstalk (Amazon Linux 2023), single instance,
  multi-instance ready. GitHub Actions for CI + deploy.
- **CI**: Fresh Postgres + Alembic round-trip + `alembic check` + smoke
  import. Fails the PR on migration drift.
- **Deploy**: predeploy hook runs `alembic upgrade head` against RDS
  before serving the new version. Migration failure aborts deploy.

## Open questions / roadmap

- Per-user notification preferences (opt-out per kind)
- Org-wide broadcast banner
- Tamper-evident audit hashing for high-compliance customers
- Saved-view subscriptions (scheduled email digests of reports)
- MFA
