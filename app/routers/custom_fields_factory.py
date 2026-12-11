"""Factory for entity-scoped custom-field routers.

Each entity type (lead, company_vendor, company_client, candidate, interview)
gets its own router with the same Jansankhya pattern: list / create / patch /
archive / unarchive. Admin-only.
"""
import uuid
from datetime import datetime, timezone
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, text
from sqlalchemy.orm import Session

from app.database import get_db
from app.auth.jwt import require_admin
from app.services.entity_settings import load_definitions, save_definitions
from app.schemas.custom_fields import (
    CustomFieldDefinition,
    CustomFieldDefinitionCreate,
    CustomFieldDefinitionUpdate,
    CustomFieldDefinitionListResponse,
    TYPES_WITH_OPTIONS,
)


# Maps custom-field entity_type → (table, column) where values live so we can
# count option usage before a destructive change.
_DATA_TABLE = {
    "lead": ("leads", "custom_fields"),
    "company_vendor": ("companies", "custom_fields"),
    "company_client": ("companies", "custom_fields"),
    "candidate": ("candidates", "custom_fields"),
    "interview": ("interviews", "custom_fields"),
    "task": ("tasks", "custom_fields"),
    "conversion": ("conversions", "custom_fields"),
    "leave_request_apply": ("leave_requests", "custom_fields"),
    "project": ("projects", "custom_fields"),
    "timesheet": ("timesheets", "custom_fields"),
    "timesheet_entry": ("timesheet_entries", "custom_fields"),
    "onboarding": ("onboardings", "custom_fields"),
    "onboarding_document": ("onboarding_documents", "custom_fields"),
    "onboarding_doc_template": ("onboarding_doc_templates", "custom_fields"),
    "lms_course": ("lms_courses", "custom_fields"),
    "lms_lesson": ("lms_lessons", "custom_fields"),
    "lms_enrollment": ("lms_enrollments", "custom_fields"),
}


class ReorderRequest(BaseModel):
    """Ordered list of definition ids — order in this list becomes the new `order`."""
    ids: List[str]


class OptionUsage(BaseModel):
    option: str
    count: int


