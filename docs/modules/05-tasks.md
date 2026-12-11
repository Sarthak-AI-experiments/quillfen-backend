# 05 — Tasks

## Purpose

Lightweight to-do system attached to any CRM entity (lead, candidate,
company, engagement, interview, onboarding, …). Drives the daily
**My Tasks** dashboard — what each user should do today, this week, and
what's overdue.

## Audience & roles

| Role | Capability |
|---|---|
| **admin** | CRUD on every task |
| **manager** | CRUD on team's tasks |
| **member** | CRUD on own; read on team |

## Key concepts

- **Task** — assignee, due date, priority, status, optional entity link.
- **Status** — `open → in_progress → done / cancelled`.
- **Priority** — `low / normal / high / urgent`.
- **Entity link** — polymorphic (`entity_type` + `entity_id`); a task
  attached to a lead shows up in the lead drawer's Tasks tab.

## Workflows

### W1 — Create a task

1. From any drawer's **Tasks** tab → **+ New Task**, or from the global
   "+ New Task" button.
2. Fields: title, description, assignee (default = me), due date, time,
   priority, entity link (auto-set if created from a drawer), reminder,
   custom fields.
3. Save. Assignee notified (suppressed if self-assign).

### W2 — Work the My Tasks dashboard

1. `/admin` (default landing) shows three buckets:
   - **Today** — due today
   - **This week** — due this week
   - **Overdue** — past due, not done
2. Click a row to open it in a drawer; mark status, edit, or open the
   linked entity.
3. **Quick complete** — checkbox to mark done without opening.

### W3 — Reminders

1. Task may have a reminder offset (15 min / 1h / 1d / 1w before due).
2. Server fires an in-app notification at `due_at - offset`.
3. Reminder is best-effort — a missed reminder doesn't refire.

### W4 — Recurring tasks

1. On create, toggle **Repeats**.
2. Pick frequency: daily, weekly (with weekday picker), monthly (date),
   custom (cron-ish UI).
3. When marked done, a fresh task is generated with the next due date.

### W5 — Bulk reassign / complete

1. Select rows in `/admin/tasks` grid.
2. Bulk → reassign / mark done / change priority / delete.

### W6 — Manager view

1. `/admin/tasks/team` (admin/manager) shows direct reports' tasks.
2. Filter by user, status, due range. Used for 1:1 prep and load
   monitoring.

## Screens

| URL | Audience | Purpose |
|---|---|---|
| `/admin` (My Tasks) | All | Today / Week / Overdue dashboard |
| `/admin/tasks` | All | Full task grid |
| `/admin/tasks?id=…` | All | Drawer |
| `/admin/tasks/team` | admin/manager | Team task view |

## Data model

- `tasks` — FK `assignee_id`, `created_by`, polymorphic
  (`entity_type`, `entity_id`).
- `task_reminders` — fan-out rows for scheduled in-app notifications.
- `activity` — entity_type `'task'`.

## APIs

- `GET/POST /api/tasks`, `PATCH /api/tasks/{id}`, `DELETE …`
- `POST /api/tasks/bulk` — bulk update
- `GET /api/tasks/me?bucket=today|week|overdue`

## Validations & edge cases

- Cannot mark a task `done` twice (idempotent).
- Reassigning a recurring task transfers future generations too.
- Tasks linked to soft-deleted entities still exist and surface in My
  Tasks with a "Linked entity unavailable" badge.

## Notifications & emails fired

- Assigned (not self) → in-app to assignee
- Due reminder → in-app at offset before due
- Overdue (>1 day) → in-app to assignee + manager (daily roll-up)

No SES email by default (configurable per user in future).

## Audit trail

`activity` rows for create, update, status change, reassign, delete.

## Reports

- Open / overdue counts per user
- Completion velocity
- Tasks by linked entity type

## Configuration

- Priorities + colors at `/admin/settings/tasks` (admin)
- Custom fields: set `task`
