"""Recruitment reporting endpoints: per-requirement, per-client, team.

Each lens has a JSON endpoint (rows for the dashboard) and an .xlsx endpoint
(download). Gated by reports:view; team scope is applied inside the service
via the caller's jds:view scope.
"""
from datetime import datetime
from io import BytesIO
from typing import Optional

from fastapi import APIRouter, Depends, Query, HTTPException
from fastapi.responses import Response
from openpyxl import Workbook
from openpyxl.styles import Font
from sqlalchemy.orm import Session

from app.database import get_db
from app.auth.permissions import require
from app.services import recruitment_reports as svc

router = APIRouter(prefix="/reports/recruitment", tags=["Recruitment Reports"])


def _date_args(
    from_: Optional[datetime] = Query(default=None, alias="from"),
    to: Optional[datetime] = None,
) -> tuple[Optional[datetime], Optional[datetime]]:
    return from_, to


def _rows_for(lens: str, db: Session, user_id: str, rng, by: str) -> list[dict]:
    if lens == "requirements":
        return svc.per_requirement(db, from_=rng[0], to=rng[1], user_id=user_id)
    if lens == "clients":
        return svc.per_client(db, from_=rng[0], to=rng[1], user_id=user_id)
    if lens == "team":
        return svc.team_performance(db, from_=rng[0], to=rng[1], user_id=user_id, by=by)
    raise HTTPException(status_code=404, detail="Unknown report lens")


@router.get("/{lens}")
def report(
    lens: str,
    by: str = Query("recruiter"),
    rng: tuple = Depends(_date_args),
    db: Session = Depends(get_db),
    current: dict = Depends(require("reports", "view")),
):
    return {"rows": _rows_for(lens, db, current["id"], rng, by)}


@router.get("/{lens}.xlsx")
def report_xlsx(
    lens: str,
    by: str = Query("recruiter"),
    rng: tuple = Depends(_date_args),
    db: Session = Depends(get_db),
    current: dict = Depends(require("reports", "view")),
):
    rows = _rows_for(lens, db, current["id"], rng, by)
    wb = Workbook()
    ws = wb.active
    ws.title = lens[:31]
    if rows:
        headers = list(rows[0].keys())
        ws.append(headers)
        for cell in ws[1]:
            cell.font = Font(bold=True)
        for r in rows:
            ws.append([("" if r.get(h) is None else r.get(h)) for h in headers])
        for col in ws.columns:
            max_len = max((len(str(c.value or "")) for c in col), default=10)
            ws.column_dimensions[col[0].column_letter].width = min(60, max_len + 2)
    else:
        ws.append(["No data for the selected range"])
    buf = BytesIO()
    wb.save(buf)
    return Response(
        content=buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="recruitment-{lens}.xlsx"'},
    )