def make_custom_fields_router(
    *,
    entity_type: str,
    prefix: str,
    tag: str,
    max_active: int,
) -> APIRouter:
    router = APIRouter(prefix=prefix, tags=[tag])

    @router.get("", response_model=CustomFieldDefinitionListResponse)
    def list_definitions(db: Session = Depends(get_db), _: dict = Depends(require_admin)):
        defs = load_definitions(db, entity_type)
        active = [d for d in defs if not d.get("archived")]
        return CustomFieldDefinitionListResponse(
            definitions=[CustomFieldDefinition(**d) for d in defs],
            active_count=len(active),
            max_active=max_active,
        )

    @router.post("", response_model=CustomFieldDefinition)
    def create_definition(
        data: CustomFieldDefinitionCreate,
        db: Session = Depends(get_db),
        _: dict = Depends(require_admin),
    ):
        defs = load_definitions(db, entity_type)
        active = [d for d in defs if not d.get("archived")]
        if len(active) >= max_active:
            raise HTTPException(
                status_code=400,
                detail=f"Maximum of {max_active} active custom fields. Archive one first.",
            )
        if any(d["key"] == data.key for d in defs):
            raise HTTPException(status_code=400, detail=f"A field with key '{data.key}' already exists")
        if data.type in TYPES_WITH_OPTIONS:
            if not data.options:
                raise HTTPException(status_code=400, detail=f"Type '{data.type}' requires non-empty options")
        elif data.options:
            raise HTTPException(status_code=400, detail=f"Type '{data.type}' does not accept options")

        order = data.order if data.order is not None else len(active)
        new_def = {
            "id": str(uuid.uuid4()),
            "key": data.key,
            "label": data.label,
            "type": data.type,
            "options": data.options,
            "config": data.config or {},
            "required": data.required,
            "order": order,
            "archived": False,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        defs.append(new_def)
        save_definitions(db, entity_type, defs)
        return CustomFieldDefinition(**new_def)

    @router.patch("/{field_id}", response_model=CustomFieldDefinition)
    def update_definition(
        field_id: str,
        data: CustomFieldDefinitionUpdate,
        db: Session = Depends(get_db),
        _: dict = Depends(require_admin),
    ):
        defs = load_definitions(db, entity_type)
        target = next((d for d in defs if d["id"] == field_id), None)
        if not target:
            raise HTTPException(status_code=404, detail="Field not found")
        if target.get("archived"):
            raise HTTPException(status_code=400, detail="Cannot edit an archived field; unarchive first")

        if data.label is not None:
            target["label"] = data.label
        if data.required is not None:
            target["required"] = data.required
        if data.order is not None:
            target["order"] = data.order
        if data.config is not None:
            target["config"] = data.config
        if data.options is not None:
            if target["type"] not in TYPES_WITH_OPTIONS:
                raise HTTPException(status_code=400, detail=f"Type '{target['type']}' does not accept options")
            if not data.options:
                raise HTTPException(status_code=400, detail="Options cannot be empty for this field type")
            target["options"] = data.options

        save_definitions(db, entity_type, defs)
        return CustomFieldDefinition(**target)

    @router.post("/{field_id}/archive", response_model=CustomFieldDefinition)
    def archive_definition(
        field_id: str,
        db: Session = Depends(get_db),
        _: dict = Depends(require_admin),
    ):
        defs = load_definitions(db, entity_type)
        target = next((d for d in defs if d["id"] == field_id), None)
        if not target:
            raise HTTPException(status_code=404, detail="Field not found")
        target["archived"] = True
        save_definitions(db, entity_type, defs)
        return CustomFieldDefinition(**target)

    @router.post("/reorder", response_model=CustomFieldDefinitionListResponse)
    def reorder(
        body: ReorderRequest,
        db: Session = Depends(get_db),
        _: dict = Depends(require_admin),
    ):
        defs = load_definitions(db, entity_type)
        by_id = {d["id"]: d for d in defs}
        unknown = [i for i in body.ids if i not in by_id]
        if unknown:
            raise HTTPException(status_code=400, detail=f"Unknown ids: {unknown}")
        # Apply order in the given sequence; archived defs keep their relative position
        # at the end (and get bumped past the active block).
        active_in_order = [by_id[i] for i in body.ids if not by_id[i].get("archived")]
        for idx, d in enumerate(active_in_order):
            d["order"] = idx
        archived = [d for d in defs if d.get("archived")]
        for idx, d in enumerate(archived):
            d["order"] = len(active_in_order) + idx
        save_definitions(db, entity_type, defs)
        out = sorted(defs, key=lambda d: d["order"])
        active_count = sum(1 for d in out if not d.get("archived"))
        return CustomFieldDefinitionListResponse(
            definitions=[CustomFieldDefinition(**d) for d in out],
            active_count=active_count,
            max_active=max_active,
        )

    @router.get("/{field_id}/option-usage", response_model=List[OptionUsage])
    def option_usage(
        field_id: str,
        db: Session = Depends(get_db),
        _: dict = Depends(require_admin),
    ):
        """How many rows currently hold each select-option value for this field.

        Used by the frontend to warn before an admin removes/renames an option
        that's actively in use. Only meaningful for select / multi_select types.
        """
        defs = load_definitions(db, entity_type)
        target = next((d for d in defs if d["id"] == field_id), None)
        if not target:
            raise HTTPException(status_code=404, detail="Field not found")
        if target["type"] not in TYPES_WITH_OPTIONS:
            return []
        table_col = _DATA_TABLE.get(entity_type)
        if not table_col:
            return []
        table, col = table_col
        # For single_select: jsonb ->> def_id is the string. For multi_select: jsonb -> def_id is a JSON array.
        if target["type"] == "single_select":
            stmt = text(
                f"SELECT {col}->>:fid AS v, COUNT(*) AS c FROM {table} "
                f"WHERE {col} ? :fid GROUP BY v"
            )
        else:
            # Unnest the array of strings.
            stmt = text(
                f"SELECT v::text AS v, COUNT(*) AS c FROM {table}, "
                f"jsonb_array_elements_text({col}->:fid) AS v "
                f"WHERE {col} ? :fid GROUP BY v"
            )
        rows = db.execute(stmt, {"fid": field_id}).all()
        return [OptionUsage(option=r[0], count=int(r[1])) for r in rows if r[0] is not None]

    @router.post("/{field_id}/unarchive", response_model=CustomFieldDefinition)
    def unarchive_definition(
        field_id: str,
        db: Session = Depends(get_db),
        _: dict = Depends(require_admin),
    ):
        defs = load_definitions(db, entity_type)
        active = [d for d in defs if not d.get("archived")]
        if len(active) >= max_active:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot unarchive — already at the {max_active} active limit",
            )
        target = next((d for d in defs if d["id"] == field_id), None)
        if not target:
            raise HTTPException(status_code=404, detail="Field not found")
        target["archived"] = False
        save_definitions(db, entity_type, defs)
        return CustomFieldDefinition(**target)

    return router
