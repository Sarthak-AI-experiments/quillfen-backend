# 06 — Email & Cadences

## Purpose

Two-pillar communication layer:

1. **Email** — connect a user's Gmail via OAuth, send/receive in-app,
   thread it under any CRM entity.
2. **Cadences** — multi-step automated outreach sequences (touch 1 = email
   day 0, touch 2 = email day 3, touch 3 = call task day 5, …).

User-composed and cadence email both go through Gmail OAuth (not SES) so
the sender identity is the user's real address. SES is reserved for
system mail (see [16](16-notifications-email.md)).

## Audience & roles

| Role | Capability |
|---|---|
| **admin** | Manage cadence templates org-wide; see all cadence runs |
| **manager** | Author cadences, run on team's leads/candidates |
| **member** | Own Gmail connection, run cadences on own records |

## Key concepts

### Email
- **Mailbox connection** — per-user OAuth grant against Gmail.
- **Thread** — a Gmail thread mirrored to our DB and linked to an entity.
- **Send** — composing in-app routes via Gmail API → user's Sent folder.

### Cadences
- **Cadence** — a named sequence of **steps**.
- **Step** — `{ type: email|call_task|linkedin_task, day_offset, template,
  conditions }`.
- **Run** — a single (cadence × target) execution. Has status
  `active | paused | completed | stopped`.
- **Sender** — the user the run executes as (their Gmail token used).

## Workflows

### W1 — Connect Gmail

1. `/admin/settings/integrations` → **Connect Gmail**.
2. OAuth handshake. Tokens encrypted at rest.
3. Initial sync pulls last 30 days of mail; ongoing sync via push +
   periodic poll.

### W2 — Send an email from a drawer

1. Open Lead/Candidate/Company drawer → **Email** tab → **Compose**.
2. To/CC/BCC pre-filled from entity. Body editor with templates +
   merge-tags (e.g. `{{first_name}}`).
3. Send → Gmail API → message appears in user's Sent folder.
4. The thread is linked to the entity automatically (X-headers + DB row).

### W3 — Receive and link inbound email

1. Sync ingests inbound mail.
2. Auto-link rules try to match the From/To addresses to existing entity
   contacts; ambiguous matches go to an **Unmatched** queue.
3. Linked threads appear in the entity drawer + global Inbox.

### W4 — Author a cadence

1. `/admin/cadences` → **+ New Cadence**.
2. Name, description, target type (`lead | candidate | company`).
3. Add steps: pick type (email / call task / linkedin task), day offset,
   for email pick template + subject + body.
4. Save & **Publish** (draft cadences cannot be enrolled).

### W5 — Enroll targets

1. From a Lead/Candidate grid select rows → **Enroll in cadence** →
   pick cadence + sender (default = self).
2. Or open a single record → drawer → **Cadences** tab → enroll.
3. Each enrollment creates a Run with `started_at = today` and queues
   step 1 to fire at `started_at + day_offset`.

### W6 — Cadence engine fires

1. Celery beat task scans due steps every N minutes.
2. For email steps: render template, send via the run's sender's Gmail,
   mark step executed, write activity.
3. For task steps: create a Task assigned to the sender.
4. Stops on configured end conditions: replied, meeting booked,
   manually stopped, sequence finished.

### W7 — Auto-pause on reply

1. Inbound mail sync detects a reply on the cadence thread.
2. Run state moves to `replied → paused`.
3. Owner notified to take over manually.

### W8 — Pause / stop / restart

1. From `/admin/cadences/runs?id=…` drawer.
2. Pause = freezes future steps (resumable).
3. Stop = terminal.
4. Restart from a specific step is admin-only.

## Screens

| URL | Audience | Purpose |
|---|---|---|
| `/admin/inbox` | All | Linked email feed |
| Drawer → Email tab | All | Per-entity threads |
| `/admin/cadences` | manager+ | Cadence list + author |
| `/admin/cadences?id=…` | manager+ | Builder |
| `/admin/cadences/runs` | All | Run dashboard (mine + team) |

## Data model

- `mailbox_connections` — Gmail OAuth tokens (encrypted).
- `email_threads` / `email_messages` — synced + sent.
- `cadences` / `cadence_steps` — definitions.
- `cadence_runs` / `cadence_step_executions` — runtime state.

## APIs

- `POST /api/integrations/gmail/connect` (OAuth callback)
- `POST /api/email/send` (multipart for attachments)
- `GET /api/email/threads?entity_type=…&entity_id=…`
- `GET/POST /api/cadences`, `PATCH /api/cadences/{id}`
- `POST /api/cadences/{id}/enroll` (bulk)
- `POST /api/cadence-runs/{id}/pause|stop|resume`

## Validations & edge cases

- Cannot send email if the sender's Gmail token is expired/revoked —
  fails fast with a UI banner asking the user to reconnect.
- Merge-tag missing values: render as empty string with a soft warning
  in the preview.
- Email rate-limit: capped at 200 sends/user/hour to stay on Gmail's
  good side.
- Cadence enrollment is idempotent — re-enrolling a target with the
  same sender on the same active cadence is a no-op.

## Notifications & emails fired

- Cadence reply detected → in-app to sender
- Step failed (Gmail error) → in-app to sender
- Outbound user mail → through user's Gmail (not SES)

## Audit trail

`activity` rows for: thread linked, email sent, cadence enrolled, step
executed, run paused/stopped/replied.

## Reports

- Cadence performance — open rate, reply rate, meeting-book rate
- Step-level conversion
- Sender productivity (sends per day per user)

## Configuration

- Email templates at `/admin/settings/email-templates`
- Cadence org-defaults (working hours, send window, max sends/day) at
  `/admin/settings/cadences`
- Auto-link rules at `/admin/settings/email`
