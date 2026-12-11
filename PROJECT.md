# crm-api — Backend Project Guide

FastAPI + SQLAlchemy + Alembic + Celery backend for the internal CRM.
Pairs with `crm-web` (Next.js frontend, separate repo).

---

## 1. What it does

A multi-entity CRM serving leads, vendor/client companies, candidates, tasks,
meetings, cadences, and conversions. Every primary entity supports custom
fields (per-entity-type schema) and is wired into a polymorphic activity log
and a per-user notification feed. Google OAuth integrates Gmail (send + sync)
and Calendar (two-way sync).

**Scale target:** 10 active users, ~100k leads, ~thousands of companies and
candidates. Designed for a single org / single tenant.

---

## 2. Stack

| Layer | Choice |
|---|---|
| Web framework | FastAPI 0.115 |
| ORM | SQLAlchemy 2.0 (sync session — `db.query()` style) |
| Validation | Pydantic 2 |
| Migrations | Alembic |
| Database | Postgres 16 |
| Object storage | S3-compatible (MinIO in dev, S3 in prod) via boto3 |
| Background jobs | Celery 5 + Redis broker/backend |
| Auth | JWT (HS256) — access + refresh, refresh rotation, encrypted refresh tokens for Google OAuth |
| Google APIs | google-auth, google-api-python-client |

---

## 3. Repository layout

```
crm-api/
├── app/
│   ├── main.py                   # FastAPI app + router mounting + CORS
│   ├── config.py                 # Pydantic Settings, env loader
│   ├── database.py               # engine, SessionLocal, Base, get_db
│   ├── celery_app.py             # Celery app + beat schedule
│   │
│   ├── auth/
│   │   ├── jwt.py                # token mint/verify, get_current_user, role guards
│   │   └── password.py           # bcrypt helpers
│   │
│   ├── models/                   # SQLAlchemy ORM models
│   │   ├── user.py, refresh_token.py
│   │   ├── entity_settings.py    # per-entity custom-field def storage
│   │   ├── lead.py, company.py, candidate.py (+engagement), interview.py
│   │   ├── task.py, activity.py
│   │   ├── document.py
│   │   ├── google_credentials.py, message.py, message_attachment.py, meeting.py
│   │   ├── cadence.py            # Cadence + Enrollment + StepRun
│   │   ├── conversion.py
│   │   └── notification.py
│   │
│   ├── schemas/                  # Pydantic request/response models
│   │
│   ├── routers/                  # FastAPI route modules
│   │   ├── auth.py, users.py, saved_views.py
│   │   ├── leads.py, companies.py, candidates.py, engagements.py, interviews.py
│   │   ├── tasks.py, activities.py, entity_lookup.py
│   │   ├── documents.py, upload.py
│   │   ├── google_oauth.py, google_webhooks.py, messages.py, meetings.py
│   │   ├── cadences.py, conversions.py, reports.py
│   │   ├── search.py, notifications.py
│   │   ├── custom_fields_factory.py    # factory used by all *_custom_fields routers
│   │   └── lead_custom_fields.py, company_vendor_custom_fields.py, ...
│   │
│   └── services/                 # business logic, no FastAPI imports
│       ├── activity.py, conversions.py, notifications.py
│       ├── entity_settings.py    # custom-field def loader/saver
│       ├── grid_query.py         # AG Grid filter/sort -> SQLAlchemy
│       ├── lead_query.py         # legacy lead-specific (still in use)
│       ├── google.py, gmail.py, calendar.py
│       ├── s3.py, encryption.py, csv_export.py, search.py, reports.py
│       └── cadence.py            # cadence runner + skip-if + throttle
│
├── alembic/                      # migrations 0001 → 0008
├── alembic.ini
├── scripts/                      # seed.py, seed_scale.py
├── requirements.txt
├── docker-compose.yml            # postgres + minio + redis + worker + beat
├── Dockerfile
└── .env.example
```

---

## 4. Conventions

