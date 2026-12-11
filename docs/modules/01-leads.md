# 01 — Leads

## Purpose

Track inbound and outbound leads (companies or individuals we want to do
business with) from first touch to qualification, then promote to a Vendor
or Client company. Replaces ad-hoc spreadsheets and disconnected inbox
threads.

## Audience & roles

| Role | Capability |
|---|---|
| **admin** | Full CRUD on every lead, can reassign, bulk-import, manage custom fields |
| **manager** | CRUD on team's leads; bulk actions on owned leads |
| **member** | CRUD on own leads; read-only on shared/visible leads |

## Key concepts

- **Lead** — a single record representing a sales opportunity (a person,
  with a company, status, owner, source, and a pile of activity).
- **Owner** — the user responsible for working the lead. Drives the "my
  pipeline" view.
- **Status** — `new → contacted → qualified → proposal → negotiation → won
  / lost / on_hold`. Custom statuses configurable.
- **Source** — where the lead came from (referral, inbound form, LinkedIn,
  list, …). Drives source-attribution reports.
- **Conversion** — promoting a `won` lead into a Vendor or Client company
  (see [08 — Conversions](08-conversions.md)).

## Workflows

### W1 — Capture a lead manually

1. User clicks **+ New Lead** on `/admin/leads`.
2. Modal collects: name, email, phone, company name, status, source,
   owner (defaults to current user), tags, custom fields.
3. On save: lead persisted, activity row written (`lead_created`),
   notification fired to assigned owner if not the creator.
4. Drawer opens with the new lead.

### W2 — Bulk-import leads from CSV

1. Admin/manager opens `/admin/leads` → **Import**.
2. Uploads CSV with header row. Required columns: `name`, `email`.
   Optional: `phone, company, status, source, owner_email, tags, …`.
3. Preview shows row count, column mapping, validation errors.
4. On confirm: rows created in a single transaction. Duplicates (by email)
   are skipped with reason logged.
5. Result page shows `created / skipped / failed` totals + downloadable
   error CSV.

### W3 — Work a lead day-to-day

1. Owner opens `/admin/leads`, filters to **My Open Leads**.
2. Clicks a row → drawer opens with tabs: Overview / Activity / Email /
   Tasks / Documents / Custom Fields.
3. Logs a call / sends an email / creates a follow-up task. Each writes
   to the activity log.
4. Updates status as the lead moves down funnel. Status change notifies
   the owner's manager.

### W4 — Qualify and convert

1. Lead reaches `qualified` or later.
2. Owner clicks **Convert** in the drawer.
3. Picks target type — Vendor or Client.
4. Form auto-fills company fields from the lead. Owner reviews.
5. On confirm: a Company row is created, the lead is marked `won`, a
   Conversion record links the two, and activity is stamped on both.

### W5 — Mark lost / on-hold

1. Owner sets status to `lost` or `on_hold`.
2. Modal asks for **reason** (admin-configured dropdown) and optional note.
3. Reason persisted on the lead; rolls up into Loss-Reason report.

### W6 — Reassign ownership

1. Admin/manager selects rows in the grid.
2. **Bulk → Reassign** → pick new owner.
3. All selected leads updated; old + new owner notified; activity row
   per lead.

### W7 — Merge duplicates

1. Admin opens both leads, clicks **Merge** on one.
2. Picks the survivor; selects which fields to keep from each side.
3. The non-survivor is soft-deleted; its activity, tasks, emails
   re-parented to the survivor.

## Screens

| URL | Audience | Purpose |
|---|---|---|
| `/admin/leads` | All | Grid + filters + bulk actions |
| `/admin/leads?id=…` | All | Lead drawer |
| `/admin/settings/custom-fields` *(admin)* | admin | Lead custom-field defs |

## Data model

- `leads` — the row. FK `owner_id → users`, optional `company_id → companies`.
- `activity` — append-only audit. Filtered by `entity_type='lead'`.
- `lead_custom_field_values` — JSONB keyed by field UUID.

## APIs

- `GET /api/leads?status=…&owner_id=…&q=…` — list (paginated, scoped by role)
- `POST /api/leads` — create
- `PATCH /api/leads/{id}` — update
- `DELETE /api/leads/{id}` — soft-delete (admin)
- `POST /api/leads/bulk-reassign` — bulk owner change
- `POST /api/leads/import` — CSV import (multipart)
- `POST /api/leads/{id}/convert` — convert to company

## Validations & edge cases

- Email uniqueness is **soft** — duplicates allowed, but flagged in the
  list as a warning badge.
- Owner must be active. Reassigning to deactivated user blocked.
- Status transitions are unconstrained (any → any) but each writes audit.
- Bulk import capped at 5,000 rows per file.

## Notifications & emails fired

- Lead assigned → in-app notification to new owner
- Status moved to `won` → notification to owner's manager
- Reassignment → in-app to old + new owner

No transactional email (SES) is sent for lead actions. Outbound email to
the lead is user-composed via Gmail OAuth.

## Audit trail

Every write to `leads` produces an `activity` row with diff JSON. Append-
only. Visible in the **Activity** tab of the drawer.

## Reports

- Pipeline by status
- Pipeline by source
- Pipeline by owner
- Loss-reason breakdown
- Aging (days in current status)
- Conversion funnel (lead → qualified → won → converted)

## Configuration

- Statuses + colors at `/admin/settings/leads` (admin)
- Sources at `/admin/settings/leads`
- Loss reasons at `/admin/settings/leads`
- Custom fields at `/admin/settings/custom-fields` (definition set: `lead`)
