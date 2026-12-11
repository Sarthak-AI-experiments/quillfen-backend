"""AI month summaries for timesheets.

  GET  /timesheet-summaries?user_id=me&month=YYYY-MM   stored summary + whether it's current
  POST /timesheet-summaries                            generate / regenerate one month

Own prefix (not /timesheets/…) so nothing collides with GET /timesheets/{id}.

Access rides the `timesheets` module: reading needs view over the person
(own = yourself; team / department / all as the timesheet pages scope it);
generating needs edit over them — so a member summarises their own month and
only an authorised reviewer can (re)generate someone else's.
"""
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth.permissions import require
from app.database import get_db
from app.routers.work_reports import _covers
from app.services import timesheet_summaries as svc
from app.services.work_reports import ist_today, parse_month

router = APIRouter(prefix="/timesheet-summaries", tags=["Timesheet AI summaries"])


def _who(current: dict, user_id: Optional[str]) -> str:
    return current["id"] if not user_id or user_id == "me" else user_id


def _month(s: str) -> date:
    try:
        m = parse_month(s)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if m > ist_today():
        raise HTTPException(400, "That month hasn't started yet")
    return m


@router.get("")
def get_summary(month: str, user_id: Optional[str] = None,
                current: dict = Depends(require("timesheets", "view")), db: Session = Depends(get_db)):
    uid = _who(current, user_id)
    if not _covers(db, current, "view", uid, module="timesheets"):
        raise HTTPException(404, "Not found")
    out = svc.state(db, uid, _month(month))
    out["can_generate"] = _covers(db, current, "edit", uid, module="timesheets")
    return out


class GenerateIn(BaseModel):
    month: str
    user_id: Optional[str] = None
    force: bool = False


@router.post("")
def generate_summary(body: GenerateIn, current: dict = Depends(require("timesheets", "view")), db: Session = Depends(get_db)):
    uid = _who(current, body.user_id)
    if not _covers(db, current, "view", uid, module="timesheets"):
        raise HTTPException(404, "Not found")
    if not _covers(db, current, "edit", uid, module="timesheets"):
        raise HTTPException(403, "Only the employee or an authorised reviewer can generate this summary")
    try:
        out = svc.generate(db, uid, _month(body.month), current["id"], force=body.force)
    except svc.SummaryError as e:
        raise HTTPException(e.status, str(e))
    out["can_generate"] = True
    return out