Mirrors the [Jansankhya backend](https://github.com/.../jansankhya.data.backend)
architecture deliberately:

- **Sync SQLAlchemy.** Every router takes `db: Session = Depends(get_db)` and
  uses `db.query(Model)` style. Async ORM was rejected to keep parity with the
  reference codebase.
- **`get_current_user` returns a dict**, not an ORM object. Role gates are
  separate dependencies: `require_admin`, `require_admin_or_manager`. Roles:
  `admin | manager | member`.
- **Custom-field engine.** Field definitions are stored as a JSONB array on a
  parent settings row (`entity_settings.custom_field_definitions`). Values
  are stored on entity rows in a `custom_fields` JSONB keyed by definition
  uuid (not by key — so renames don't break data). Key + type are immutable
  after create; archive instead of delete; per-entity active limit.
- **Routers register their own prefix and tag** (`APIRouter(prefix="/leads", tags=["Leads"])`)
  and are mounted in `main.py` under `/api`.
- **Activity log** is polymorphic: `(entity_type, entity_id, action, actor_id,
  payload jsonb, created_at)`. Cross-entity events (e.g. a task created against
  a lead) are mirrored — logged once on the task and once on the lead.

---

## 5. Custom-field engine in detail

Used by every entity that has user-defined columns (lead, company_vendor,
company_client, candidate, interview, task, conversion).

```
entity_settings (entity_type PK, custom_field_definitions jsonb)
    └── one definition: {
          id (uuid),
          key  (immutable, snake_case, unique within entity_type),
          label,
          type  (immutable: text | long_text | number | currency |
                  date | datetime | single_select | multi_select | checkbox |
                  url | email | phone | user_ref),
          options?,        # only for *_select
          config?,
          required, order, archived, created_at
        }

leads.custom_fields  (jsonb, GIN-indexed)
    └── { "<def_uuid>": <value>, ... }
```

Routers per entity are produced by `make_custom_fields_router(entity_type, prefix, tag, max_active)`
in `routers/custom_fields_factory.py`. They expose: `GET ""` (list with
active count + max), `POST ""` (create), `PATCH /{id}` (label / options /
required only), `POST /{id}/archive`, `POST /{id}/unarchive`,
`POST /reorder`, `GET /{id}/option-usage`.

`option-usage` queries the entity's table directly (`tasks.custom_fields ->>
def_id`) so the admin UI can warn before removing options that real rows
hold.

Active limits per type:
- `lead`, `candidate`, `interview`, `task`, `conversion` — 20
- `company_vendor`, `company_client` — 10

---

## 6. Grid queries (AG Grid server-side row model)

The frontend grid sends `{start_row, end_row, sort_model, filter_model,
quick_search}` to a `POST /<entity>/list` endpoint. Translation lives in:

- `services/grid_query.py` — generic filter/sort translator, supports text /
  number / date / set filters across both core columns and JSONB
  custom-field expressions (with numeric casts).
- Each entity's router defines `CORE_COLUMNS = {colId: SQLAlchemy column}`
  and a `search_columns` list.

Bulk operations support two modes:

- **Per-row** — `{items: [{id, patch}, ...]}` for arbitrary edits across rows.
- **Filter-mode** — `{filter_model, quick_search, patch}` (and
  `company_type` for companies) to apply one patch to all matching rows
  (capped at 5000). Powers the frontend "Select all matching" UX.

`POST /<entity>/bulk-delete` accepts the same id-list / filter-mode pair.

---

## 7. Auth model

- `POST /api/auth/login` → `{access_token, refresh_token}` (15-min access,
  7-day refresh, both HS256).
- `POST /api/auth/refresh` rotates the refresh token and revokes the old one.
- `POST /api/auth/logout` revokes the refresh.
- All other routes require `Authorization: Bearer <access>`. Role gates
  return 403 on mismatch.
- Refresh tokens are stored server-side (`refresh_tokens` table) so a single
  user can be force-signed-out by revoking that row.
- Roles enforced: `admin` (full access incl. custom-field admin, user
  management, cadence "process due now"), `manager` (most write paths
  including bulk-update, cadence creation), `member` (read + edit own).

---

## 8. Google integration

Per-user Google OAuth (each user connects their own Google account).

- **Scopes:** `gmail.readonly`, `gmail.send`, `calendar`, `calendar.events`.
- **Refresh tokens** are encrypted at rest with Fernet (`TOKEN_ENCRYPTION_KEY`
  env). See `services/encryption.py`.
- **Gmail send** — RFC822 build, multipart with attachments fetched from
  S3, threading via `In-Reply-To` + `threadId`.
- **Gmail receive** — Pub/Sub watch on INBOX; webhook
  `POST /api/google/webhooks/gmail` validates a verification token and
  dispatches a Celery task to pull history. Manual fallback: `POST /api/messages/sync`.
  Inbound messages are matched against `Lead.primary_email` /
  `Company.primary_email` / `Candidate.primary_email`.
- **Calendar** — two-way. App → Google: each meeting CRUD pushes the
  organizer's Google event with `sendUpdates="all"` (Google sends invites
  natively). Google → app: per-user push channel + sync tokens. External
  events (organizer ≠ this CRM user) are flagged `is_external` and read-only.
- **Watch lifetime** — Gmail watches expire after 7 days. Celery beat
  re-issues them daily.

---

## 9. Cadences (sequenced outreach)

- Tables: `cadences` (steps as JSONB array), `cadence_enrollments` (per
  lead), `cadence_step_runs` (scheduled sends).
- A cadence is a list of steps: `{order, kind:"email", delay_days,
  subject_template, body_template, skip_if?}`. Templates support
  `{{lead.<column>}}` and `{{custom.<key>}}` substitution
  (`services/cadence.render_template`).
- `skip_if` — runtime condition with ops `equals | not_equals | in | not_in
  | blank | not_blank | contains | not_contains` against
  `lead.<column>` or `custom.<key>`. When matched, the run is skipped and
  the next step scheduled.
- `process_due_step_runs` (Celery beat every 5 minutes) picks pending runs
  whose `scheduled_at <= now`, evaluates skip_if, applies the per-owner
  throttle, and sends. Throttle: `cadence_send_per_hour` (default 60) plus
  `cadence_min_seconds_between_sends` (default 30). Throttled runs stay
  pending and pick up next tick.
- `pause_enrollments_on_reply` — called from `gmail.sync_user_history` when
  an inbound message is matched to a lead. Pauses any active enrollments on
  that lead with `paused_reason="reply"`. Frontend's reports use this for
  reply-rate stats.
- Conversion attribution — when a `Conversion` is created, the active or
  most recent enrollment id is stored on the conversion row so the
  cadence-performance report can credit wins back to the cadence.

---

## 10. Conversions and reports

- `conversions` is append-only. Types: `qualified | meeting_booked |
  proposal_sent | won | lost | custom`. Multiple per lead.
- **Auto-conversion**: lead status → `qualified` emits a `qualified`
  conversion (idempotent), → `converted` emits `won`, → `disqualified`
  emits `lost`. Wired into both single PATCH and bulk-update paths in the
  leads router.
- Reports (`services/reports.py`, `routers/reports.py`):
  - `GET /api/reports/funnel` — counts per status + transition rates.
  - `GET /api/reports/conversions` — bucketed (day/week/month) by type and currency.
  - `GET /api/reports/cadence-performance` — enrollments / sent / replies / wins / win value (per currency).
  - `GET /api/reports/owner-leaderboard` — leads / wins / value (per currency).
  - `GET /api/reports/activity` — emails sent/received, meetings, tasks completed.
  - Each has a `.csv` companion endpoint.

---

## 11. Notifications and search

- `notifications` table — per-user feed populated by `services/notifications.notify(...)`.
  Hooked into: task assignment, meeting invitation (internal attendees),
  conversion (lead owner on `won`). Skips notifying the actor about their own action.
- `GET /api/notifications`, `GET /api/notifications/unread-count`,
  `POST /api/notifications/mark-read` (with `?all=true` or `{ids:[...]}`).
- **Global search** — `GET /api/search?q=...&kinds=...` runs ILIKE across
  leads, companies, candidates, tasks, cadences, messages. Returns
  `{kind, id, title, subtitle, extra, entity_type?, entity_id?}`. Trivial
  to swap to Postgres `tsvector` later if perf demands it.

---

## 12. Local development

### Prerequisites
- Python 3.12 or later (3.14 OK; older `psycopg2-binary` and `pydantic`
  versions don't have wheels for it — `requirements.txt` is pinned to
  versions that do).
- Docker Desktop (for postgres / minio / redis).
- A Google Cloud project for the OAuth + Pub/Sub integrations (only needed
  to test those).

### First run
```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Generate a Fernet key:
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# Paste into TOKEN_ENCRYPTION_KEY in .env

docker compose up -d                  # postgres + minio + redis
alembic upgrade head                  # apply migrations 0001 → 0008
python -m scripts.seed                # 3 users + sample fields + sample data
uvicorn app.main:app --reload
```

API at http://localhost:8000. Docs at `/docs`.

### Default seeded credentials
- `admin@local` / `admin1234`
- `manager@local` / `manager1234`
- `member@local` / `member1234`

### Background workers
```bash
docker compose --profile workers up -d        # worker + beat
# OR run on host:
celery -A app.celery_app.celery_app worker -l info
celery -A app.celery_app.celery_app beat -l info
```

### Smoke checks (no DB needed)
```bash
python -c "from app.main import app; print(len(app.routes))"
# Should print 163
alembic heads
# Should print 0008_notifications (head)
```

---

## 13. Environment variables

See `.env.example` for the complete list. Critical ones:

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Postgres DSN |
| `JWT_SECRET_KEY` | HS256 signing key (rotate carefully — invalidates all sessions) |
| `TOKEN_ENCRYPTION_KEY` | Fernet key for Google refresh tokens — losing it requires re-connecting every user |
| `GOOGLE_CLIENT_ID/SECRET` | OAuth client |
| `GOOGLE_REDIRECT_URI` | Must match the OAuth client config |
| `GOOGLE_PUBSUB_TOPIC` | `projects/<proj>/topics/<topic>` |
| `GOOGLE_PUBSUB_VERIFICATION_TOKEN` | Random string Google sends on push; verifies the webhook |
| `S3_*` | Bucket + endpoint (MinIO in dev, S3 in prod) |
| `CELERY_BROKER_URL` / `CELERY_RESULT_BACKEND` | Redis URLs |
| `CADENCE_SEND_PER_HOUR` | Per-owner hourly cap (default 60) |
| `CADENCE_MIN_SECONDS_BETWEEN_SENDS` | Per-owner throttle (default 30) |

---

## 14. Migration notes

Migrations are linear (no branches):

```
0001_initial               users, refresh_tokens, entity_settings, leads, saved_views
0002_phase2                companies, documents, candidates (+engagements), interviews
0003_phase3                tasks, activities
0004_phase4                google_credentials, messages, meetings
0005_phase4_gaps           message_attachments, meeting external-organizer flags
0006_phase5                cadences, cadence_enrollments, cadence_step_runs
0007_phase6                conversions
0008_notifications         notifications
```

`alembic upgrade head` is always safe; downgrades are written but not
exhaustively tested.

---

## 15. Testing the running app

```bash
# Health
curl http://localhost:8000/health

# Login
curl -X POST http://localhost:8000/api/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email":"admin@local","password":"admin1234"}'

# Use the access_token from above:
export TOKEN=...
curl -H "Authorization: Bearer $TOKEN" http://localhost:8000/api/auth/me
```

---

## 16. Operational concerns

### Production checklist
- [ ] Postgres backups (RDS automated snapshots + WAL, or pg_dump cron + WAL archive on EC2)
- [ ] `JWT_SECRET_KEY` and `TOKEN_ENCRYPTION_KEY` from a real secret store (Secrets Manager / SSM Parameter Store)
- [ ] CORS `frontend_url` set to the production origin only
- [ ] HTTPS termination (Caddy/Nginx/ALB) — JWTs over plaintext is a no-go
- [ ] Pub/Sub push endpoint reachable from Google over public HTTPS
- [ ] MinIO replaced with real S3, bucket policy locked down, IAM role on EC2 (no static keys)
- [ ] Celery worker + beat as supervised services (systemd or Docker Compose with restart policy)
- [ ] Sentry / structured logs / a request-id middleware (planned, not yet shipped)

### Known follow-ups
- `httpx` should be added to `requirements-dev.txt` (currently only needed for FastAPI's `TestClient`).
- Per-row activity log volume on bulk operations (5000 rows = 5000 rows). Acceptable today; consider batched logging if it grows.
- Calendar pull creates "standalone" Meeting rows for events the user didn't create in the app. They're flagged `is_external=true` and read-only on our side; we never push edits back.

---

## 17. Pointers for new contributors

- **Adding an entity-type that has custom fields:** create a model with a
  `custom_fields jsonb` column + GIN index, register a custom-fields router
  via `make_custom_fields_router(...)`, and wire `_DATA_TABLE` in
  `routers/custom_fields_factory.py` so option-usage queries work.
- **Adding a field type:** extend `CustomFieldType` literal in
  `schemas/custom_fields.py`, add validation to `validate_custom_field_value`,
  then teach the frontend's `customColumns.ts` and the drawer `FieldFor`.
- **Adding a report:** add a function to `services/reports.py`, expose
  it as a route in `routers/reports.py`, and pair it with a `.csv` route
  using `services/csv_export.to_csv`.
- **Adding a notification trigger:** call `notify(db, user_ids=[...],
  actor_id=current["id"], kind="...", ...)` from the right place. Only call
  after the parent commit has succeeded.
