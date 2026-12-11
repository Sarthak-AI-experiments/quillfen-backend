# 19 — Custom Fields Framework

## Purpose

A single, JSONB-backed factory powers customer-defined fields across
**every** module — leads, companies, candidates, engagements,
interviews, tasks, leave, projects, timesheets, onboarding, LMS,
conversions. Add or remove fields at any time without migrations,
without breaking historical rows.

## Audience & roles

| Role | Capability |
|---|---|
| **admin** | Full CRUD on field definitions per definition set |
| **manager** | Read-only on definitions; fills values in workflows |
| **member** | Read-only on definitions; fills values |

## Key concepts

- **Definition set** — a named scope (e.g. `lead`, `candidate`,
  `leave_request_apply`). Each module owns one or more sets.
- **Field definition** — a row describing one field: name, label, type,
  options, required, display order, scope.
- **Field value** — JSONB stored on the entity row, **keyed by the
  definition's UUID**, not by name. Renaming a field doesn't break old
  rows.
- **Type catalogue** — `text | textarea | number | currency | date |
  datetime | boolean | dropdown | multiselect | user_picker |
  entity_picker | file`.

## Definition-set catalogue

| Set | Surface |
|---|---|
| `lead` | Lead form + drawer |
| `candidate` | Candidate form + drawer |
| `company_vendor` | Vendor company drawer |
| `company_client` | Client company drawer |
| `engagement` | Engagement drawer |
| `interview` | Interview drawer |
| `task` | Task drawer |
| `conversion` | Conversion drawer |
| `leave_request_apply` | Leave apply form |
| `leave_request_l1` | L1 approver form |
| `leave_request_l2` | L2 approver form |
| `project` | Project drawer |
| `timesheet` | Whole-week timesheet |
| `timesheet_entry` | Per-cell |
| `onboarding` | Onboarding drawer (kind discriminated) |
| `onboarding_document` | Per-document on the checklist |
| `onboarding_doc_template` | Template-level |
| `lms_course` | Course settings tab |
| `lms_lesson` | Lesson editor |
| `lms_enrollment` | Per-enrollment |

## Workflows

### W1 — Admin: define a field

1. `/admin/settings/custom-fields` → pick definition set in the
   left rail.
2. **+ New Field** → name (machine-safe), label (display), type, options
   (for dropdown / multiselect), required, default, display order,
   help text.
3. Save. Definition row created with a UUID. The field appears
   immediately on every form / drawer scoped to that set.

### W2 — User: fill the value

1. Forms render the field per its type.
2. On save, server stores `{ "<definition_uuid>": <value> }` in the
   entity's JSONB column.
3. Validation: required check, type coercion, dropdown-option match.

### W3 — Admin: rename / remove a field

1. **Rename** label → safe; values stored by UUID, not label.
2. **Rename** machine-name → safe; UUID unchanged.
3. **Remove** field → admin sees a confirmation listing affected entity
   counts. The definition is soft-archived; existing values remain in
   JSONB but stop rendering.
4. **Re-add** with a new UUID — historical data not auto-rebound.

### W4 — Reorder

1. Drag-and-drop the definition list at
   `/admin/settings/custom-fields`.
2. `display_order` rewritten server-side.

### W5 — Render in reports / search

1. Custom fields are **opt-in** to grids — admin toggles per-set columns.
2. Selected fields become filterable + sortable + searchable in the
   global ⌘K search.
3. CSV exports include all currently rendered custom-field columns.

## Screens

| URL | Audience | Purpose |
|---|---|---|
| `/admin/settings/custom-fields` | admin | Definition CRUD across all sets |
| Module-specific settings (e.g. `/admin/settings/attendance`) | admin | Set-scoped CRUD for ergonomics |
| Any entity drawer | scoped | Render values |

## Data model

- `custom_field_definitions` — `id, set, name, label, type, options
  (jsonb), required, default, display_order, archived_at`.
- Per-entity JSONB columns named `*_custom_fields` — keyed by definition
  UUID.

## APIs

- `GET /api/custom-fields?set=lead`
- `POST /api/custom-fields`
- `PATCH /api/custom-fields/{id}`
- `POST /api/custom-fields/{id}/archive`
- `POST /api/custom-fields/reorder`

## Validations & edge cases

- Machine-name unique within a set (case-insensitive).
- Type changes after creation are blocked (forces archive + recreate)
  to avoid silent coercion bugs.
- Required fields apply only to **new** writes; historical rows missing
  the value continue to load.
- Dropdown option deletion: existing rows holding the deleted option
  render the raw stored value with a warning badge.
- File-type fields use the same S3 presigned-upload pattern as other
  attachments.

## Notifications & emails fired

None.

## Audit trail

Definition changes are logged in `activity` with entity_type
`custom_field_definition`. Value changes are part of the parent
entity's diff in its module's audit log.

## Reports

- Definition usage (how many entities have a non-null value per field)
- Orphaned values (values whose definitions are archived)

## Configuration

Per definition set, surface scoping is hard-coded (each set is wired
into its specific forms). New sets require a code change.
