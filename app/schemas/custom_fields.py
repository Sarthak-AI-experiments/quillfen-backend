"""Custom field engine — extends the Jansankhya pattern to 12 types.

Three deferred to Phase 1.5: file, entity_ref, formula.

Storage:
- Definitions live as a JSONB array on `entity_settings.custom_field_definitions`
  (one row per entity_type).
- Values live on the entity row's `custom_fields` JSONB, keyed by definition `id` (uuid),
  so renames don't break data.

Invariants:
- `key` and `type` are immutable after create.
- Archive instead of delete.
- Max 20 active definitions per entity_type.
"""
from pydantic import BaseModel, Field, field_validator
from typing import Optional, List, Literal, Any, Dict
from datetime import datetime
import re


CustomFieldType = Literal[
    "text", "long_text", "number", "currency",
    "date", "datetime",
    "single_select", "multi_select", "checkbox",
    "url", "email", "phone", "user_ref",
]

VALID_TYPES = {
    "text", "long_text", "number", "currency",
    "date", "datetime",
    "single_select", "multi_select", "checkbox",
    "url", "email", "phone", "user_ref",
}
TYPES_WITH_OPTIONS = {"single_select", "multi_select"}
MAX_ACTIVE_DEFINITIONS = 20

_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_URL_RE = re.compile(r"^https?://", re.IGNORECASE)
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PHONE_RE = re.compile(r"^\+?[0-9\s\-().]{6,20}$")


