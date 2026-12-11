from datetime import date
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from typing import List, Optional

from app.database import get_db
from app.auth.jwt import get_current_user, require_admin, require_non_candidate
from app.auth.permissions import require, is_self_scoped
from app.models.user import User
from app.models.leave import LeaveBalance, LeaveType
from app.schemas.leave import LeaveBalanceOut, LeaveBalanceUpsert, CsvImportRequest, CsvImportResult, CSV_IMPORT_MAX_ROWS
from app.services.leave import get_or_create_balance, available_days


router = APIRouter(prefix="/leave-balances", tags=["Leave Balances"])


def _to_out(b: LeaveBalance) -> LeaveBalanceOut:
    return LeaveBalanceOut(
        id=b.id, user_id=b.user_id, leave_type_id=b.leave_type_id, year=b.year,
        entitled=b.entitled, used=b.used, pending=b.pending, carried_forward=b.carried_forward,
        available=available_days(b), notes=b.notes,
    )


@router.get("", response_model=List[LeaveBalanceOut])
def list_balances(
    user_id: Optional[str] = None,
    year: Optional[int] = None,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leaves", "view")),
):
    q = db.query(LeaveBalance)
    target_user = user_id
    if target_user == "me" or (target_user is None and is_self_scoped(db, current["id"], "leaves")):
        target_user = current["id"]
    if target_user:
        q = q.filter(LeaveBalance.user_id == target_user)
    if year:
        q = q.filter(LeaveBalance.year == year)
    return [_to_out(b) for b in q.all()]


@router.get("/me", response_model=List[LeaveBalanceOut])
def my_balances(
    year: Optional[int] = None,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leaves", "view")),
):
    """Auto-create a balance row for every active leave type for the current user × year."""
    yr = year or date.today().year
    types = db.query(LeaveType).filter(
        LeaveType.deleted_at.is_(None), LeaveType.active == True  # noqa: E712
    ).all()
    out: List[LeaveBalanceOut] = []
    for t in types:
        bal = get_or_create_balance(db, current["id"], t.id, yr)
        out.append(_to_out(bal))
    return out


@router.post("/upsert", response_model=LeaveBalanceOut)
def upsert_balance(data: LeaveBalanceUpsert, db: Session = Depends(get_db), _: dict = Depends(require("settings", "edit"))):
    from app.models.leave import LeaveType
    from app.services.leave_ledger import is_ledger_type, record_admin_adjustment, sync_entitled_from_ledger

    bal = get_or_create_balance(db, data.user_id, data.leave_type_id, data.year)
    lt = db.query(LeaveType).filter(LeaveType.id == data.leave_type_id).first()
    if lt and is_ledger_type(lt):
        # Ledger-authoritative type: a hand-set balance becomes an adjustment
        # event, so the statement stays honest and the engine can't drift.
        target = float(data.entitled if data.entitled is not None else bal.entitled or 0)
        target += float(data.carried_forward if data.carried_forward is not None else bal.carried_forward or 0)
        current_grant = float(bal.entitled or 0) + float(bal.carried_forward or 0)
        record_admin_adjustment(
            db, user_id=data.user_id, leave_type_id=data.leave_type_id,
            year=data.year, delta=target - current_grant, actor_id=None,
            note="Balance set by HR (upsert)")
        sync_entitled_from_ledger(db, bal)
    else:
        if data.entitled is not None:
            bal.entitled = data.entitled
        if data.carried_forward is not None:
            bal.carried_forward = data.carried_forward
    if data.notes is not None:
        bal.notes = data.notes
    db.commit()
    db.refresh(bal)
    return _to_out(bal)


@router.post("/import-csv", response_model=CsvImportResult)
def import_csv(body: CsvImportRequest, db: Session = Depends(get_db), _: dict = Depends(require("settings", "edit"))):
    """Bulk seed balances from CSV at go-live."""
    if len(body.rows) > CSV_IMPORT_MAX_ROWS:
        raise HTTPException(status_code=400, detail=f"CSV exceeds {CSV_IMPORT_MAX_ROWS} rows; split into batches.")
    imported = 0
    skipped = 0
    errors: List[str] = []
    for idx, row in enumerate(body.rows, start=1):
        u = db.query(User).filter(User.email == row.user_email).first()
        if not u:
            errors.append(f"row {idx}: user {row.user_email} not found")
            skipped += 1
            continue
        t = db.query(LeaveType).filter(LeaveType.code == row.leave_type_code, LeaveType.deleted_at.is_(None)).first()
        if not t:
            errors.append(f"row {idx}: leave type {row.leave_type_code} not found")
            skipped += 1
            continue
        bal = get_or_create_balance(db, u.id, t.id, row.year)
        from app.services.leave_ledger import is_ledger_type, record_admin_adjustment, sync_entitled_from_ledger
        if is_ledger_type(t):
            target = float(row.entitled or 0) + float(row.carried_forward or 0)
            current_grant = float(bal.entitled or 0) + float(bal.carried_forward or 0)
            record_admin_adjustment(
                db, user_id=u.id, leave_type_id=t.id, year=row.year,
                delta=target - current_grant, actor_id=None,
                note="Balance set by HR (CSV import)")
            sync_entitled_from_ledger(db, bal)
        else:
            bal.entitled = row.entitled
            bal.carried_forward = row.carried_forward
        imported += 1
    db.commit()
    return CsvImportResult(imported=imported, skipped=skipped, errors=errors)
