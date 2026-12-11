from app.routers.custom_fields_factory import make_custom_fields_router

router = make_custom_fields_router(
    entity_type="candidate",
    prefix="/candidate-custom-fields",
    tag="Candidate Custom Fields",
    max_active=20,
)
