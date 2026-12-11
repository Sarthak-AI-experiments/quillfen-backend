# 08 — Conversions

## Purpose

Capture the **moment** something turned from prospect into outcome:

- **Lead → Company** (Vendor or Client)
- **Candidate → Hire** (with optional auto-onboarding kickoff)

Conversions are the source of truth for revenue / placement attribution
and feed the funnel reports.

## Audience & roles

| Role | Capability |
|---|---|
| **admin** | View all, edit any conversion |
| **manager** | View team's; create on team records |
| **member** | View own; create on own records |

## Key concepts

- **Conversion** — append-only event row: type, source entity, target
  entity, occurred_at, owner, monetary value (optional), notes, custom
  fields.
- **Type** — `lead_to_vendor | lead_to_client | candidate_hire`.
- **Reversal** — admin-only; soft-flags the conversion as `reversed`
  with a reason but never hard-deletes.

## Workflows

### W1 — Lead → Company

Triggered from [01, W4](01-leads.md#w4). Steps:

1. Lead reaches `qualified+`.
2. Owner clicks **Convert**, picks Vendor or Client.
3. System:
   - Creates a Company row.
   - Marks the lead `won`.
   - Inserts a `conversions` row with type `lead_to_vendor` /
     `lead_to_client`, source `lead_id`, target `company_id`.
   - Activity rows on both entities.
4. Owner navigates straight to the new company drawer.

### W2 — Candidate → Hire

Triggered from [03, W5](03-candidates.md#w5):

1. Owner clicks **Mark Hired** on a candidate.
2. Modal collects joining date, salary, role title, billing details,
   "Start onboarding" toggle, custom fields.
3. System:
   - Candidate stage → `hired`.
   - Conversion row inserted (`candidate_hire`, source `candidate_id`,
     target `engagement_id` if applicable).
   - If `start_onboarding=true`: invite a candidate-account onboarding
     (see [13, W1](13-onboarding.md#w1)).
   - Engagement headcount counter decrements; auto-fills if exhausted.

### W3 — Reversal

1. Admin opens the conversion in `/admin/conversions?id=…`.
2. **Reverse** action → reason note required.
3. Conversion flagged `reversed` with `reversed_at` + `reversed_by`.
4. Source entity reverted (lead → previous status, candidate → previous
   stage). Target entity (company / hire) **not** auto-deleted; admin
   handles cleanup manually.

### W4 — Reporting drill-in

1. `/admin/reports` → **Conversions** tab.
2. Filter by type, owner, date range. Click a row to drawer.

## Screens

| URL | Audience | Purpose |
|---|---|---|
| `/admin/conversions` | All (scoped) | List + filters |
| `/admin/conversions?id=…` | All (scoped) | Drawer |
| `/admin/reports` → Conversions tab | All (scoped) | Aggregate report |

## Data model

- `conversions` — `id, type, source_entity_type, source_entity_id,
  target_entity_type, target_entity_id, occurred_at, owner_id, value,
  reversed, reversed_at, reversed_by, notes`.
- `conversion_custom_field_values` — JSONB.
- `activity` — entity_type `'conversion'`.

## APIs

- `GET /api/conversions?type=…&owner_id=…&from=…&to=…`
- `POST /api/conversions` (usually invoked indirectly via lead/candidate
  endpoints)
- `POST /api/conversions/{id}/reverse` (admin)

## Validations & edge cases

- A lead can have multiple conversions only if its prior conversions are
  reversed; otherwise the **Convert** button is disabled.
- A candidate can be hired multiple times (rehires) — each is a new
  conversion row.
- Monetary `value` optional; reports treat null as 0.

## Notifications & emails fired

- Conversion created → in-app to admin + owner's manager.
- Reversal → in-app to original creator + admin.

## Audit trail

Conversion rows are themselves an audit. `activity` adds richer diff
data on the source/target entities.

## Reports

- Funnel per type (count + value)
- Per-owner attribution
- Time-to-convert (from entity creation)
- Reversal rate

## Configuration

- Custom fields: set `conversion`
- Reasons for reversal at `/admin/settings/conversions` (admin)
