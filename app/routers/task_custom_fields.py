from app.routers.custom_fields_factory import make_custom_fields_router

router = make_custom_fields_router(
    entity_type="task",
    prefix="/task-custom-fields",
    tag="Task Custom Fields",
    max_active=20,
)