class CustomFieldDefinitionCreate(BaseModel):
    key: str = Field(..., description="Immutable snake_case identifier")
    label: str
    type: CustomFieldType
    options: Optional[List[str]] = None
    config: Optional[Dict[str, Any]] = None  # currency code, min/max, etc.
    required: bool = False
    order: Optional[int] = None

    @field_validator("key")
    @classmethod
    def _key_format(cls, v: str) -> str:
        v = v.strip()
        if not _KEY_RE.match(v):
            raise ValueError("key must be snake_case, start with a letter, <=40 chars")
        return v

    @field_validator("label")
    @classmethod
    def _label(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("label is required")
        if len(v) > 80:
            raise ValueError("label must be <=80 chars")
        return v

    @field_validator("options")
    @classmethod
    def _options(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is None:
            return None
        cleaned = [o.strip() for o in v if o and o.strip()]
        if len(cleaned) != len(set(cleaned)):
            raise ValueError("options must be unique")
        return cleaned


class CustomFieldDefinitionUpdate(BaseModel):
    label: Optional[str] = None
    options: Optional[List[str]] = None
    config: Optional[Dict[str, Any]] = None
    required: Optional[bool] = None
    order: Optional[int] = None

    @field_validator("label")
    @classmethod
    def _label(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        v = v.strip()
        if not v:
            raise ValueError("label cannot be empty")
        if len(v) > 80:
            raise ValueError("label must be <=80 chars")
        return v

    @field_validator("options")
    @classmethod
    def _options(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is None:
            return None
        cleaned = [o.strip() for o in v if o and o.strip()]
        if len(cleaned) != len(set(cleaned)):
            raise ValueError("options must be unique")
        return cleaned


class CustomFieldDefinition(BaseModel):
    id: str
    key: str
    label: str
    type: CustomFieldType
    options: Optional[List[str]] = None
    config: Optional[Dict[str, Any]] = None
    required: bool = False
    order: int = 0
    archived: bool = False
    created_at: Optional[datetime] = None


class CustomFieldDefinitionListResponse(BaseModel):
    definitions: List[CustomFieldDefinition]
    active_count: int
    max_active: int = MAX_ACTIVE_DEFINITIONS


# ── value validation ────────────────────────────────────────────────────────


def validate_custom_field_value(definition: dict, value: Any) -> Any:
    """Coerce/validate a single value against its definition. Returns normalized value or None."""
    if value is None or value == "":
        return None

    ftype = definition.get("type")
    label = definition.get("label") or definition.get("key")

    if ftype == "text":
        if not isinstance(value, str):
            raise ValueError(f"{label}: expected text")
        v = value.strip()
        if len(v) > 500:
            raise ValueError(f"{label}: text too long (max 500 chars)")
        return v or None

    if ftype == "long_text":
        if not isinstance(value, str):
            raise ValueError(f"{label}: expected text")
        v = value.strip()
        if len(v) > 10000:
            raise ValueError(f"{label}: text too long (max 10000 chars)")
        return v or None

    if ftype == "number":
        if isinstance(value, bool):
            raise ValueError(f"{label}: expected a number")
        try:
            return float(value) if not isinstance(value, (int, float)) else value
        except (TypeError, ValueError):
            raise ValueError(f"{label}: expected a number")

    if ftype == "currency":
        if isinstance(value, bool):
            raise ValueError(f"{label}: expected a currency amount")
        try:
            return float(value)
        except (TypeError, ValueError):
            raise ValueError(f"{label}: expected a currency amount")

    if ftype == "checkbox":
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            lower = value.strip().lower()
            if lower in {"true", "yes", "1"}:
                return True
            if lower in {"false", "no", "0"}:
                return False
        raise ValueError(f"{label}: expected true/false")

    if ftype == "date":
        if not isinstance(value, str):
            raise ValueError(f"{label}: expected ISO date string")
        try:
            datetime.fromisoformat(value)
            return value
        except ValueError:
            raise ValueError(f"{label}: expected ISO date (YYYY-MM-DD)")

    if ftype == "datetime":
        if not isinstance(value, str):
            raise ValueError(f"{label}: expected ISO datetime string")
        try:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
            return value
        except ValueError:
            raise ValueError(f"{label}: expected ISO datetime")

    if ftype == "single_select":
        options = definition.get("options") or []
        if not isinstance(value, str):
            raise ValueError(f"{label}: expected a single option")
        if value not in options:
            raise ValueError(f"{label}: '{value}' is not one of {options}")
        return value

    if ftype == "multi_select":
        options = definition.get("options") or []
        if not isinstance(value, list):
            raise ValueError(f"{label}: expected a list of options")
        cleaned = [str(v).strip() for v in value if v is not None and str(v).strip()]
        for v in cleaned:
            if v not in options:
                raise ValueError(f"{label}: '{v}' is not one of {options}")
        seen = set()
        out = []
        for v in cleaned:
            if v not in seen:
                seen.add(v)
                out.append(v)
        return out or None

    if ftype == "url":
        if not isinstance(value, str):
            raise ValueError(f"{label}: expected a URL")
        v = value.strip()
        if not _URL_RE.match(v):
            raise ValueError(f"{label}: must start with http:// or https://")
        if len(v) > 2048:
            raise ValueError(f"{label}: URL too long")
        return v

    if ftype == "email":
        if not isinstance(value, str):
            raise ValueError(f"{label}: expected an email")
        v = value.strip().lower()
        if not _EMAIL_RE.match(v):
            raise ValueError(f"{label}: invalid email")
        return v

    if ftype == "phone":
        if not isinstance(value, str):
            raise ValueError(f"{label}: expected a phone number")
        v = value.strip()
        if not _PHONE_RE.match(v):
            raise ValueError(f"{label}: invalid phone number")
        return v

    if ftype == "user_ref":
        # Stored as user uuid string. Existence is checked by caller (needs DB).
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{label}: expected a user id")
        return value.strip()

    raise ValueError(f"{label}: unsupported type '{ftype}'")


def validate_custom_fields_payload(
    definitions: List[dict],
    payload: Optional[dict],
    *,
    enforce_required: bool = True,
) -> dict:
    """Validate a full custom_fields payload against active definitions.

    - Rejects unknown ids.
    - Coerces values via validate_custom_field_value.
    - Preserves archived-field values that the client passes back unchanged.
    """
    payload = payload or {}
    if not isinstance(payload, dict):
        raise ValueError("custom_fields must be an object")

    active = [d for d in definitions if not d.get("archived")]
    active_by_id = {d["id"]: d for d in active}
    archived_ids = {d["id"] for d in definitions if d.get("archived")}

    unknown = set(payload.keys()) - active_by_id.keys()
    truly_unknown = unknown - archived_ids
    if truly_unknown:
        raise ValueError(f"Unknown custom field ids: {sorted(truly_unknown)}")

    out: dict = {}
    for def_id, definition in active_by_id.items():
        if def_id not in payload:
            # Required check only if caller is doing a full validate (create)
            if enforce_required and definition.get("required"):
                raise ValueError(f"{definition.get('label')}: required")
            continue
        normalized = validate_custom_field_value(definition, payload[def_id])
        if normalized is None:
            if enforce_required and definition.get("required"):
                raise ValueError(f"{definition.get('label')}: required")
            continue
        out[def_id] = normalized

    # Preserve archived values
    for def_id in unknown & archived_ids:
        out[def_id] = payload[def_id]

    return out


def validate_partial_custom_fields(definitions: List[dict], patch: dict) -> dict:
    """Validate a partial patch (cell-edit case). Only validates keys present in patch.

    Required-ness is NOT enforced here — caller has done a full validate at create time.
    """
    if not isinstance(patch, dict):
        raise ValueError("custom_fields patch must be an object")

    by_id = {d["id"]: d for d in definitions}
    out: dict = {}
    for def_id, raw in patch.items():
        definition = by_id.get(def_id)
        if not definition:
            raise ValueError(f"Unknown custom field id: {def_id}")
        if definition.get("archived"):
            raise ValueError(f"Cannot write to archived field: {definition.get('label')}")
        normalized = validate_custom_field_value(definition, raw)
        out[def_id] = normalized  # may be None — caller decides whether to delete the key
    return out
