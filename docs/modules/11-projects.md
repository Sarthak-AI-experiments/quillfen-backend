# 11 — Projects

## Purpose

Lightweight project records that exist primarily to be billed against in
**timesheets** and rolled up in reports. **Not** a project-management
tool — no Gantt, no kanban, no task hierarchy. Focus is "where did the
hours go."

## Audience & roles

| Role | Capability |
|---|---|
| **admin** | Full CRUD; manage members on any project |
| **manager** | CRUD on projects they own / are lead on |
| **member** | Read projects they're members of |

## Key concepts

- **Project** — code (unique), name, description, optional client linkage,
  status (`active|on_hold|completed|archived`), dates, billable flag,
  default_hourly_rate, color, custom fields.
- **Member** — `project_members` row with role (`member|lead`) and optional
  `allocation_pct`.
- Membership gates timesheet entries — non-members can't log time.

## Workflows

### W1 — Create a project

1. `/admin/projects` → **+ New Project**.
2. Modal: code, name, description, client (autocomplete from
   companies-kind-client), status, start/end, billable toggle, default
   rate, color, custom fields.
3. Save. Activity row.

### W2 — Add members

1. Open project drawer → **Members** tab → **+ Add**.
2. Search picker → select users + role + allocation %.
3. Save. Each new member is notified in-app.
4. Members can now log time against this project.

### W3 — Change membership / lead

1. Edit a row inline, change role / allocation, or remove.
2. Removing a member who has historical timesheet entries does **not**
   delete the entries — just removes future logging access.
3. Promoting to `lead` grants edit rights to project metadata.

### W4 — Project lifecycle

| Transition | Effect |
|---|---|
| `active → on_hold` | Members can still view but cannot log new hours |
| `active → completed` | Same as on_hold + grays out in timesheet picker |
| `* → archived` | Hidden from default lists; existing data preserved |

### W5 — Bind to CRM Client

1. In the **Client** field of the project, pick a Company `kind=client`.
2. Reports can group hours by client.
3. Optional — projects without client linkage are valid (internal
   projects).

## Screens

| URL | Audience | Purpose |
|---|---|---|
| `/admin/projects` | admin/manager | List + drawer with members tab |

## Data model

- `projects` — main row.
- `project_members` — `(project_id, user_id, role, allocation_pct)`.
- `project_custom_field_values` — JSONB.
- `activity` — entity_type `'project'`.

## APIs

- `GET/POST /api/projects`, `PATCH /api/projects/{id}`,
  `DELETE /api/projects/{id}` (admin, soft)
- `GET /api/projects/{id}/members`
- `POST /api/projects/{id}/members` (bulk add)
- `DELETE /api/projects/{id}/members/{user_id}`

## Validations & edge cases

- `code` unique across all projects (case-insensitive).
- A user can be a member of unlimited projects.
- `allocation_pct` is informational — no global cap enforced.
- Archiving a project does not cancel pending timesheet weeks that
  already include entries against it.

## Notifications & emails fired

- Added as member → in-app to user
- Project status change → in-app to all members

## Audit trail

`activity` rows for create / update / member add/remove / status change.

## Reports

- Member roster per project
- Hours per project (via [12 — Timesheets](12-timesheets.md))
- Billable vs non-billable hours

## Configuration

- Custom field set: `project`
- Default colors at `/admin/settings/projects`
