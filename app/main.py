import logging

# App loggers at INFO, third-party at WARNING. Without a root handler Python's
# lastResort handler drops everything below WARNING — a 45-minute prod interview
# (2026-09-04) rotated its Sonic stream seven times and logged none of them.
logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
logging.getLogger("app").setLevel(logging.INFO)

from fastapi import Depends, FastAPI, HTTPException, Request
from sqlalchemy.orm import Session
from app.database import get_db
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.routers import (
    auth_router,
    users_router,
    lead_custom_fields_router,
    leads_router,
    bd_leads_router,
    saved_views_router,
    companies_router,
    contacts_router,
    outreach_router,
    my_day_router,
    pipeline_router,
    dashboards_router,
    sales_admin_router,
    company_vendor_custom_fields_router,
    company_client_custom_fields_router,
    documents_router,
    candidates_router,
    candidate_custom_fields_router,
    engagements_router,
    interviews_router,
    interview_reports_router,
    interview_custom_fields_router,
    tasks_router,
    task_custom_fields_router,
    activities_router,
    comments_router,
    timesheet_feedback_router,
    mock_interviews_router,
    screenings_router,
    screening_reports_router,
    timesheet_reports_router,
    work_reports_router,
    timesheet_summaries_router,
    leave_reports_router,
    offers_router, legal_entities_router, salary_templates_router, offers_public_router, letters_router, letters_public_router,
    screening_public_router,
    screening_live_router,
    entity_lookup_router,
    google_oauth_router,
    google_webhooks_router,
    email_webhooks_router,
    notification_admin_router,
    timesheet_email_actions_router,
    leave_email_actions_router,
    agreement_templates_router,
    deployments_router,
    commissions_router,
    messages_router,
    meetings_router,
    upload_router,
    conversions_router,
    conversion_custom_fields_router,
    reports_router,
    recruitment_reports_router,
    search_router,
    notifications_router,
    leave_types_router,
    
    leave_balances_router,
    leave_requests_router,
    holidays_router,
    attendance_router,
    geofences_router,
    presence_router,
    leave_ledger_router,
    resources_router,
    projects_router,
    timesheets_router,
    project_custom_fields_router,
    timesheet_custom_fields_router,
    timesheet_entry_custom_fields_router,
    onboarding_router,
    onboarding_templates_router,
    onboarding_custom_fields_router,
    onboarding_document_custom_fields_router,
    onboarding_template_custom_fields_router,
    lms_categories_router,
    lms_courses_router,
    lms_learn_router,
    lms_course_custom_fields_router,
    lms_lesson_custom_fields_router,
    lms_enrollment_custom_fields_router,
    resume_templates_router,
    resume_analyzer_router,
    jds_router,
    vendor_shares_router,
    vendor_portal_router,
    vendor_registrations_router, vendor_register_public_router,
    careers_router,
    practice_links_router, practice_public_router,
    api_keys_router,
    permissions_router,
    tickets_router,
    people_router,
    org_router,
    dept_wall_router,
    approvals_router,
    unsubscribe_router,
    performance_router,
)

settings = get_settings()

app = FastAPI(
    title="CRM API",
    description="Internal lead-generation CRM",
    version="0.6.0",
    docs_url="/docs",
    redoc_url="/redoc",
)

# Browser origins allowed to call this API. The deployed frontend origin comes
# from FRONTEND_URL / CORS_EXTRA_ORIGINS; the localhost ports keep dev working.
# dict.fromkeys de-dupes while preserving order (frontend_url is often localhost).
_cors_origins = list(dict.fromkeys(
    [settings.frontend_url]
    + [o.strip() for o in settings.cors_extra_origins.split(",") if o.strip()]
    + ["http://localhost:3000", "http://localhost:3001"]
))

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

