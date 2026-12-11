# 12 — Timesheets

## Purpose

Excel-style weekly time logging — rows = projects, columns = Mon-Sun,
cells = decimal hours, with per-cell notes and a full audit trail. Wires
into a manager approval flow and rolls up into project / billable
reports.

## Audience & roles

| Role | Capability |
|---|---|
| **admin** | Full visibility; reopen approved/rejected weeks |
| **manager** | Approve/return/reject direct reports' weeks |
| **member** | Fill, save, submit, view own |

## Key concepts

- **Period** — a week starting Monday. `period_start` is always a Monday.
- **Lifecycle** —
  ```
  draft → submitted → approved (locked, admin can reopen)
                   → returned (editable; user can resubmit)
                   → rejected (terminal — admin reopen to edit)
  ```
- **Entry** — `(timesheet_id, project_id, date, hours, note)`.
- **Audit log** — every save, transition, and reopen recorded with diff.

## Workflows

### W1 — Fill the weekly grid

1. `/admin/timesheets` opens the current week.
2. Date picker to navigate weeks (jumps to Monday).
3. Add a project row (autocomplete; only projects user is a member of).
4. Type hours per cell; leave a note via the cell-popover.
5. **Save** triggers `POST /api/timesheets/save` (bulk upsert):
   - period_start must be Monday
   - all entry dates within that week
   - dedupes server-side `(project, date)` duplicates
   - hours per cell ∈ [0, 24]
   - sum per day ≤ 24
   - cells with 0 hours are deleted
   - membership + project-active checks
   - cannot save in `submitted | approved | rejected` states (only
     `draft` / `returned`)
6. Returns updated timesheet + diff applied to audit.

### W2 — Leave-overlap warning

1. UI calls `GET /api/timesheets/leave-overlap/check?period_start=…`.
2. Returns dates with approved leave for the user.
3. Cells render an **on leave** badge — soft warning, not a block.

### W3 — Submit

1. **Submit week** button at top.
2. Validations: must have at least one entry with hours > 0 (empty
   weeks blocked).
3. State → `submitted`, routed to user's manager.
4. Manager notified (in-app + SES).

### W4 — Manager: bulk decide

1. `/admin/timesheets/team` shows pending queue with employee, week,
   total hours, billable hours.
2. Drawer per timesheet shows full grid + diffs from previous version
   + audit timeline.
3. Bulk-select → **Approve** / **Return** (sends back as draft) /
   **Reject** (terminal).
4. Self-approval blocked even for admins.
5. Approved week is locked — only admin reopen unlocks.

### W5 — Returned → user fixes → resubmit

1. Returned week appears as `draft` to the user.
2. User edits, saves, **Submit** again — same flow as W3.
3. Audit chain captures the bounce.

### W6 — Reopen (admin override)

1. `POST /api/timesheets/{id}/reopen` (admin only).
2. Snapshots prior state to audit, reverts to `draft`.
3. Used to correct a previously-approved week.

### W7 — Reports

1. `/admin/timesheets/team` and `/admin/reports` expose
   `GET /api/timesheets/reports/project-totals?period_start=…&period_end=…`.
2. Returns `[{project_id, hours, billable_hours}]`.
3. Members see only their own; managers/admins see everyone in scope.

## Screens

| URL | Audience | Purpose |
|---|---|---|
| `/admin/timesheets` | All | My weekly grid |
| `/admin/timesheets/team` | admin/manager | Team pending queue |

## Data model

- `timesheets` — `(user_id, period_start, status, submitted_at,
  decided_at, decided_by)`.
- `timesheet_entries` — `(timesheet_id, project_id, date, hours, note)`.
- `timesheet_steps` — append-only audit with diff JSON.
- Custom field sets: `timesheet`, `timesheet_entry`.

### Audit diff shape

```json
{
  "<entry_id>": {
    "hours": {"before": 0, "after": 5},
    "note":  {"before": null, "after": "Sprint planning"}
  },
  "added":   [...],
  "removed": [...]
}
```

Workflow transitions also write step rows.

## APIs

- `GET /api/timesheets?user_id=…&period_start=…`
- `POST /api/timesheets/save` (bulk upsert week)
- `POST /api/timesheets/{id}/submit`
- `POST /api/timesheets/decide` (bulk approve/return/reject)
- `POST /api/timesheets/{id}/reopen` (admin)
- `GET /api/timesheets/leave-overlap/check?period_start=…`
- `GET /api/timesheets/reports/project-totals?period_start=…&period_end=…`

## Validations & edge cases

- A locked week (`submitted|approved|rejected`) returns 409 on save.
- Members can save weeks for past months (no past-edit lock unless
  approved).
- Submitting requires at least one non-zero entry.
- Returned weeks count as `draft` for editing rules.

## Notifications & emails fired

- Submitted → SES + in-app to manager
- Approved / returned / rejected → SES + in-app to user
- Reopened → in-app to user

## Audit trail

Append-only `timesheet_steps`. No edit/delete endpoints. Used as the
source of truth for what changed and when.

## Reports

- Project totals (hours / billable hours, date range)
- Per-user weekly totals
- Pending approvals aging
- Submission-rate per team

## Configuration

- Default work hours (used for "expected hours" warning) at
  `/admin/settings/timesheets`
- Custom field sets: `timesheet`, `timesheet_entry`
