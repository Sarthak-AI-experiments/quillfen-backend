from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql://crm:crm@localhost:5432/crm"
    jwt_secret_key: str = "change-me"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 60
    refresh_token_expire_days: int = 7
    frontend_url: str = "http://localhost:3000"
    # Public base of THIS api, used for links a mail client opens directly
    # (one-click unsubscribe). Defaults from frontend_url when unset:
    # one.example.com -> crm-backend.example.com.
    api_public_url: str = ""
    # Shared secret the deploy pipeline presents to ask "is an interview live?"
    # (X-Deploy-Guard header). Empty = the ops endpoint is hidden (404).
    deploy_guard_token: str = ""
    # Extra browser origins allowed to call this API, comma-separated
    # (e.g. "https://one.example.com"). frontend_url and the
    # localhost dev ports are always allowed on top of these.
    cors_extra_origins: str = ""

    s3_bucket: str = "crm-documents"
    # Raw inbound mail from SES (vendor replies). Same region as everything
    # else — see the single-region rule.
    inbound_mail_bucket: str = "acme-inbound-mail-usw2"
    inbound_mail_prefix: str = "inbound/"
    # Domain that reply-routing addresses (jd-{token}@…, note-{token}@…) are
    # minted on. Each deployed organisation gets its own subdomain + SES
    # receipt rule + bucket prefix, so one org's poller never drains another's
    # replies (lejc-reply.example.com -> inbound-lejc/, 2026-11-05).
    inbound_reply_domain: str = "reply.example.com"
    s3_region: str = "us-east-1"
    s3_endpoint_url: str | None = None
    s3_public_endpoint_url: str | None = None
    s3_access_key: str | None = None
    s3_secret_key: str | None = None

    google_client_id: str | None = None
    google_client_secret: str | None = None
    google_redirect_uri: str = "http://localhost:8000/api/google/callback"
    google_project_id: str | None = None
    # Google SSO login: comma-separated Workspace domains allowed to sign in
    # (matched against the ID token's `hd` claim / verified email domain).
    # Empty = no domain restriction (email must still match an existing user).
    google_sso_allowed_domains: str = ""
    google_pubsub_topic: str | None = None
    google_pubsub_verification_token: str | None = None
    # Public base URL of this API (Google must reach it for Calendar push channels).
    # In dev, use ngrok and set to e.g. https://abc123.ngrok.io
    api_public_url: str = "http://localhost:8000"

    token_encryption_key: str | None = None

    celery_broker_url: str = "redis://localhost:6379/0"
    celery_result_backend: str = "redis://localhost:6379/1"

    # Cadence send throttling (per cadence owner)
    cadence_send_per_hour: int = 60
    cadence_min_seconds_between_sends: int = 30

    # SES (transactional email — invites, decisions, assignments)
    ses_from_email: str | None = None
    # Display name on outgoing mail — "Acme One <contact@…>", not bare "contact".
    email_from_name: str = "Acme One"
    # Outreach (BD cold email): sent from the product identity, replies to the
    # BD team inbox — Satish's call, 2026-08-31.
    outreach_from_email: str = "one@example.com"
    outreach_reply_to: str = "bd@example.com"
    ses_region: str = "us-west-2"
    # Set to true in dev to no-op email sends instead of hitting SES.
    email_dry_run: bool = False
    # Master kill switch for the email outbox drain. False = pending rows are
    # marked skipped instead of sent. (Queueing still records everything.)
    email_enabled: bool = True
    # Safety net for non-production environments: when set (comma-separated
    # addresses), the outbox delivers ONLY to these; everything else is
    # recorded as skipped. Leave empty in production. This is what makes a
    # local backend pointed at the production database structurally unable
    # to email real employees.
    email_allowlist: str = ""
    # AI Screener reports: comma-separated emails of people whose screenings
    # are internal tests (devs/admins) — hidden from the scorecard, the
    # Recruiter filter and the totals. Satish 2026-09-15: "remove Sarthak and
    # Ravi from the list". Config, not code, so the list changes without a deploy.
    screener_report_exclude: str = ""
    # Offers (offer letters + salary templates) carry compensation data.
    # Comma-separated emails of the ONLY people who may see the module —
    # this overrides profiles, including Administrator. Empty = no extra
    # gate (staging). Satish 2026-09-16: "No developer should have access to
    # sensitive information in production apart from Sarthak."
    offers_allowed_emails: str = ""
    # CC on the "candidate accepted / declined" mail to the offer's creator
    # (Satish 2026-09-16: "along cc hr@example.com"). Comma-separated.
    offers_hr_cc: str = "hr@example.com"
    # Confidential SOWs (2026-09-22): only these emails may view/download client SOWs, after an emailed one-time code.
    # Administrator profile does NOT bypass. Empty = nobody (SOWs stay filed but unreadable).
    sow_allowed_emails: str = ""
    sow_unlock_minutes: int = 30
    # Approvers for offers and HR letters. Non-empty = Generate needs an approval first
    # (an approver generating counts as approving). Satish 2026-09-17: "Satish will approve the letters".
    offers_approvers: str = ""   # off by default (Satish 2026-09-17: skip approvals until HR has tested the letter); staging sets it
    # Shared-secret token for the SES→SNS events webhook
    # (POST /api/email/ses-events?token=...). Empty disables the endpoint.
    ses_webhook_token: str = ""
    # Google Chat incoming-webhook URL for the transitional daily-updates
    # bridge (evening post of everyone's timesheet notes into the existing
    # Chat space). Empty = bridge off.
    google_chat_webhook_url: str = ""

    # BD/ops inbox that receives a copy (BCC) of every admin-action notification
    # email, plus dedicated notices for JD creation and quiz-question uploads.
    # Set BD_NOTIFY_EMAIL="" to disable all BD copies. Scheduled digests are
    # intentionally excluded (they pass admin_bcc=False).
    bd_notify_email: str = "bd@example.com"

    # Payroll leave-summary monthly digest.
    # Comma-separated list of recipient emails. Empty disables the scheduled
    # email; the on-demand JSON/CSV endpoints still work without it.
    # e.g. PAYROLL_REPORT_RECIPIENTS="payroll@example.com,hr@example.com"
    payroll_report_recipients: str = ""

    # OpenAI — resume analyser
    openai_api_key: str | None = None
    openai_model: str = "gpt-4o"

    gemini_api_key: str | None = None
    gemini_model: str = "gemini-2.5-flash"

    # AI screener — global interview policy. These are org policy, not
    # per-role tuning: the model derives what to probe from the JD and resume,
    # so the only knobs here are the safety/cost rails. Copied onto each
    # session at invite time so a row records what actually governed that run.
    screener_max_duration_min: int = 45
    screener_max_questions: int = 10
    # Turn-taking in live voice calls (app/services/turn_floor.py). The
    # interviewer's reply is held until the caller has been quiet this long; a
    # caller who pauses to think is not cut off. 0 turns the hold off.
    screener_reply_hold_sec: float = 3.5
    # Nova 2 Sonic's own end-of-turn patience: HIGH 1.5 s, MEDIUM 1.75 s, LOW 2 s.
    # Empty = leave the model's default.
    screener_endpointing: str = "LOW"
    # Subjects the interviewer must never raise, injected into every prompt.
    # Legally load-bearing — keep this list, don't move it per-role.
    screener_banned_topics: str = (
        "age,marital status,pregnancy,children,family plans,religion,caste,"
        "ethnicity,national origin,disability,health,sexual orientation,"
        "political affiliation,union membership,salary history"
    )
    # Invite magic-link lifetime.
    # EXTERNAL TOKEN POLICY (Satish, 2026-08-28): every credential handed to
    # someone outside the org — screener invites, timesheet email actions,
    # vendor reply addresses, onboarding and user invites — expires in 7 days.
    # Override per-type only with a deliberate reason; the default is the rule.
    external_token_ttl_days: int = 7
    screener_invite_ttl_days: int = 7
    # Optional integration webhook — POSTed the report JSON on completion.
    screener_webhook_url: str = ""
    # Deliberate exception to the 7-day rule (Satish, 2026-08-28): vendors
    # source on their own clock, and a portal link that dies mid-search pushes
    # them back to emailing resumes — the manual process this replaces.
    vendor_reply_ttl_days: int = 21
    # Retention for recorded candidate audio/video (sensitive personal data).
    screener_media_retention_days: int = 90

    # Resume-analyser LLM provider. "bedrock" (Amazon Nova on AWS Bedrock) is the
    # default; set LLM_PROVIDER=gemini to fall back without a redeploy.
    llm_provider: str = "bedrock"
    bedrock_region: str = "us-west-2"
    bedrock_model_id: str = "amazon.nova-lite-v1:0"
    # Local development only: timesheet day summaries come from a stand-in that
    # stitches the entries' own lines together (no model call), for machines
    # without Bedrock/Gemini credentials. Never set in staging/production.
    enable_dev_ai_stub: bool = False


@lru_cache
def get_settings() -> Settings:
    return Settings()
