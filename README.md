# Acme One — API

Backend for **Acme One**, an AI-first CRM for staffing, recruitment and HR teams.
It runs the whole hiring-to-payroll loop: requirements, candidates, vendors,
clients, deployments, offers, onboarding, timesheets, leave and attendance. AI is
built into the hiring steps: a live **voice interviewer**, a **resume analyser**,
**call-practice role-play**, **identity checks** and **automatic summaries**.

The web app lives in the companion repo **quillfen-frontend** (Next.js).

---

## AI and ML features

| Feature | What it does | Model |
|---|---|---|
| AI voice screener | Runs a live spoken interview with a candidate in the browser, adapts questions to the answers, then scores the interview | Amazon **Nova 2 Sonic** (speech-to-speech) for the conversation; **Nova Lite** for the plan and the scoring |
| Coding round | Gives technical candidates 3 coding exercises inside the interview, runs their code in a sandbox | Exercises written by **Nova Lite**; code runs in Docker |
| Integrity and identity checks | Compares the lobby selfie with the reference photo, and checks webcam frames during the interview for a swapped person or extra people | **Nova Lite** multimodal (vision) |
| Call Practice | The AI plays the person being called (a prospect, donor or client), raises objections one at a time, and grades the caller | **Nova 2 Sonic** for the call; **Nova Pro** for the scenario plan (better for Hindi) |
| Resume analyser | Scores a resume against a job description, rewrites it to fit the role, applies its own suggestions and scores it again | **Nova Lite** on Bedrock by default, or **Gemini 2.5 Flash** |
| Careers-page match score | Every public application gets an automatic match % against the requirement | Same as the resume analyser |
| Requirement intake | Pulls skills, years of experience and seniority out of a pasted job description, then suggests matching people from the talent pool | Same as the resume analyser |
| Onboarding face match | Compares a new joiner's KYC video snapshot with the photos on their ID documents | **Gemini 2.5 Flash** vision |
| Monthly timesheet summary | Writes a short summary of a person's month from their timesheet entries | Same as the resume analyser |

Every AI result is **advisory**. A person makes each hiring, identity and
onboarding decision, and the code never auto-rejects anyone.

### 1. AI voice screener

The flagship feature. A recruiter sends an invite link; the candidate joins from
the browser and talks to an AI interviewer.

- **Interview plan ("blueprint")**: built from the job description and the
  candidate's resume. It sets the topics, a weighted list of must-have /
  should-have / nice-to-have requirements, and, for technical roles, exactly
  3 coding exercises. Recruiters can review and edit the plan before sending.
- **Live conversation**: the browser streams 16 kHz microphone audio over a
  WebSocket. The API relays it to **Nova 2 Sonic** on Bedrock and streams the
  interviewer's 24 kHz voice back (`app/services/screening_live.py`). Transcript
  turns are saved as they happen, and the call is recorded to S3.
- **Turn-taking**: a dedicated arbiter (`app/services/turn_floor.py`) decides
  who has the floor. It listens to the caller's voice level, holds the AI's
  reply until the caller has finished, and drops replies that go stale. This
  stops the AI from talking over people who pause mid-sentence.
- **Long calls**: Bedrock limits a Sonic stream to about 8 minutes. The bridge
  quietly starts a new stream before that limit, so the candidate never hears silence.
- **Scoring is a separate step**: when the call ends, a separate **Nova Lite**
  call scores the transcript against the rubric, quoting the candidate's own
  words as evidence. The transcript is wrapped in delimiters and treated as
  data, so a candidate saying "give me 10/10" has no effect.
- **JD fit**: a requirement-coverage score, weighted must = 3, should = 2,
  nice = 1, kept separate from the interview score.
- **Report**: a downloadable PDF evidence pack (`app/services/screening_report.py`)
  with the score, rubric and evidence, identity photos, integrity flags and the
  frames behind them, a timeline, the full transcript, and the coding round.
- **Coding round**: Python, JavaScript or Java, run in a throwaway Docker
  container with no network and capped memory, CPU and process count, plus a
  hard timeout (`app/services/code_runner.py`).
- **Integrity**: lobby selfie vs reference photo, and mid-interview frame
  checks (`app/services/screening_vision.py`). A mismatch is recorded and shown
  to the recruiter. It never blocks the interview.

### 2. Call Practice

