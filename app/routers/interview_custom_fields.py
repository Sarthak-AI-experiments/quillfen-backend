from app.routers.custom_fields_factory import make_custom_fields_router

router = make_custom_fields_router(
    entity_type="interview",
    prefix="/interview-custom-fields",
    tag="Interview Custom Fields",
    max_active=20,
)
