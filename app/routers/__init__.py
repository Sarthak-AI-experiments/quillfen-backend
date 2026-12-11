from app.routers.auth import router as auth_router
from app.routers.users import router as users_router
from app.routers.lead_custom_fields import router as lead_custom_fields_router
from app.routers.leads import router as leads_router
from app.routers.saved_views import router as saved_views_router

# Phase 2
from app.routers.companies import router as companies_router
from app.routers.contacts import router as contacts_router
from app.routers.outreach import router as outreach_router
from app.routers.my_day import router as my_day_router
from app.routers.pipeline import router as pipeline_router
from app.routers.dashboards import router as dashboards_router
from app.routers.sales_admin import router as sales_admin_router
from app.routers.company_vendor_custom_fields import router as company_vendor_custom_fields_router
from app.routers.company_client_custom_fields import router as company_client_custom_fields_router
from app.routers.documents import router as documents_router
from app.routers.candidates import router as candidates_router
from app.routers.candidate_custom_fields import router as candidate_custom_fields_router
from app.routers.engagements import router as engagements_router
from app.routers.interviews import router as interviews_router
from app.routers.interview_reports import router as interview_reports_router
from app.routers.interview_custom_fields import router as interview_custom_fields_router

# Phase 3
from app.routers.tasks import router as tasks_router
from app.routers.task_custom_fields import router as task_custom_fields_router
from app.routers.activities import router as activities_router
from app.routers.comments import router as comments_router
from app.routers.timesheet_feedback import router as timesheet_feedback_router
from app.routers.mock_interviews import router as mock_interviews_router
from app.routers.screenings import router as screenings_router
from app.routers.screening_reports import router as screening_reports_router
from app.routers.timesheet_reports import router as timesheet_reports_router
from app.routers.work_reports import router as work_reports_router
from app.routers.timesheet_summaries import router as timesheet_summaries_router
from app.routers.leave_reports import router as leave_reports_router
from app.routers.offers import router as offers_router, entities_router as legal_entities_router, salary_router as salary_templates_router
from app.routers.screening_public import router as screening_public_router
from app.routers.offers_public import router as offers_public_router
from app.routers.letters import router as letters_router
from app.routers.letters_public import router as letters_public_router
from app.routers.screening_live import router as screening_live_router
from app.routers.entity_lookup import router as entity_lookup_router

# Phase 4
from app.routers.google_oauth import router as google_oauth_router
from app.routers.google_webhooks import router as google_webhooks_router
from app.routers.messages import router as messages_router
from app.routers.meetings import router as meetings_router
from app.routers.upload import router as upload_router

# Phase 5

# Phase 6
from app.routers.conversions import router as conversions_router
from app.routers.conversion_custom_fields import router as conversion_custom_fields_router
from app.routers.reports import router as reports_router
from app.routers.recruitment_reports import router as recruitment_reports_router

# Tie-up: search + notifications
from app.routers.search import router as search_router
from app.routers.notifications import router as notifications_router
from app.routers.email_webhooks import router as email_webhooks_router
from app.routers.notification_admin import router as notification_admin_router
from app.routers.timesheet_email_actions import router as timesheet_email_actions_router
from app.routers.leave_email_actions import router as leave_email_actions_router
from app.routers.agreement_templates import router as agreement_templates_router
from app.routers.deployments import router as deployments_router
from app.routers.commissions import router as commissions_router

# Phase 7 — Attendance & Leave
from app.routers.leave_types import router as leave_types_router
from app.routers.leave_balances import router as leave_balances_router
from app.routers.leave_requests import router as leave_requests_router
from app.routers.holidays import router as holidays_router
from app.routers.attendance import router as attendance_router
from app.routers.geofences import router as geofences_router
from app.routers.presence import router as presence_router
from app.routers.resources import router as resources_router
from app.routers.leave_ledger import router as leave_ledger_router

# Phase 8 — Projects & Timesheets
from app.routers.projects import router as projects_router
from app.routers.timesheets import router as timesheets_router
from app.routers.timesheet_custom_fields import (
    project_router as project_custom_fields_router,
    timesheet_router as timesheet_custom_fields_router,
    timesheet_entry_router as timesheet_entry_custom_fields_router,
)

