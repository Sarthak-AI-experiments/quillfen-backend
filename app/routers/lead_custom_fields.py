"""Lead custom-field router (uses the shared factory)."""
from app.routers.custom_fields_factory import make_custom_fields_router

router = make_custom_fields_router(
    entity_type="lead",
    prefix="/lead-custom-fields",
    tag="Lead Custom Fields",
    max_active=20,
)
