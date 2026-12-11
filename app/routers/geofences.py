"""Geofences — registered areas for geofenced attendance (brief §4.1, §5.1, §5.5):
drawn polygons, or circles (the original shape, still supported).

GET /geofences/mine is the employee's own list (GF-09). Everything else is
admin: fences are org configuration, like users and permission sets.
"""
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.auth.jwt import require_admin, require_non_candidate
from app.database import get_db
from app.models.company import Company
from app.models.geofence import GEOFENCE_KINDS, Geofence, PresenceDay, PresenceEvent
from app.models.user import User
from app.services.presence import (
    DEFAULT_RADIUS_M, applicable_fences, fence_out, locate_in_fence, polygon_enclosing_circle,
    validate_fence, validate_polygon, validate_timezone,
)

router = APIRouter(prefix="/geofences", tags=["Geofences"])


@router.get("/mine")
def my_fences(
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    """GF-09: the caller's assigned office, then client sites of their active
    deployments — never the org list, at most 20, most relevant first. An
    empty list is a configuration state, not an error."""
    return [fence_out(f, rel) for f, rel in applicable_fences(db, current["id"])]


def _admin_out(db: Session, f: Geofence, counts: Optional[dict] = None) -> dict:
    counts = counts or {}
    client = db.query(Company.name).filter(Company.id == f.client_id).scalar() if f.client_id else None
    d = fence_out(f)
    d.update({
        "address": f.address,
        "client_id": f.client_id,
        "client_name": client,
        "active": f.active,
        "created_by": f.created_by,
        "created_at": f.created_at.isoformat() if f.created_at else None,
        "updated_at": f.updated_at.isoformat() if f.updated_at else None,
        "assigned_count": counts.get("assigned", {}).get(f.id, 0),
        "event_count": counts.get("events", {}).get(f.id, 0),
    })
    d["has_history"] = d["event_count"] > 0 or counts.get("days", {}).get(f.id, 0) > 0
    return d


def _counts(db: Session) -> dict:
    return {
        "assigned": dict(db.query(User.office_geofence_id, func.count(User.id))
                         .filter(User.office_geofence_id.isnot(None), User.active.is_(True))
                         .group_by(User.office_geofence_id).all()),
        "events": dict(db.query(PresenceEvent.geofence_id, func.count(PresenceEvent.id))
                       .group_by(PresenceEvent.geofence_id).all()),
        "days": dict(db.query(PresenceDay.geofence_id, func.count(PresenceDay.day))
                     .group_by(PresenceDay.geofence_id).all()),
    }


@router.get("")
def list_geofences(
    include_inactive: bool = True,
    db: Session = Depends(get_db),
    _: dict = Depends(require_admin),
):
    q = db.query(Geofence)
    if not include_inactive:
        q = q.filter(Geofence.active.is_(True))
    counts = _counts(db)
    return [_admin_out(db, f, counts) for f in q.order_by(Geofence.active.desc(), Geofence.kind, Geofence.name).all()]


@router.get("/options")
def admin_options(
    db: Session = Depends(get_db),
    _: dict = Depends(require_admin),
):
    """Pickers for the admin form: client companies and active people (with
    their current office fence, so the assignee picker shows moves)."""
    clients = (
        db.query(Company.id, Company.name)
        .filter(Company.company_type == "client", Company.deleted_at.is_(None))
        .order_by(Company.name).all()
    )
    users = (
        db.query(User.id, User.name, User.email, User.office_geofence_id)
        .filter(User.active.is_(True)).order_by(User.name).all()
    )
    return {
        "clients": [{"id": c.id, "name": c.name} for c in clients],
        "users": [{"id": u.id, "name": u.name, "email": u.email, "office_geofence_id": u.office_geofence_id}
                  for u in users],
    }


GEOMETRY_TYPES = ("circle", "polygon")


class GeofenceIn(BaseModel):
    name: str
    kind: str = "office"
    # polygon (drawn area) is the primary way to register a fence; circle is
    # kept for existing fences. For a polygon, latitude/longitude/radius_m are
    # derived (its enclosing circle) and any values sent are ignored.
    geometry_type: str = "circle"
    polygon: Optional[list] = None          # [[lng, lat], …]
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    radius_m: int = DEFAULT_RADIUS_M
    address: Optional[str] = None
    timezone: str = "Asia/Kolkata"
    client_id: Optional[str] = None
    active: bool = True


class GeofencePatch(BaseModel):
    name: Optional[str] = None
    kind: Optional[str] = None
    geometry_type: Optional[str] = None
    polygon: Optional[list] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    radius_m: Optional[int] = None
    address: Optional[str] = None
    timezone: Optional[str] = None
    client_id: Optional[str] = None
    active: Optional[bool] = None


def _check(db: Session, *, name, kind, tz, client_id, geometry_type, polygon, lat, lng, radius):
    """Raise 400 with every problem at once. Returns (warnings, geometry)
    where geometry = {latitude, longitude, radius_m, polygon} to store."""
    errors: list[str] = []
    warnings: list[str] = []
    geometry: dict = {}
    if geometry_type not in GEOMETRY_TYPES:
        errors.append("geometry_type must be circle or polygon.")
    elif geometry_type == "polygon":
        perr, pwarn, cleaned = validate_polygon(polygon)
        errors += perr
        warnings += pwarn
        if not perr:
            clat, clng, cr = polygon_enclosing_circle(cleaned)
            geometry = {"latitude": clat, "longitude": clng, "radius_m": cr, "polygon": cleaned}
    else:
        cerr, cwarn = validate_fence(lat, lng, radius)
        errors += cerr
        warnings += cwarn
        if not cerr:
            geometry = {"latitude": float(lat), "longitude": float(lng), "radius_m": int(radius), "polygon": None}
    if not (name or "").strip():
        errors.append("Name is required.")
    if kind not in GEOFENCE_KINDS:
        errors.append("Kind must be office or client_site.")
    if not validate_timezone(tz):
        errors.append(f"Unknown timezone '{tz}' — use an IANA name such as Asia/Kolkata.")
    if kind == "client_site":
        if not client_id:
            errors.append("A client site needs its client.")
        elif not db.query(Company.id).filter(Company.id == client_id, Company.deleted_at.is_(None)).first():
            errors.append("Client not found.")
    if errors:
        raise HTTPException(status_code=400, detail=" ".join(errors))
    return warnings, geometry


def _round6(v: float) -> Decimal:
    # 6 dp ≈ 0.11 m — more is false precision (brief §4.1).
    return Decimal(str(round(float(v), 6)))


def _apply_geometry(f: Geofence, geometry_type: str, g: dict) -> None:
    f.geometry_type = geometry_type
    f.latitude = _round6(g["latitude"])
    f.longitude = _round6(g["longitude"])
    f.radius_m = g["radius_m"]
    f.polygon = g["polygon"]


@router.post("")
def create_geofence(
    data: GeofenceIn,
    db: Session = Depends(get_db),
    current: dict = Depends(require_admin),
):
    warnings, geometry = _check(
        db, name=data.name, kind=data.kind, tz=data.timezone, client_id=data.client_id,
        geometry_type=data.geometry_type, polygon=data.polygon,
        lat=data.latitude, lng=data.longitude, radius=data.radius_m,
    )
    f = Geofence(
        name=data.name.strip(), kind=data.kind,
        address=(data.address or "").strip() or None,
        timezone=data.timezone,
        client_id=data.client_id if data.kind == "client_site" else None,
        active=data.active, created_by=current["id"],
    )
    _apply_geometry(f, data.geometry_type, geometry)
    db.add(f)
    db.commit()
    db.refresh(f)
    out = _admin_out(db, f, _counts(db))
    out["warnings"] = warnings
    return out


@router.patch("/{geofence_id}")
def update_geofence(
    geofence_id: str,
    data: GeofencePatch,
    db: Session = Depends(get_db),
    _: dict = Depends(require_admin),
):
    f = db.query(Geofence).filter(Geofence.id == geofence_id).first()
    if not f:
        raise HTTPException(status_code=404, detail="Geofence not found")
    patch = data.model_dump(exclude_unset=True)
    kind = patch.get("kind", f.kind)
    client_id = patch["client_id"] if "client_id" in patch else f.client_id
    geometry_type = patch.get("geometry_type") or f.geometry_type or "circle"
    warnings, geometry = _check(
        db, name=patch.get("name", f.name), kind=kind, tz=patch.get("timezone", f.timezone),
        client_id=client_id, geometry_type=geometry_type,
        polygon=patch["polygon"] if "polygon" in patch else f.polygon,
        lat=patch.get("latitude", f.latitude), lng=patch.get("longitude", f.longitude),
        radius=patch.get("radius_m", f.radius_m),
    )
    for k, v in patch.items():
        if k in ("latitude", "longitude", "radius_m", "polygon", "geometry_type"):
            continue  # geometry is applied as a whole below
        if k == "name":
            v = v.strip()
        elif k == "address":
            v = (v or "").strip() or None
        setattr(f, k, v)
    _apply_geometry(f, geometry_type, geometry)
    if kind != "client_site":
        f.client_id = None
    db.commit()
    db.refresh(f)
    out = _admin_out(db, f, _counts(db))
    out["warnings"] = warnings
    return out


class LocationIn(BaseModel):
    latitude: float
    longitude: float
    geofence_id: Optional[str] = None


@router.post("/check-location")
def check_location(
    data: LocationIn,
    db: Session = Depends(get_db),
    current: dict = Depends(require_non_candidate),
):
    """Is this point inside the caller's own fences (circle or drawn polygon)?
    The same test a device runs before reporting a crossing. The location is
    evaluated and discarded — never stored (GF-15)."""
    errors, _ = validate_fence(data.latitude, data.longitude, DEFAULT_RADIUS_M)
    if errors:
        raise HTTPException(status_code=400, detail=" ".join(errors))
    fences = [f for f, _ in applicable_fences(db, current["id"])]
    if data.geofence_id:
        fences = [f for f in fences if f.id == data.geofence_id]
        if not fences:
            raise HTTPException(status_code=404, detail="Geofence not found among your fences")
    results = []
    for f in fences:
        r = locate_in_fence(f, data.latitude, data.longitude)
        results.append({"geofence_id": f.id, "name": f.name, "geometry_type": f.geometry_type or "circle", **r})
    return {
        "latitude": data.latitude, "longitude": data.longitude,
        "inside_any": any(r["inside"] for r in results),
        "results": results,
    }


@router.delete("/{geofence_id}")
def delete_geofence(
    geofence_id: str,
    db: Session = Depends(get_db),
    _: dict = Depends(require_admin),
):
    """T-23: a fence with history is never hard-deleted — crossings reference
    it and the attendance evidence must stay explainable. It is soft-retired
    (active=false) instead. A fence nobody ever crossed (a typo) is removed."""
    f = db.query(Geofence).filter(Geofence.id == geofence_id).first()
    if not f:
        raise HTTPException(status_code=404, detail="Geofence not found")
    has_history = (
        db.query(PresenceEvent.id).filter(PresenceEvent.geofence_id == f.id).first() is not None
        or db.query(PresenceDay.day).filter(PresenceDay.geofence_id == f.id).first() is not None
    )
    if has_history:
        f.active = False
        db.commit()
        return {"hard_deleted": False, "retired": True,
                "detail": "This fence has presence history, so it was retired (active=false) instead of deleted."}
    db.query(User).filter(User.office_geofence_id == f.id).update({User.office_geofence_id: None})
    db.delete(f)
    db.commit()
    return {"hard_deleted": True, "retired": False}


class AssigneesIn(BaseModel):
    user_ids: list[str]


@router.put("/{geofence_id}/assignees")
def set_assignees(
    geofence_id: str,
    data: AssigneesIn,
    db: Session = Depends(get_db),
    _: dict = Depends(require_admin),
):
    """GF-01: the people whose assigned office is this fence. Replaces the
    set; people removed from it simply have no office fence."""
    f = db.query(Geofence).filter(Geofence.id == geofence_id).first()
    if not f:
        raise HTTPException(status_code=404, detail="Geofence not found")
    if f.kind != "office":
        raise HTTPException(status_code=400, detail="Only office fences are assigned to people; client sites follow deployments.")
    wanted = set(data.user_ids)
    db.query(User).filter(User.office_geofence_id == f.id, ~User.id.in_(wanted or {""})).update(
        {User.office_geofence_id: None}, synchronize_session=False)
    if wanted:
        db.query(User).filter(User.id.in_(wanted)).update(
            {User.office_geofence_id: f.id}, synchronize_session=False)
    db.commit()
    return {"geofence_id": f.id, "assigned_count": len(wanted)}
