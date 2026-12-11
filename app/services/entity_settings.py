"""Helpers to load and save custom-field definitions stored on EntitySettings."""
from typing import List
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.models.entity_settings import EntitySettings


def get_or_create_settings(db: Session, entity_type: str) -> EntitySettings:
    row = db.query(EntitySettings).filter(EntitySettings.entity_type == entity_type).first()
    if not row:
        row = EntitySettings(entity_type=entity_type, custom_field_definitions=[])
        db.add(row)
        db.commit()
        db.refresh(row)
    return row


def load_definitions(db: Session, entity_type: str) -> List[dict]:
    row = get_or_create_settings(db, entity_type)
    return list(row.custom_field_definitions or [])


def save_definitions(db: Session, entity_type: str, defs: List[dict]) -> None:
    row = get_or_create_settings(db, entity_type)
    row.custom_field_definitions = defs
    flag_modified(row, "custom_field_definitions")
    db.commit()
