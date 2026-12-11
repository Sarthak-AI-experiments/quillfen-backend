"""Sales admin & audit (M8): KPI targets, audit trail, bulk-export log,
automation catalogue, integration status.

- KPI targets: list + update (configurable; seeded in 0058). ADMIN/BD_HEAD only.
- Audit trail: query the existing `activities` log (who/when/before-after JSON)
  for any entity.
- Bulk export: log + serve a CSV for an entity; BD_HEAD/ADMIN only; every export
  written to `audit_exports`.
- Automation catalogue + integration status: read-only.
"""
from datetime import datetime, timezone
from typing import Optional, List, Any, Dict
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.auth.permissions import require
from app.models.kpi_target import KpiTarget
from app.models.activity import Activity
from app.models.audit_export import AuditExport
from app.models.user import User
from app.services.automation_catalogue import list_rules
from app.services.csv_export import to_csv

router = APIRouter(prefix="/sales-admin", tags=["Sales Admin"])


# ── KPI targets ───────────────────────────────────────────────────────────

class KpiTargetOut(BaseModel):
    id: str
    role_view: str
    metric: str
    target_low: Optional[float] = None
    target_high: Optional[float] = None
    unit: str
    period: str


class KpiTargetUpdate(BaseModel):
    target_low: Optional[float] = None
    target_high: Optional[float] = None


def _kpi_out(t: KpiTarget) -> KpiTargetOut:
    return KpiTargetOut(
        id=t.id, role_view=t.role_view, metric=t.metric,
        target_low=float(t.target_low) if t.target_low is not None else None,
        target_high=float(t.target_high) if t.target_high is not None else None,
        unit=t.unit, period=t.period,
    )


@router.get("/kpi-targets", response_model=List[KpiTargetOut])
def list_kpi_targets(
    db: Session = Depends(get_db),
    current: dict = Depends(require("kpi_targets", "view")),
):
    rows = db.query(KpiTarget).order_by(KpiTarget.role_view, KpiTarget.metric).all()
    return [_kpi_out(r) for r in rows]


@router.patch("/kpi-targets/{target_id}", response_model=KpiTargetOut)
def update_kpi_target(
    target_id: str,
    data: KpiTargetUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(require("kpi_targets", "edit", min_scope="all")),
):
    t = db.query(KpiTarget).filter(KpiTarget.id == target_id).first()
    if not t:
        raise HTTPException(status_code=404, detail="KPI target not found")
    for k, v in data.model_dump(exclude_unset=True).items():
        setattr(t, k, v)
    db.commit()
    db.refresh(t)
    return _kpi_out(t)


# ── Audit trail (reads the activities log) ──────────────────────────────────

class AuditEntry(BaseModel):
    id: str
    entity_type: str
    entity_id: str
    action: str
    actor_id: Optional[str] = None
    actor_name: Optional[str] = None
    payload: Optional[Dict[str, Any]] = None
    created_at: datetime


@router.get("/audit", response_model=List[AuditEntry])
def audit_trail(
    entity_type: Optional[str] = Query(None),
    entity_id: Optional[str] = Query(None),
    actor_id: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
    current: dict = Depends(require("audit", "view")),
):
    q = db.query(Activity)
    if entity_type:
        q = q.filter(Activity.entity_type == entity_type)
    if entity_id:
        q = q.filter(Activity.entity_id == entity_id)
    if actor_id:
        q = q.filter(Activity.actor_id == actor_id)
    rows = q.order_by(Activity.created_at.desc()).limit(limit).all()

    actor_ids = {r.actor_id for r in rows if r.actor_id}
    names = {}
    if actor_ids:
        names = {u.id: u.name for u in db.query(User.id, User.name).filter(User.id.in_(actor_ids)).all()}

    return [
        AuditEntry(
            id=r.id, entity_type=r.entity_type, entity_id=r.entity_id, action=r.action,
            actor_id=r.actor_id, actor_name=names.get(r.actor_id), payload=r.payload,
            created_at=r.created_at,
        ) for r in rows
    ]


# ── Bulk export (logged) ────────────────────────────────────────────────────

_EXPORTABLE = {
    "leads": ("app.models.lead", "Lead",
              ("id", "full_name", "primary_email", "primary_phone", "source",
               "state", "lead_score", "owner_id", "created_at")),
    "opportunities": ("app.models.conversion", "Opportunity",
                      ("id", "lead_id", "account_id", "state", "estimated_value",
                       "currency", "probability", "expected_close_date", "created_at")),
    "companies": ("app.models.company", "Company",
                  ("id", "name", "company_type", "industry", "segment",
                   "status", "owner_id", "created_at")),
}


@router.get("/export/{entity}")
def bulk_export(
    entity: str,
    db: Session = Depends(get_db),
    # Bulk export is BD_HEAD/ADMIN only (export action, all scope).
    current: dict = Depends(require("reports", "export", min_scope="all")),
):
    if entity not in _EXPORTABLE:
        raise HTTPException(status_code=400, detail=f"Not exportable: {entity}")
    module, cls_name, cols = _EXPORTABLE[entity]
    import importlib
    model = getattr(importlib.import_module(module), cls_name)

    q = db.query(model)
    if hasattr(model, "deleted_at"):
        q = q.filter(model.deleted_at.is_(None))
    rows = q.limit(50000).all()

    def fmt(v):
        if v is None:
            return ""
        if hasattr(v, "isoformat"):
            return v.isoformat()
        return str(v)

    data = [tuple(fmt(getattr(r, c, None)) for c in cols) for r in rows]
    body = to_csv(cols, data)

    # Log the export (M8: every export logged).
    db.add(AuditExport(user_id=current["id"], entity=entity, fmt="csv",
                       row_count=len(rows), filters=None))
    db.commit()

    return Response(
        content=body, media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{entity}.csv"'},
    )


@router.get("/export-log")
def export_log(
    limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
    current: dict = Depends(require("audit", "view")),
):
    rows = db.query(AuditExport).order_by(AuditExport.created_at.desc()).limit(limit).all()
    return [
        {"id": r.id, "user_id": r.user_id, "entity": r.entity, "fmt": r.fmt,
         "row_count": r.row_count, "created_at": r.created_at.isoformat()}
        for r in rows
    ]


# ── Automation catalogue (read-only) ─────────────────────────────────────────

@router.get("/automation-rules")
def automation_rules(
    current: dict = Depends(require("automation", "view")),
):
    return {"rules": list_rules()}

