"""Admin → API keys for the partner API (/api/v1). Administrators only.

The key is returned once, on creation; the list shows a prefix and when it
was last used. Revoking is immediate — the partner's next call gets 401.
"""
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth.api_keys import make_api_key
from app.auth.jwt import get_current_user
from app.auth.permissions import is_admin_profile
from app.database import get_db
from app.models.api_key import SCOPES, ApiKey
from app.models.user import User

router = APIRouter(prefix="/api-keys", tags=["API keys"])


def _admin(current: dict = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    if not is_admin_profile(db, current["id"]):
        raise HTTPException(403, "Administrators only")
    return current


class KeyIn(BaseModel):
    name: str = Field(..., min_length=2, max_length=80)
    scopes: list[str] = Field(default_factory=lambda: list(SCOPES))
    expires_days: Optional[int] = Field(None, ge=1, le=3650)


class KeyOut(BaseModel):
    id: str
    name: str
    key_prefix: str
    scopes: list[str]
    created_by_name: Optional[str]
    created_at: datetime
    last_used_at: Optional[datetime]
    expires_at: Optional[datetime]
    revoked_at: Optional[datetime]


class KeyCreated(KeyOut):
    key: str = Field(..., description="Shown once. Store it in the partner's secret manager.")


def _out(db: Session, rows: list[ApiKey]) -> list[KeyOut]:
    by = {r.created_by_id for r in rows if r.created_by_id}
    names = {u.id: u.name for u in db.query(User).filter(User.id.in_(by)).all()} if by else {}
    return [KeyOut(id=r.id, name=r.name, key_prefix=r.key_prefix, scopes=list(r.scopes or []),
                   created_by_name=names.get(r.created_by_id), created_at=r.created_at,
                   last_used_at=r.last_used_at, expires_at=r.expires_at, revoked_at=r.revoked_at) for r in rows]


@router.get("", response_model=list[KeyOut])
def list_keys(current: dict = Depends(_admin), db: Session = Depends(get_db)):
    return _out(db, db.query(ApiKey).order_by(ApiKey.created_at.desc()).all())


@router.post("", response_model=KeyCreated, status_code=201)
def create_key(body: KeyIn, current: dict = Depends(_admin), db: Session = Depends(get_db)):
    bad = [s for s in body.scopes if s not in SCOPES]
    if bad or not body.scopes:
        raise HTTPException(400, f"Scopes must be some of {', '.join(SCOPES)}")
    raw, h, prefix = make_api_key()
    row = ApiKey(name=body.name.strip(), key_prefix=prefix, key_hash=h, scopes=sorted(set(body.scopes)),
                 created_by_id=current["id"],
                 expires_at=(datetime.now(timezone.utc) + timedelta(days=body.expires_days)) if body.expires_days else None)
    db.add(row)
    db.commit()
    db.refresh(row)
    return KeyCreated(**_out(db, [row])[0].model_dump(), key=raw)


@router.post("/{key_id}/revoke", response_model=KeyOut)
def revoke_key(key_id: str, current: dict = Depends(_admin), db: Session = Depends(get_db)):
    row = db.get(ApiKey, key_id)
    if not row:
        raise HTTPException(404, "Key not found")
    if not row.revoked_at:
        row.revoked_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(row)
    return _out(db, [row])[0]
