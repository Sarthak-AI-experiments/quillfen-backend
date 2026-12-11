from app.routers.custom_fields_factory import make_custom_fields_router

router = make_custom_fields_router(
    entity_type="company_vendor",
    prefix="/company-vendor-custom-fields",
    tag="Company Vendor Custom Fields",
    max_active=10,
)
