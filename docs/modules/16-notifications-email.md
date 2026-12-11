# 16 — Notifications & Email

## Purpose

Two complementary delivery channels for system messaging:

1. **In-app notifications** — fast, free, always-on; the bell badge.
2. **Transactional email via Amazon SES** — for actionable system mail
   (invites, decisions, assignments) that needs to land in inbox.

A separate **Gmail OAuth** path (covered in [06](06-email-cadences.md))
handles user-composed mail to leads/candidates and cadence sequences,
where the sender's identity must appear in the From line.

## Audience & roles

| Role | Capability |
|---|---|
| **admin** | Configure SES, dry-run, sender address, per-event toggles |
| **manager** | Receive role-relevant mail (approval queues etc.) |
| **member** | Receive own mail; mark notifications read |

## Key concepts

- `notify(db, user_ids=…, kind=…, title=…, body=…, also_email=False, …)`
  — single helper to fire a notification (and optionally an SES email)
  for one or many recipients.
- **Self-notification suppression** — actor never gets pinged about
  their own action.
- **Dry-run** — `EMAIL_DRY_RUN=true` (or `SES_FROM_EMAIL` unset) logs
  the send without delivering. Default for local dev.

## Workflows

### W1 — In-app notification creation

Code path:
```
notify(db, user_ids=[u1, u2], kind="leave_approved",
       title="Your leave was approved",
       body="Apr 12–15 approved by Jane.",
       entity_type="leave_request", entity_id=req.id)
```

1. One row per recipient inserted into `notifications`.
2. Bell badge count increments next poll (frontend polls every 30s).
3. Click navigates to `entity_type/entity_id` route.

### W2 — Mark read

1. `POST /api/notifications/mark-read` (single or bulk).
2. `read_at` stamped; bell badge recomputed on next poll.

### W3 — SES email send (system mail)

Trigger: `notify(..., also_email=True)`.

1. Email service (`app/services/email.py`) builds HTML + plaintext.
2. `boto3 sesv2 send_email` invoked with config:
   - `SES_FROM_EMAIL` — verified sender
     (`contact@example.com`)
   - `SES_REGION` — `us-west-2`
3. If `EMAIL_DRY_RUN=true` or `SES_FROM_EMAIL` unset, the send is
   **logged only** (no delivery). Local dev default.
4. Deep-link to the relevant page included in body.

### W4 — Recipient list resolution

Per event, the notify call passes `user_ids` resolved by the calling
module:

| Event | Recipients |
|---|---|
| Leave applied | L1 approver |
| Leave L1 approved (with L2) | L2 approver |
| Leave finalized | applicant |
| Timesheet submitted | applicant's manager |
| Timesheet decided | applicant |
| Onboarding invite | candidate (SES only — they have no in-app yet) |
| Doc decision | candidate |
| LMS assigned | learner |
| Cert issued | learner |
| Task assigned | assignee (skipped if self) |

### W5 — Admin: configure SES

1. AWS-side: domain DKIM verified, prod-access granted (50k/day @ 14/sec).
2. App-side env vars (`/admin/settings/integrations` displays current
   state read-only):
   - `SES_FROM_EMAIL=contact@example.com`
   - `SES_REGION=us-west-2`
   - `EMAIL_DRY_RUN=false` (prod)

### W6 — Admin: per-event mute

1. `/admin/settings/notifications` lists every event kind.
2. Toggle "in-app", "SES email", or both per event globally.
3. Per-user opt-out is a roadmap item.

## Screens

| URL | Audience | Purpose |
|---|---|---|
| Bell (header) | All | Unread feed |
| `/admin/notifications` | All | Full history |
| `/admin/settings/integrations` | admin | SES config snapshot |
| `/admin/settings/notifications` | admin | Per-event toggles |

## Data model

- `notifications` — `(user_id, kind, title, body, entity_type,
  entity_id, read_at, created_at)`.
- `notification_events` — admin-config of per-event toggles.

## APIs

- `GET /api/notifications?unread=true&limit=…`
- `POST /api/notifications/mark-read`
- `GET /api/notifications/unread-count`
- `POST /api/admin/notifications/test-send` (admin) — fires a sample
  to validate SES wiring

## Validations & edge cases

- Self-notification: server skips inserting a row when actor == recipient.
- Duplicate-burst protection: same `(user, kind, entity)` within 30s is
  collapsed to one row.
- SES failures (rate-limit, bounced address) are logged but never
  block the originating workflow — in-app notification still fires.
- Dry-run logs include the would-be subject + recipient + payload size.

## Notifications & emails fired

This module **is** the firing mechanism. See per-module docs for which
events fire what.

## Audit trail

`notifications` rows are themselves the audit. SES sends are logged via
CloudWatch + a per-send DB log row (`email_sends`).

## Reports

- Send volume per kind / day
- Bounce / complaint rate (from SES feedback loop)
- Unread-rate per user (engagement signal)

## Configuration

Env vars: `SES_FROM_EMAIL`, `SES_REGION`, `EMAIL_DRY_RUN`. Per-event
toggles at `/admin/settings/notifications`.

## Open questions / roadmap

- Per-user notification preferences (opt-out per kind)
- Digest mode (daily roll-up instead of per-event)
- Push notifications (mobile)
