"""Custom-field admin routers for Onboarding entities."""
from app.routers.custom_fields_factory import make_custom_fields_router

onboarding_router = make_custom_fields_router(
    entity_type="onboarding",
    prefix="/onboarding-custom-fields",
    tag="Onboarding Custom Fields",
    max_active=20,
)

document_router = make_custom_fields_router(
    entity_type="onboarding_document",
    prefix="/onboarding-document-custom-fields",
    tag="Onboarding Document Custom Fields",
    max_active=20,
)

template_router = make_custom_fields_router(
    entity_type="onboarding_doc_template",
    prefix="/onboarding-template-custom-fields",
    tag="Onboarding Template Custom Fields",
    max_active=20,
)