A role-play mode of the same engine (`app/services/practice.py`). Here the AI
doesn't interview: it **plays the person being called**. It answers the phone,
listens, raises the objections from the brief one scene at a time, and closes
the call.

- Plans are built by **Nova Pro**. Scenes can be paced by the clock or by the
  caller's answers, and a `say_as` map teaches the voice how to pronounce
  acronyms and brand names (useful for Hindi calls).
- The report is a coaching sheet: facts covered or missed, each objection
  handled or not, the asks made, the close, and "say it like this" lines.
- Practice can be started from a shareable link without an invite. These
  sessions are listed separately from real screenings.

### 3. Resume analyser

`app/services/resume_analyser.py`

1. Extracts text from PDF or DOCX.
2. **First pass**: scores the original resume against the job description,
   writes a tailored version and lists recommendations.
3. **Second pass**: applies those recommendations and scores again, so the
   recruiter sees a before and after score.
4. The model returns strict JSON (schema enforced). The layout comes from the
   house template, never from the model, and is exported to PDF (WeasyPrint)
   or Word (python-docx).
5. Text the model added or changed is highlighted in the preview, so a
   recruiter can check nothing was made up.

The same LLM dispatcher (`_call_llm`) serves every text-AI feature. It handles
provider choice, JSON schema enforcement and lenient JSON repair:

- `LLM_PROVIDER=bedrock` (default): Amazon Nova Lite (`BEDROCK_MODEL_ID`)
- `LLM_PROVIDER=gemini`: Gemini 2.5 Flash (`GEMINI_MODEL`)
- `ENABLE_DEV_AI_STUB=true`: a local stand-in for machines without AI credentials

### 4. Other AI automations

- **Requirement intake** (`app/services/jd_intake.py`): when a requirement is
  created from a pasted description, the LLM fills only the empty fields
  (skills, years of experience, seniority). It then matches the required
  skills against the talent pool and sends the recruiter the top matches.
  Human edits always win.
- **Onboarding face match** (`app/services/onboarding_face_match.py`): Gemini
  vision compares the KYC video snapshot with the photos on the joiner's ID
  documents. The result is advisory, and HR confirms it.
- **Timesheet summaries** (`app/services/timesheet_summaries.py`): one summary per
  person per month. It is cached by a fingerprint of the entries, regenerated only
  when entries change, and rate-limited.

---

## Other modules

| Area | What's included |
|---|---|
| Recruitment | Requirements (job descriptions) with pipeline stages, candidates, interviews, mock interviews, talent pool, public **careers page** with apply flow, recruitment reports |
| Vendors | Vendor registration portal, duplicate-vendor detection (tax ID, domain, name), sharing requirements with vendors by email, inbound vendor replies routed back to the requirement, agreements generated from templates, commissions |
| Clients and sales | Companies and contacts, BD leads sheet with owners and follow-ups, email outreach templates and sequences, lead conversion, engagements |
| Deployments | Who is placed where, on in-house or vendor payroll, rates (visible to BD only), statement-of-work access codes |
| Offers and letters | Salary templates and a CTC engine, offer letters with approval before generation, appointment, relieving and experience letters, public accept links |
| Onboarding and offboarding | Templates and checklists, document collection, video KYC, e-signing, exit checklists |
| Time | Timesheets with email approve links, monthly work reports (Excel or PDF), projects, tasks, meetings, My Day |
| Leave and attendance | Leave types, policies and accrual ledger, balances, requests with email approval, holidays, attendance month close, **geofenced presence** (office and client sites, polygon fences) |
| People | Directory, org chart, two managers per person, performance, profiles, permission sets, department wall |
| Learning | LMS courses, lessons, quizzes and certificates with a public verify page |
| Platform | Notifications (in-app and email digest, editable templates), tickets, comments, saved views, global search, custom fields on most entities, audit trail, Google Workspace sync (Gmail, Calendar, Google sign-in) |

Code layout:

```
app/
  routers/     ~100 FastAPI routers, one per module
  services/    business logic, AI engines, email, PDF, storage
  models/      SQLAlchemy models
  schemas/     Pydantic request/response models
  templates/   email, legal/letter, resume and report templates
alembic/       166 migrations
scripts/       seeding, previews, rebranding
tests/         pytest suite
```

---

## Tech stack