for r in (
    auth_router, users_router,
    lead_custom_fields_router, leads_router, bd_leads_router, saved_views_router,
    companies_router,
    contacts_router,
    outreach_router,
    my_day_router,
    pipeline_router,
    dashboards_router,
    sales_admin_router,
    company_vendor_custom_fields_router, company_client_custom_fields_router,
    documents_router,
    candidates_router, candidate_custom_fields_router, engagements_router,
    interviews_router, interview_reports_router, interview_custom_fields_router,
    tasks_router, task_custom_fields_router, activities_router,
    comments_router, timesheet_feedback_router,
    mock_interviews_router,
    # reports mounts BEFORE screenings_router: its literal /screenings/reports/*
    # paths must not be swallowed by GET /screenings/{session_id}/…
    screening_reports_router,
    screenings_router, screening_public_router, screening_live_router,
    offers_router, legal_entities_router, salary_templates_router, offers_public_router, letters_router, letters_public_router,
    entity_lookup_router,
    google_oauth_router, google_webhooks_router, email_webhooks_router, notification_admin_router, timesheet_email_actions_router, leave_email_actions_router, agreement_templates_router, deployments_router, commissions_router, messages_router, meetings_router,
    upload_router,
    conversions_router, conversion_custom_fields_router, reports_router,
    recruitment_reports_router,
    search_router, notifications_router,
    leave_types_router, leave_balances_router,
    leave_requests_router, holidays_router, attendance_router, geofences_router, presence_router, leave_ledger_router, resources_router,
    # timesheet reports mount BEFORE timesheets_router: /timesheets/reports/* must not be read as GET /timesheets/{id}
    projects_router, timesheet_reports_router, leave_reports_router, timesheets_router,
    project_custom_fields_router, timesheet_custom_fields_router, timesheet_entry_custom_fields_router,
    # IMPORTANT: routers that share the `/onboarding` prefix MUST mount before
    # `onboarding_router`. The main router has a `GET /{onboarding_id}` catch-all,
    # which otherwise swallows literal paths like `/onboarding/templates` and
    # `/onboarding/templates?include_inactive=true` and returns 404 because
    # "templates" isn't a valid UUID for an onboarding row.
    onboarding_templates_router,
    onboarding_custom_fields_router, onboarding_document_custom_fields_router, onboarding_template_custom_fields_router,
    onboarding_router,
    lms_categories_router, lms_courses_router, lms_learn_router,
    lms_course_custom_fields_router, lms_lesson_custom_fields_router, lms_enrollment_custom_fields_router,
    resume_templates_router, resume_analyzer_router,
    jds_router,
    vendor_shares_router,
    vendor_portal_router,
    vendor_registrations_router, vendor_register_public_router,
    careers_router,
    practice_links_router, practice_public_router,
    api_keys_router,
    permissions_router,
    tickets_router,
    people_router,
    org_router,
    dept_wall_router,
    approvals_router,
    unsubscribe_router,
    performance_router,
    work_reports_router,
    timesheet_summaries_router,
):
    app.include_router(r, prefix="/api")


# Partner API: its own app with its own docs, mounted under /api/v1. The CORS
# middleware above wraps it too. See app.routers.api_v1.
from app.routers.api_v1 import v1_app  # noqa: E402
app.mount("/api/v1", v1_app)


@app.get("/")
def root():
    return {"message": "CRM API", "docs": "/docs"}


@app.get("/health")
def health():
    return {"status": "healthy"}


@app.on_event("shutdown")
async def _mark_shutting_down():
    # Live screening sockets read this: a restart must PAUSE an interview
    # (close 1012 → browser reconnects and resumes), never end and score it.
    from app.routers import screening_live
    screening_live.SHUTTING_DOWN = True


@app.get("/api/ops/live-screenings", include_in_schema=False)
def ops_live_screenings(request: Request, db: Session = Depends(get_db)):
    """Deploy guard: how many screening interviews are live right now.

    Presented with the shared token only (no user auth — CI calls it). LIVE =
    session_is_live(): socket wrote within 10 min OR a coding exercise is
    open (started, not submitted, <2h). Other in_progress rows are parked
    (candidate dropped, may resume) and do not hold a deploy."""
    token = settings.deploy_guard_token
    if not token or request.headers.get("X-Deploy-Guard", "") != token:
        raise HTTPException(status_code=404, detail="Not found")
    from app.models.screening import ScreeningSession
    from app.services.screening import session_is_live
    rows = db.query(ScreeningSession).filter(
        ScreeningSession.status == "in_progress",
        ScreeningSession.deleted_at.is_(None),
    ).all()
    live = sum(1 for r in rows if session_is_live(r))
    return {"in_progress": len(rows), "live": live, "parked": len(rows) - live}
