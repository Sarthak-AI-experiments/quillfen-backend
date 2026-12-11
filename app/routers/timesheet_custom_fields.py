"""Custom-field admin routers for Projects, Timesheets, and Timesheet Entries."""
from app.routers.custom_fields_factory import make_custom_fields_router

project_router = make_custom_fields_router(
    entity_type="project",
    prefix="/project-custom-fields",
    tag="Project Custom Fields",
    max_active=20,
)

timesheet_router = make_custom_fields_router(
    entity_type="timesheet",
    prefix="/timesheet-custom-fields",
    tag="Timesheet Custom Fields",
    max_active=20,
)

timesheet_entry_router = make_custom_fields_router(
    entity_type="timesheet_entry",
    prefix="/timesheet-entry-custom-fields",
    tag="Timesheet Entry Custom Fields",
    max_active=20,
)