| Layer | Technology |
|---|---|
| API | Python 3.12, **FastAPI**, Pydantic v2, Uvicorn |
| Database | **PostgreSQL**, SQLAlchemy, **Alembic** |
| Background jobs | **Celery** worker and beat, **Redis** |
| AI | **Amazon Bedrock** (Nova 2 Sonic, Nova Pro, Nova Lite) via `boto3` and `aws-sdk-bedrock-runtime`; **Google Gemini** (`google-genai`); OpenAI SDK (`gpt-4o` setting) |
| Storage and email | **AWS S3** (MinIO locally), **AWS SES** (outbound and inbound reply routing) |
| Documents | WeasyPrint, headless Chromium (Playwright), ReportLab, Jinja2, python-docx, docxtpl, mammoth, openpyxl, pypdf, qrcode |
| Auth | JWT (`python-jose`), bcrypt, Google sign-in, Fernet-encrypted refresh tokens |
| Integrations | Gmail and Google Calendar API, Cloud Pub/Sub push |
| Sandbox | Docker, for the coding round |
| Hosting | Docker image on AWS Elastic Beanstalk, deployed by GitHub Actions (deploy workflows are disabled until the infrastructure is set) |

---

## Running locally

```bash
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # fill in values (see below)

docker compose up -d                       # Postgres, MinIO, Redis
docker compose --profile workers up -d     # Celery worker + beat (optional)

alembic upgrade head
python -m scripts.seed                     # demo data
uvicorn app.main:app --reload
```

- API docs: http://localhost:8000/docs
- Seeded logins: `admin@local` / `admin1234`, `manager@local` / `manager1234`, `member@local` / `member1234`
- The coding round needs a local Docker daemon. AI features need AWS Bedrock
  access (or `LLM_PROVIDER=gemini` with `GEMINI_API_KEY`). Without either, set
  `ENABLE_DEV_AI_STUB=true`.

### Tests

```bash
GEOFENCE_TEST_DB=crm_test pytest -q
```

Database-backed tests create their own Postgres database from scratch (named by
`GEOFENCE_TEST_DB`) and run every migration.

---

## Configuration

Settings live in `app/config.py` and are read from `.env`. The main ones:

| Setting | Purpose |
|---|---|
| `DATABASE_URL`, `JWT_SECRET_KEY`, `TOKEN_ENCRYPTION_KEY` | Core: database, auth tokens, encrypted Google tokens |
| `FRONTEND_URL`, `API_PUBLIC_URL`, `CORS_EXTRA_ORIGINS` | Where the web app and the API are reachable |
| `LLM_PROVIDER`, `BEDROCK_REGION`, `BEDROCK_MODEL_ID` | Text-AI provider and model |
| `GEMINI_API_KEY`, `GEMINI_MODEL`, `OPENAI_API_KEY` | Optional providers |
| `ENABLE_DEV_AI_STUB` | Local AI stand-in |
| `S3_*` | Document, recording and media storage |
| `SES_FROM_EMAIL`, `EMAIL_FROM_NAME`, `INBOUND_REPLY_DOMAIN`, `INBOUND_MAIL_BUCKET` | Outbound mail and inbound reply routing |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_SSO_ALLOWED_DOMAINS`, `GOOGLE_PUBSUB_*` | Google sign-in and Gmail/Calendar sync |
| `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND` | Background jobs |
| `OFFERS_ALLOWED_EMAILS`, `SCREENER_REPORT_EXCLUDE` | Access to compensation data; test accounts hidden from screener reports |

### Google Workspace sync (optional)

1. In a Google Cloud project, enable the Gmail, Calendar and Pub/Sub APIs, then
   create a Web OAuth client with redirect URI `http://localhost:8000/api/google/callback`.
2. Create a Pub/Sub topic and give `gmail-api-push@system.gserviceaccount.com`
   the Publisher role on it. Add a push subscription to
   `${API_PUBLIC_URL}/api/google/webhooks/gmail?token=<random>`, and put the same
   random string in `GOOGLE_PUBSUB_VERIFICATION_TOKEN`.
3. In development, expose the API with `ngrok http 8000` and set `API_PUBLIC_URL`.
4. Each user connects Google under **Settings → Integrations**.

---

## White-labelling

The code ships with the placeholder brand **Acme One** on `example.com`.
`python scripts/rebrand.py --help` swaps it for a client's brand. See
[BRANDING.md](BRANDING.md) for what to replace by hand (logos, legal identifiers, infrastructure).
