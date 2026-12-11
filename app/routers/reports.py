from datetime import datetime
from typing import Optional
from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.database import get_db
from app.auth.jwt import get_current_user, require_non_candidate
from app.auth.permissions import require
from app.services import reports as reports_svc
from app.services import leave_reports as leave_reports_svc
from app.services.hygiene import compute_hygiene
from app.services.csv_export import to_csv

router = APIRouter(prefix="/reports", tags=["Reports"])


@router.get("/hygiene")
def hygiene_report(
    db: Session = Depends(get_db),
    _: dict = Depends(require("reports", "view")),
):
    """On-demand account/contact hygiene findings (missing data, 60+ untouched)."""
    return compute_hygiene(db)


def _date_args(
    from_: Optional[datetime] = Query(default=None, alias="from"),
    to: Optional[datetime] = None,
) -> tuple[Optional[datetime], Optional[datetime]]:
    return from_, to


def _csv_response(filename: str, body: str) -> Response:
    return Response(
        content=body,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/overview")
def overview(
    range_: tuple[Optional[datetime], Optional[datetime]] = Depends(_date_args),
    db: Session = Depends(get_db),
    _: dict = Depends(require("reports", "view")),
):
    return reports_svc.overview(db, from_=range_[0], to=range_[1])


@router.get("/funnel")
def funnel(
    owner_id: Optional[str] = Query(None),
    range_: tuple[Optional[datetime], Optional[datetime]] = Depends(_date_args),
    db: Session = Depends(get_db),
    _: dict = Depends(require("reports", "view")),
):
    return reports_svc.funnel(db, from_=range_[0], to=range_[1], owner_id=owner_id)


@router.get("/funnel.csv")
def funnel_csv(
    owner_id: Optional[str] = Query(None),
    range_: tuple[Optional[datetime], Optional[datetime]] = Depends(_date_args),
    db: Session = Depends(get_db),
    _: dict = Depends(require("reports", "view")),
):
    data = reports_svc.funnel(db, from_=range_[0], to=range_[1], owner_id=owner_id)
    rows = [(status, n) for status, n in data["counts"].items()]
    body = to_csv(("status", "count"), rows)
    return _csv_response("funnel.csv", body)


@router.get("/conversions")
def conversions_over_time(
    bucket: str = Query("day"),
    owner_id: Optional[str] = Query(None),
    range_: tuple[Optional[datetime], Optional[datetime]] = Depends(_date_args),
    db: Session = Depends(get_db),
    _: dict = Depends(require("reports", "view")),
):
    return reports_svc.conversions_over_time(
        db, from_=range_[0], to=range_[1], bucket=bucket, owner_id=owner_id,
    )


@router.get("/conversions.csv")
def conversions_csv(
    bucket: str = Query("day"),
    owner_id: Optional[str] = Query(None),
    range_: tuple[Optional[datetime], Optional[datetime]] = Depends(_date_args),
    db: Session = Depends(get_db),
    _: dict = Depends(require("reports", "view")),
):
    data = reports_svc.conversions_over_time(
        db, from_=range_[0], to=range_[1], bucket=bucket, owner_id=owner_id,
    )
    rows = [
        (r["bucket"], r["state"], r["currency"], r["count"], r["total_value"])
        for r in data["rows"]
    ]
    body = to_csv(("bucket", "state", "currency", "count", "total_value"), rows)
    return _csv_response("conversions.csv", body)


@router.get("/cadence-performance")
def cadence_performance(
    range_: tuple[Optional[datetime], Optional[datetime]] = Depends(_date_args),
    db: Session = Depends(get_db),
    _: dict = Depends(require("reports", "view")),
):
    return reports_svc.cadence_performance(db, from_=range_[0], to=range_[1])


@router.get("/cadence-performance.csv")
def cadence_performance_csv(
    range_: tuple[Optional[datetime], Optional[datetime]] = Depends(_date_args),
    db: Session = Depends(get_db),
    _: dict = Depends(require("reports", "view")),
):
    data = reports_svc.cadence_performance(db, from_=range_[0], to=range_[1])
    rows = []
    for r in data["rows"]:
        win_value_str = "; ".join(f"{c}:{v:.2f}" for c, v in (r.get("win_value_by_currency") or {}).items())
        rows.append((
            r["name"], r["status"], r["enrollments"], r["emails_sent"],
            r["replies"], f'{r["reply_rate"]:.4f}',
            r["wins"], f'{r["win_rate"]:.4f}', win_value_str,
        ))
    body = to_csv(
        ("cadence", "status", "enrollments", "emails_sent",
         "replies", "reply_rate", "wins", "win_rate", "win_value_by_currency"),
        rows,
    )
    return _csv_response("cadence-performance.csv", body)


@router.get("/owner-leaderboard")
def owner_leaderboard(
    range_: tuple[Optional[datetime], Optional[datetime]] = Depends(_date_args),
    db: Session = Depends(get_db),
    _: dict = Depends(require("reports", "view")),
):
    return reports_svc.owner_leaderboard(db, from_=range_[0], to=range_[1])


@router.get("/owner-leaderboard.csv")
def owner_leaderboard_csv(
    range_: tuple[Optional[datetime], Optional[datetime]] = Depends(_date_args),
    db: Session = Depends(get_db),
    _: dict = Depends(require("reports", "view")),
):
    data = reports_svc.owner_leaderboard(db, from_=range_[0], to=range_[1])
    rows = []
    for r in data["rows"]:
        win_value_str = "; ".join(f"{c}:{v:.2f}" for c, v in (r.get("win_value_by_currency") or {}).items())
        rows.append((r["name"], r.get("email") or "", r["leads"], r["wins"], win_value_str))
    body = to_csv(
        ("owner", "email", "leads", "wins", "win_value_by_currency"),
        rows,
    )
    return _csv_response("owner-leaderboard.csv", body)


@router.get("/leave-summary")
def leave_summary(
    month: str = Query(..., description="Month to report on, formatted YYYY-MM"),
    user_ids: Optional[str] = Query(
        None,
        description="Comma-separated list of user ids to include. "
                    "Omit to report on every user with leaves in the month.",
    ),
    db: Session = Depends(get_db),
    _: dict = Depends(require("reports", "view")),
):
    """Per-user × per-type × per-status leave days for one calendar month.

    Powers the in-app payroll report and the CSV export. Days are clipped to
    the month window so a leave that straddles months only contributes its
    in-window portion.
    """
    try:
        rng = leave_reports_svc.MonthRange.from_string(month)
    except ValueError as e:
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail=str(e))
    ids = [u.strip() for u in user_ids.split(",")] if user_ids else None
    return leave_reports_svc.leave_summary(db, month=rng, user_ids=ids)


@router.get("/leave-summary.csv")
def leave_summary_csv(
    month: str = Query(..., description="Month to report on, formatted YYYY-MM"),
    user_ids: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    _: dict = Depends(require("reports", "view")),
):
    try:
        rng = leave_reports_svc.MonthRange.from_string(month)
    except ValueError as e:
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail=str(e))
    ids = [u.strip() for u in user_ids.split(",")] if user_ids else None
    summary = leave_reports_svc.leave_summary(db, month=rng, user_ids=ids)
    body = to_csv(
        leave_reports_svc.LEAVE_SUMMARY_CSV_HEADERS,
        leave_reports_svc.leave_summary_csv_rows(summary),
    )
    return _csv_response(f"leave-summary-{summary['month_iso']}.csv", body)


@router.get("/activity")
def activity(
    range_: tuple[Optional[datetime], Optional[datetime]] = Depends(_date_args),
    db: Session = Depends(get_db),
    _: dict = Depends(require("reports", "view")),
):
    return reports_svc.activity_volume(db, from_=range_[0], to=range_[1])
