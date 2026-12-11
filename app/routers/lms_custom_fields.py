"""LMS custom-field admin routers."""
from app.routers.custom_fields_factory import make_custom_fields_router

course_router = make_custom_fields_router(
    entity_type="lms_course",
    prefix="/lms-course-custom-fields",
    tag="LMS Course Custom Fields",
    max_active=20,
)

lesson_router = make_custom_fields_router(
    entity_type="lms_lesson",
    prefix="/lms-lesson-custom-fields",
    tag="LMS Lesson Custom Fields",
    max_active=20,
)

enrollment_router = make_custom_fields_router(
    entity_type="lms_enrollment",
    prefix="/lms-enrollment-custom-fields",
    tag="LMS Enrollment Custom Fields",
    max_active=20,
)