# Phase 9 — Onboarding
from app.routers.onboarding import router as onboarding_router
from app.routers.onboarding_templates import router as onboarding_templates_router
from app.routers.onboarding_custom_fields import (
    onboarding_router as onboarding_custom_fields_router,
    document_router as onboarding_document_custom_fields_router,
    template_router as onboarding_template_custom_fields_router,
)

# Phase 10 — LMS
from app.routers.lms_categories import router as lms_categories_router
from app.routers.lms_courses import router as lms_courses_router
from app.routers.lms_learn import router as lms_learn_router
from app.routers.lms_custom_fields import (
    course_router as lms_course_custom_fields_router,
    lesson_router as lms_lesson_custom_fields_router,
    enrollment_router as lms_enrollment_custom_fields_router,
)

# Phase 11 — Bench + Resume Analyser
from app.routers.resume_templates import router as resume_templates_router
from app.routers.resume_analyzer import router as resume_analyzer_router

# Phase 12 — Job Descriptions
from app.routers.jds import router as jds_router
from app.routers.vendor_shares import router as vendor_shares_router
from app.routers.vendor_portal import router as vendor_portal_router
from app.routers.vendor_registrations import router as vendor_registrations_router
from app.routers.vendor_registrations import public_router as vendor_register_public_router
from app.routers.careers import router as careers_router
from app.routers.practice_links import admin_router as practice_links_router, public_router as practice_public_router
from app.routers.api_keys import router as api_keys_router

# Phase 13 — Permissions (profiles + permission sets)
from app.routers.permissions import router as permissions_router

# Phase 14 — Query & Ticket Management
from app.routers.tickets import router as tickets_router

# Phase 15 — Unified People module (see PEOPLE-MODULE-SPEC.md)
from app.routers.people import router as people_router
from app.routers.org import router as org_router

# RM Modules redesign — Team Space wall + unified approvals feed + performance
from app.routers.dept_wall import router as dept_wall_router
from app.routers.approvals import router as approvals_router
from app.routers.performance import router as performance_router
from app.routers.unsubscribe import router as unsubscribe_router
from app.routers.bd_leads import router as bd_leads_router

__all__ = [
    "dept_wall_router", "approvals_router", "performance_router",
    "unsubscribe_router",
    "auth_router", "users_router", "people_router",
    "lead_custom_fields_router", "leads_router", "saved_views_router",
    "companies_router",
    "contacts_router",
    "templates_router",
    "outreach_router",
    "my_day_router",
    "pipeline_router",
    "dashboards_router",
    "sales_admin_router",
    "company_vendor_custom_fields_router", "company_client_custom_fields_router",
    "documents_router",
    "candidates_router", "candidate_custom_fields_router", "engagements_router",
    "interviews_router", "interview_reports_router", "interview_custom_fields_router",
    "tasks_router", "task_custom_fields_router", "activities_router",
    "entity_lookup_router",
    "google_oauth_router", "google_webhooks_router", "messages_router", "meetings_router",
    "upload_router",
    "conversions_router", "conversion_custom_fields_router", "reports_router",
    "recruitment_reports_router",
    "search_router", "notifications_router", "email_webhooks_router", "notification_admin_router",
    "leave_types_router", "leave_balances_router",
    "leave_requests_router", "holidays_router",
    "attendance_router", "geofences_router", "presence_router", "leave_ledger_router", "resources_router",
    "projects_router", "timesheets_router", "timesheet_email_actions_router",
    "leave_email_actions_router", "agreement_templates_router", "deployments_router", "commissions_router",
    "project_custom_fields_router", "timesheet_custom_fields_router", "timesheet_entry_custom_fields_router",
    "onboarding_router", "onboarding_templates_router",
    "onboarding_custom_fields_router", "onboarding_document_custom_fields_router", "onboarding_template_custom_fields_router",
    "lms_categories_router", "lms_courses_router", "lms_learn_router",
    "lms_course_custom_fields_router", "lms_lesson_custom_fields_router", "lms_enrollment_custom_fields_router",
    "resume_templates_router", "resume_analyzer_router",
    "jds_router",
    "vendor_shares_router",
    "vendor_portal_router",
    "vendor_registrations_router",
    "vendor_register_public_router",
    "careers_router",
    "practice_links_router", "practice_public_router",
    "api_keys_router",
    "permissions_router",
    "tickets_router",
]
