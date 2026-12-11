"""Append-only activity log helper.

Routers call `log(db, ...)` after a successful mutation. Failures here do not
roll back the parent commit — but we keep this synchronous and lightweight.
"""
from typing import Optional, Any, Dict
from sqlalchemy.orm import Session

from app.models.activity import Activity


def log(
    db: Session,
    *,
    entity_type: str,
    entity_id: str,
    action: str,
    actor_id: Optional[str],
    payload: Optional[Dict[str, Any]] = None,
) -> None:
    db.add(Activity(
        entity_type=entity_type,
        entity_id=entity_id,
        action=action,
        actor_id=actor_id,
        payload=payload,
    ))
    db.commit()


def diff_payload(before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, Any]:
    """Return {field: {before, after}} for fields that actually changed."""
    out: Dict[str, Any] = {}
    for k in set(before) | set(after):
        b = before.get(k)
        a = after.get(k)
        if b != a:
            out[k] = {"before": b, "after": a}
    return out
