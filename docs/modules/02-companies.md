# 02 — Companies (Vendors & Clients)

## Purpose

Single source of truth for every organization Acme transacts with —
**Vendors** (we source talent from them or buy services) and **Clients**
(we sell to them). One table, two surfaces.

## Audience & roles

| Role | Capability |
|---|---|
| **admin** | Full CRUD, can switch a company's `kind` between vendor/client |
| **manager** | CRUD on team-owned companies; bulk actions on owned set |
| **member** | CRUD on own companies; read-only on others |

## Key concepts

- **Company** — a legal entity row with `kind ∈ {vendor, client}`.
- **Owner** — relationship manager.
- **Linked candidates** — for vendors, the candidates they've supplied.
- **Linked engagements** — for clients, active job orders / engagements.
- **Status** — `active / on_hold / churned / blacklisted` (admin-config).

## Workflows

### W1 — Create a company directly

1. User clicks **+ New Vendor** (or **+ New Client**) on the relevant grid.
2. Modal: name, website, industry, size, address, owner, status, tags,
   custom fields. `kind` is set by the page they came from.
3. On save: company persisted, activity row, owner notified.

### W2 — Promote a Lead to a Company

See [01 — Leads, W4](01-leads.md#w4--qualify-and-convert) and
[08 — Conversions](08-conversions.md). Net effect: a Company row appears
linked to the source Lead via a `conversions` row.

### W3 — Link candidates to a vendor

1. Open the Vendor drawer → **Candidates** tab.
2. Click **Add candidate** → search picker → select.
3. Persisted as a `candidate.vendor_id` FK update; activity on both sides.

### W4 — Track engagements with a client

1. Open the Client drawer → **Engagements** tab.
2. Click **+ New Engagement** → role title, headcount, rate, start/end dates.
3. Engagement is a sub-record (see [04](04-engagements-interviews.md))
   that drives the Interview funnel.

### W5 — Reassign / merge / archive

Same patterns as Leads — `bulk-reassign`, `merge`, soft-delete.

### W6 — Switch kind (vendor ↔ client)

Admin-only. From the drawer's **Settings** tab. A company may legitimately
be both a vendor and a client; in that case create two records and link
them via `related_company_id`.

## Screens

| URL | Audience | Purpose |
|---|---|---|
| `/admin/vendors` | All | Vendor grid |
| `/admin/clients` | All | Client grid |
| `/admin/vendors?id=…` / `/admin/clients?id=…` | All | Drawer |
| `/admin/settings/custom-fields` *(admin)* | admin | `company_vendor` / `company_client` defs |

## Data model

- `companies` — single table with `kind` discriminator. FK
  `owner_id → users`, optional `related_company_id → companies`.
- `activity` — entity_type `'company'`.
- `company_custom_field_values` — JSONB per field UUID. Field defs are
  separate per `kind` so vendor fields don't pollute client forms.

## APIs

- `GET /api/companies?kind=vendor&q=…&owner_id=…`
- `POST /api/companies` (kind required)
- `PATCH /api/companies/{id}`
- `DELETE /api/companies/{id}` (admin)
- `POST /api/companies/{id}/merge` (admin)
- `GET /api/companies/{id}/candidates` — vendor only
- `GET /api/companies/{id}/engagements` — client only

## Validations & edge cases

- `name` required, soft-unique within `kind` (warning, not block).
- `kind` switch invalidates kind-specific custom fields — admin sees a
  confirmation modal listing fields that will be detached.
- A vendor with active candidates cannot be hard-deleted; only archived.

## Notifications & emails fired

- Owner assigned → in-app to new owner
- Status `churned` or `blacklisted` → in-app to owner's manager

No SES email fired by company actions.

## Audit trail

`activity` rows for create / update / delete / merge / kind-switch /
candidate-linked / engagement-created. Diffs in JSONB.

## Reports

- Pipeline by status × kind
- Vendor performance — submissions, hires, time-to-hire (via candidates)
- Client revenue / engagement volume (via engagements)
- Owner workload

## Configuration

- Statuses, industries, sizes at `/admin/settings/companies` (admin)
- Custom fields per kind at `/admin/settings/custom-fields`
