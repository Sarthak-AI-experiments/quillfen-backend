# 04 — Engagements & Interviews

## Purpose

Track open roles at clients (**Engagements**) and the interview cycles
that fill them (**Interviews**). Provides the funnel from a job order to
a placement.

## Audience & roles

| Role | Capability |
|---|---|
| **admin** | Full CRUD on engagements + interviews |
| **manager** | CRUD on team-owned engagements/interviews |
| **member** | CRUD on own; read on team |

## Key concepts

- **Engagement** — a job order at a Client company. Has role title,
  headcount, skills, rate, status, owner.
- **Submission** — candidate ↔ engagement link (created when a candidate
  is submitted to an engagement; see [03, W3](03-candidates.md#w3)).
- **Interview** — a single round in the cycle for a (candidate,
  engagement) pair. Has round number, mode, scheduled time, panel,
  outcome.
- **Outcome** — `pending → cleared / rejected / no_show / cancelled`.
- **Engagement status** — `open → on_hold → filled / lost / cancelled`.

## Workflows

### W1 — Open a new engagement

1. Open Client drawer → Engagements tab → **+ New Engagement**.
2. Fields: role title, JD (rich text), required skills, headcount, rate,
   location, start date, target close date, owner, custom fields.
3. Save. Notification to owner.

### W2 — Submit candidates

1. From engagement drawer → **Submit Candidate** → search picker.
2. Submission row created; candidate stage moves to `submitted`.
3. Bulk-submit available: pick multiple candidates in one go.

### W3 — Schedule interview

1. From a submission row → **Schedule Interview**.
2. Modal: round, mode (`onsite | phone | video`), scheduled_at, panel
   (multi-pick of users + free-text guests), location/link, custom
   fields.
3. On save:
   - `interviews` row created with outcome `pending`
   - Calendar invite generated via Google Calendar OAuth (if connected;
     see [07](07-meetings-calendar.md))
   - Notifications + SES email to candidate (if email opted in)
   - Notifications to panel members

### W4 — Record interview outcome

1. Panel member or owner opens the interview from the drawer or
   `/admin/interviews?id=…`.
2. Selects outcome + adds feedback (per-panel-member feedback supported).
3. On `cleared`: candidate stage advances; UI prompts to schedule next
   round.
4. On `rejected`: candidate stage moves to `rejected`; reason captured.

### W5 — Reschedule / cancel interview

1. **Reschedule** — picks new time; calendar invite updated; participants
   re-notified.
2. **Cancel** — outcome set to `cancelled`; calendar event deleted.

### W6 — Fill the engagement

1. When a candidate from this engagement is hired, headcount counter
   decrements.
2. When `filled_count >= headcount`, engagement status auto-moves to
   `filled`.
3. Owner can manually mark `lost` or `cancelled`.

### W7 — Engagement reports

`/admin/reports` → "Engagement funnel" tab. See [17](17-reports.md).

## Screens

| URL | Audience | Purpose |
|---|---|---|
| `/admin/engagements` | All | Engagement grid |
| `/admin/engagements?id=…` | All | Drawer |
| `/admin/interviews` | All | Interview list (mine + team) |
| `/admin/interviews?id=…` | All | Drawer |
| Client drawer → Engagements tab | All | In-context list |

## Data model

- `engagements` — FK `client_id → companies`, `owner_id → users`.
- `submissions` — join (candidate ↔ engagement). Status: submitted /
  shortlisted / interviewing / offered / hired / rejected.
- `interviews` — FK to submission; round, mode, scheduled_at, panel
  (M2M), outcome, feedback.
- `interview_feedback` — per-panelist row.
- `activity` — for both entities.

## APIs

- `GET/POST /api/engagements`, `PATCH /api/engagements/{id}`
- `POST /api/engagements/{id}/submit-candidates` (bulk)
- `GET/POST /api/interviews`, `PATCH /api/interviews/{id}`
- `POST /api/interviews/{id}/feedback`
- `POST /api/interviews/{id}/cancel`

## Validations & edge cases

- `scheduled_at` must be in the future at create time (warning at edit).
- Panel cannot be empty.
- Outcome `cleared` cannot bypass round 1 — UI enforces sequential
  rounds, but admin override allowed.
- A candidate can have at most one **active** submission per engagement.

## Notifications & emails fired

- Interview scheduled / rescheduled → SES email to candidate +
  in-app to panel
- Outcome recorded → in-app to engagement owner
- Engagement filled / lost → in-app to admin

## Audit trail

`activity` rows on both engagement and candidate sides for every state
change and interview action.

## Reports

- Engagement funnel (open → filled)
- Time-to-fill
- Submission-to-interview ratio
- Interview pass-rate per panelist
- Lost-reason breakdown

## Configuration

- Engagement status, stages, lost reasons at `/admin/settings/engagements`
- Interview modes at `/admin/settings/engagements`
- Custom field sets: `engagement`, `interview`
