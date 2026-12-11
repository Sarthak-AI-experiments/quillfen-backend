# crm-api

FastAPI backend for the internal CRM.

## Local setup

```bash
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env

# Postgres + MinIO + Redis
docker compose up -d

# Celery worker + beat (Phase 4 — Gmail/Calendar sync, watch renewals)
docker compose --profile workers up -d

# Migrations
alembic upgrade head

# Seed
python -m scripts.seed
# Optional: 100k leads for perf testing
python -m scripts.seed_scale 100000

# Run
uvicorn app.main:app --reload
```

API docs at http://localhost:8000/docs

## Default credentials (after seed)

- `admin@local` / `admin1234`
- `manager@local` / `manager1234`
- `member@local` / `member1234`

## Phase 4 — Google integration setup

The Google integration needs (1) an OAuth client, (2) a Pub/Sub topic for Gmail
push, and (3) a public URL the API can be reached on for Calendar push.

### Google Cloud project

1. Enable APIs: **Gmail API**, **Google Calendar API**, **Cloud Pub/Sub API**.
2. **OAuth consent screen** → Internal (or External + add yourself as a test user).
3. **Credentials** → Create OAuth 2.0 Client ID (Web application).
   Authorized redirect URI: `http://localhost:8000/api/google/callback`.
   Save the client id + secret into `.env`.
4. **Pub/Sub** → create topic, e.g. `crm-gmail`. Grant
   `gmail-api-push@system.gserviceaccount.com` the **Pub/Sub Publisher** role on that topic.

### Public URL (ngrok in dev)

Google can't push to localhost. Run:
```
ngrok http 8000
```
Set `API_PUBLIC_URL` in `.env` to the resulting `https://...ngrok.io`.

### Pub/Sub push subscription

1. Pub/Sub → topic → "Create subscription" → Push.
2. Endpoint: `${API_PUBLIC_URL}/api/google/webhooks/gmail?token=<long-random-string>`
3. Set the same string into `GOOGLE_PUBSUB_VERIFICATION_TOKEN` in `.env`.

### Encryption key

Refresh tokens are encrypted at rest:
```
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```
Put the output into `TOKEN_ENCRYPTION_KEY`.

### Per-user setup

Once the above is in place each user goes to **Settings → Integrations** and clicks
**Connect Google**. After connecting they can hit **Start Gmail watch** and
**Start Calendar watch** so changes flow into the CRM in near-real-time.

Manual `Sync now` works without Pub/Sub.

## Conventions

Mirrors `Jansankhya/jansankhya.data.backend`:

- Sync SQLAlchemy + `db.query()` style
- `get_current_user` returns a dict (not ORM)
- Custom field definitions stored as a JSONB array on a parent settings row
- `key` + `type` immutable after create; archive instead of delete
- Values keyed by definition uuid `id` (not `key`) on entity rows
- GIN index on `custom_fields` columns
