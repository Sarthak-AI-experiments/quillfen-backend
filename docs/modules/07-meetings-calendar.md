# 07 — Meetings & Calendar

## Purpose

Schedule meetings (interviews, demos, intros) directly from CRM entities,
sync to the user's Google Calendar, and surface upcoming events in-app.

## Audience & roles

| Role | Capability |
|---|---|
| **admin** | Full visibility |
| **manager** | Schedule on team's records |
| **member** | Schedule on own records; see own calendar |

## Key concepts

- **Calendar connection** — per-user Google Calendar OAuth grant.
- **Meeting** — DB row with title, time range, location/link, attendees,
  optional entity link.
- **Sync** — bidirectional: in-app create pushes to Google; Google
  changes pull back via webhook + periodic poll.

## Workflows

### W1 — Connect Google Calendar

1. `/admin/settings/integrations` → **Connect Google Calendar**.
2. OAuth grant. Tokens encrypted.
3. Backfill last 30 days + next 90 days of events into `meetings`.

### W2 — Schedule from a drawer

1. Open Lead/Candidate/Engagement drawer → **Meetings** tab → **+ Schedule**.
2. Form: title, attendees (entity contact prefilled), date/time, duration,
   location or video link, description, custom fields.
3. Save → Google Calendar event created → Calendar invite emailed to
   attendees by Google → meeting row linked to entity.

### W3 — Schedule an interview (specialized)

See [04, W3](04-engagements-interviews.md#w3). Same plumbing as a regular
meeting but creates a parent `interviews` row with panel + outcome
fields.

### W4 — Reschedule / cancel

1. Edit the meeting in the drawer.
2. Updates pushed to Google; attendees re-notified by Google.
3. Cancel → Google event deleted; meeting row marked `cancelled`.

### W5 — Today / week view

1. `/admin/meetings` shows a calendar-style view (day / week / month).
2. Filter by entity type, status, attendee.
3. Click an event → drawer → linked entity navigation.

### W6 — Inbound external meeting linkage

1. Sync pulls events created in Google directly.
2. Auto-link rules match attendee emails to known entity contacts.
3. Unmatched events stay in `/admin/meetings` with no entity link;
   user can manually link.

## Screens

| URL | Audience | Purpose |
|---|---|---|
| `/admin/meetings` | All | Calendar view |
| `/admin/meetings?id=…` | All | Drawer |
| Drawer → Meetings tab | All | In-context list |

## Data model

- `calendar_connections` — Google OAuth tokens.
- `meetings` — title, time, attendees JSONB, polymorphic entity link,
  Google event id.
- `interviews` — extends meetings concept for hire flow.

## APIs

- `POST /api/integrations/google/connect`
- `GET/POST /api/meetings`, `PATCH /api/meetings/{id}`, `DELETE …`
- `POST /api/integrations/google/webhook` (push notifications)

## Validations & edge cases

- Token revoked → user sees a banner; in-app create disabled until
  reconnect.
- Conflicting times allowed (no hard collision check) — UI shows a
  warning if user already has overlapping events.
- `end > start` enforced.
- Attendee email validation (RFC).

## Notifications & emails fired

- Meeting scheduled / rescheduled / cancelled → Google sends the actual
  invite email (not SES).
- In-app notification to all internal attendees.

## Audit trail

`activity` rows for create / update / cancel.

## Reports

- Meeting volume per user
- Meetings by entity type (sales calls vs interviews vs intros)
- No-show rate (when outcome captured on interviews)

## Configuration

- Default meeting duration at `/admin/settings/integrations`
- Auto-link rules
