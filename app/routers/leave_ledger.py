"""Leave ledger statements — balances as auditable events (Phase 2)."""
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.auth.permissions import require
from app.database import get_db
from app.services.leave_ledger import statement

router = APIRouter(prefix="/leave-ledger", tags=["Leave"])


@router.get("/me")
def my_statement(
    year: Optional[int] = None,
    leave_type_id: Optional[str] = None,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leaves", "view")),
):
    return statement(db, current["id"], year or date.today().year, leave_type_id)


@router.get("/{user_id}")
def user_statement(
    user_id: str,
    year: Optional[int] = None,
    leave_type_id: Optional[str] = None,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leaves", "view", min_scope="team")),
):
    if user_id == "me":
        user_id = current["id"]
    return statement(db, user_id, year or date.today().year, leave_type_id)
