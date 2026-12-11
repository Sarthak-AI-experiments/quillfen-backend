from app.routers.custom_fields_factory import make_custom_fields_router

router = make_custom_fields_router(
    entity_type="company_client",
    prefix="/company-client-custom-fields",
    tag="Company Client Custom Fields",
    max_active=10,
)
