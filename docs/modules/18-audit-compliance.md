# 18 — Audit & Compliance

## Purpose

Every state-changing action in Acme is recorded in an append-only
audit log. No update or delete endpoints exist on these tables. Used
for compliance reviews, dispute resolution, and trust-building with
customers (especially around HR data).

## Audience & roles

| Role | Visibility |
|---|---|
| **admin** | Read all audit rows |
| **manager** | Read audit rows for their team's records |
| **member** | Read audit rows for their own records |

## Key concepts

- **Append-only** — there is no PATCH / DELETE endpoint on any audit
  table. Mistakes are corrected by issuing **new** entries (e.g. an
  edit-step) rather than rewriting history.
- **Diff** — for state-changing actions, the JSONB `diff` column stores
  before/after for changed fields.
- **Actor** — `actor_id` is the user who performed the action (server-
  derived from JWT, never client-supplied).

## Audit log inventory

| Table | Module | What it captures |
|---|---|---|
| `activity` | CRM (leads, companies, candidates, tasks, engagements, interviews, meetings, conversions) | All CRUD + state transitions + email/meeting linkage |
| `leave_request_steps` | Attendance / Leave | created, edited, l1_*, l2_*, withdrawn, cancelled |
| `timesheet_steps` | Timesheets | save (with cell-level diff), submitted, returned, approved, rejected, reopened |
| `onboarding_steps` | Onboarding + Offboarding (shared by `kind`) | created, invited, started, doc_uploaded, doc_approved, doc_rejected, resubmit_requested, docs_submitted, bgv_status_changed, hr_review, completed, rejected, withdrawn, edited, reopened |
| `lms_course_audits` | LMS | course/module/lesson CRUD + reorder + enrollment state changes + cert issued |
| `email_sends` | Notifications/SES | every system email send with subject + recipient + status |

## Workflows

### W1 — Inspect audit on an entity

1. Open the entity drawer (lead, leave request, timesheet, onboarding,
   etc.).
2. **Activity / Audit** tab shows reverse-chronological steps with
   actor, timestamp, kind, and a diff snippet.
3. Expand a row to see full JSON diff.

### W2 — Document versioning (onboarding/offboarding)

1. Re-uploading a document creates a new `onboarding_documents` row
   with `version + 1`.
2. Old row is marked `superseded` rather than overwritten.
3. Full history of every uploaded version is queryable.

### W3 — Compliance export

1. Admin uses the per-table CSV export (or a SQL query against the
   read-replica) to produce a regulator-ready trail.
2. Includes actor, timestamp, kind, diff, related entity ids.

### W4 — Dispute resolution

1. User contests a decision (e.g. "I never approved this leave").
2. Admin opens the leave request audit; identifies actor + timestamp +
   IP (where logged).
3. Decision can be `reopened` (admin override) but the prior audit is
   preserved.

## Screens

| URL | Audience | Purpose |
|---|---|---|
| Drawer → Activity / Audit tab | scoped | Inline view per entity |
| `/admin/audit?table=…&entity_id=…` | admin | Cross-entity raw view |

## Data model

Each audit table follows the shape:

```
id          uuid PK
actor_id    fk users
created_at  timestamptz
kind        enum / string
entity_id   fk to parent
diff        jsonb (when applicable)
note        text (free-text notes from the actor)
```

`activity` is polymorphic via `entity_type + entity_id`.

### Diff shape (timesheet example)

```json
{
  "<entry_id>": {
    "hours": {"before": 0, "after": 5},
    "note":  {"before": null, "after": "Sprint planning"}
  },
  "added": [...],
  "removed": [...]
}
```

## APIs

- `GET /api/activity?entity_type=…&entity_id=…&limit=…`
- `GET /api/leave-requests/{id}/audit`
- `GET /api/timesheets/{id}/audit`
- `GET /api/onboardings/{id}/audit`
- `GET /api/lms/courses/{id}/audit`
- `GET /api/admin/audit/export` (admin) — CSV stream

## Validations & edge cases

- Audit rows are written in the **same DB transaction** as the
  action they record — partial failures are impossible by design.
- Server timestamps are authoritative; client-supplied times are
  ignored.
- Bulk-decide endpoints write one audit row per affected entity.

## Notifications & emails fired

None directly; notifications are fired by the originating action, not
the audit insert.

## Reports

- **Compliance overview** (admin) — counts per table per day, useful
  for spotting unusual spikes.
- Per-actor activity heatmap.

## Configuration

No user-tunable config. Audit emission is hard-wired into every
state-changing endpoint.

## Open questions / roadmap

- IP / user-agent capture on every audit row (currently partial).
- Tamper-evident hashing (chain-of-hashes) for high-compliance
  customers.
- Built-in retention / archival policy controls.
