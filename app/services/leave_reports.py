"""Read-only aggregation queries powering the payroll-leaning leave reports.

Today's leave-related reports are scattered: the team_overview endpoint shows
approved-only attendance, leave_balances tells you what's left in the bucket,
and nothing tells you "for May 2026, exactly how many days did each employee
take per leave type per status" — which is what payroll needs to close a month.

This module produces that summary in one shape, used by both:
  - the in-app `/admin/reports/leaves` page (JSON)
  - the CSV export download
  - the monthly celery digest emailed to the payroll alias

Status breakdown matters because:
  - **Approved** Paid + Comp-Off days  → payable
  - **Approved** Unpaid days            → deductible (LOP)
  - **Pending** days                    → tell HR what's blocking finalisation
  - **Rejected** days                   → kept for audit; ignored by payroll math
  - **Cancelled / Withdrawn**           → excluded entirely
"""
from __future__ import annotations

import logging

import calendar
from dataclasses import dataclass
from datetime import date, datetime
from typing import Iterable

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session, aliased

from app.models.leave import LeaveRequest, LeaveType
from app.models.user import User

log = logging.getLogger(__name__)


# Statuses we care about for the report. cancelled/withdrawn are excluded
# entirely — they never contribute to a payroll calc and clutter the view.
REPORTED_STATUSES = ("pending", "approved", "rejected")

# How we classify each leave type for the payable/deductible math at the
# bottom of the report. Falls back to "informational" for anything else.
PAYABLE_KINDS = {"leave"}        # Paid Leave + custom paid types
WFH_KINDS = {"wfh"}              # No money implication; just presence reporting


@dataclass(frozen=True)
class MonthRange:
    """Inclusive date range covering one calendar month."""
    start: date
    end: date

    @classmethod
    def from_string(cls, ym: str) -> "MonthRange":
        """Parse 'YYYY-MM' (e.g. '2026-05') into a MonthRange."""
        try:
            year_s, month_s = ym.split("-")
            year, month = int(year_s), int(month_s)
        except (ValueError, AttributeError) as e:
            raise ValueError(f"month must be 'YYYY-MM', got {ym!r}") from e
        if month < 1 or month > 12:
            raise ValueError(f"month out of range: {ym!r}")
        last_day = calendar.monthrange(year, month)[1]
        return cls(start=date(year, month, 1), end=date(year, month, last_day))

    @property
    def label(self) -> str:
        return self.start.strftime("%B %Y")


def _days_in_window(
    leave_start: date,
    leave_end: date,
    half_day: bool,
    window: MonthRange,
) -> float:
    """Days a leave contributes to the requested month window.

    Handles the cross-month case (leave Apr 28 - May 3, asked about May → 3).
    Half-days are 0.5 only when the leave is a single day AND falls in the
    window; multi-day "half day" doesn't actually exist in the apply flow but
    we guard against it conservatively.
    """
    overlap_start = max(leave_start, window.start)
    overlap_end = min(leave_end, window.end)
    if overlap_end < overlap_start:
        return 0.0
    span = (overlap_end - overlap_start).days + 1
    if half_day and span == 1:
        return 0.5
    return float(span)


def _classify_kind(kind: str | None) -> str:
    """Bucket leave types into payroll-relevant categories."""
    if kind in PAYABLE_KINDS:
        return "payable"
    if kind in WFH_KINDS:
        return "informational"
    return "informational"


def _zero_status_counts() -> dict[str, float]:
    return {s: 0.0 for s in REPORTED_STATUSES}


def leave_summary(
    db: Session,
    *,
    month: MonthRange,
    user_ids: list[str] | None = None,
) -> dict:
    """Per-user × per-type × per-status leave days inside the given month.

    Returns a dict shaped:
      {
        "month": "May 2026",
        "month_iso": "2026-05",
        "rows": [
          {
            "user_id": "...",
            "name": "Nikita Sharma",
            "email": "...",
            "department": "Engineering",
            "by_type": {
              "Paid Leave":   { "code": "PAID", "kind": "leave",
                                "approved": 2.0, "pending": 1.0, "rejected": 0.5,
                                "classification": "payable" },
              ...
            },
            "totals": { "approved": 7.0, "pending": 1.0, "rejected": 0.5 },
            "payable_days": 2.0,
            "deductible_days": 0.0,
            "wfh_days": 4.0
          },
          ...
        ]
      }
    """
    # Pull every leave request that could conceivably touch this window.
    # We over-fetch slightly (full overlap inclusive) and clip per-row.
    q = (
        select(LeaveRequest, LeaveType, User)
        .join(LeaveType, LeaveType.id == LeaveRequest.leave_type_id)
        .join(User, User.id == LeaveRequest.user_id)
        .where(
            LeaveRequest.deleted_at.is_(None),
            LeaveRequest.status.in_(REPORTED_STATUSES),
            LeaveRequest.start_date <= month.end,
            LeaveRequest.end_date >= month.start,
        )
    )
    if user_ids:
        q = q.where(LeaveRequest.user_id.in_(user_ids))

    # rows: { user_id: { "user": User, "by_type": {type_id: {...}} } }
    rows: dict[str, dict] = {}

    for lr, lt, user in db.execute(q).all():
        days = _days_in_window(lr.start_date, lr.end_date, lr.half_day, month)
        if days <= 0:
            continue

        bucket = rows.setdefault(
            user.id,
            {
                "user_id": user.id,
                "name": user.name,
                "email": user.email,
                "department": user.department or "",
                "by_type": {},
                "totals": _zero_status_counts(),
                "payable_days": 0.0,
                "deductible_days": 0.0,
                "wfh_days": 0.0,
            },
        )

        per_type = bucket["by_type"].setdefault(
            lt.name,
            {
                "code": lt.code,
                "kind": lt.kind,
                "classification": _classify_kind(lt.kind),
                **_zero_status_counts(),
                # Per-status list of the underlying leave requests. The UI
                # uses these for chip tooltips so finance can see the actual
                # dates behind each count.
                "requests": {s: [] for s in REPORTED_STATUSES},
            },
        )
        per_type[lr.status] += days
        per_type["requests"][lr.status].append({
            "id": lr.id,
            "start": lr.start_date.isoformat(),
            "end": lr.end_date.isoformat(),
            "days_in_window": days,
            "half_day": lr.half_day,
            "half_day_slot": lr.half_day_slot,
            # Keep the note short for tooltip use. Full note is on the
            # leave-request detail endpoint.
            "note": (lr.note or "")[:120] or None,
        })
        bucket["totals"][lr.status] += days

        # Payroll math: only approved days contribute.
        if lr.status == "approved":
            if lt.kind == "wfh":
                bucket["wfh_days"] += days
            elif lt.kind == "leave" and not lt.paid:
                bucket["deductible_days"] += days
            elif lt.kind == "leave" and lt.paid:
                bucket["payable_days"] += days

    # Pre-include users with zero leaves so payroll knows they were nominally
    # present. Only when an explicit user_ids list is supplied — without it the
    # query would return the whole org which is unhelpful.
    if user_ids:
        present_ids = set(rows.keys())
        missing = [uid for uid in user_ids if uid not in present_ids]
        if missing:
            user_rows = (
                db.query(User).filter(User.id.in_(missing)).all()
            )
            for u in user_rows:
                rows[u.id] = {
                    "user_id": u.id,
                    "name": u.name,
                    "email": u.email,
                    "department": u.department or "",
                    "by_type": {},
                    "totals": _zero_status_counts(),
                    "payable_days": 0.0,
                    "deductible_days": 0.0,
                    "wfh_days": 0.0,
                }

    sorted_rows = sorted(rows.values(), key=lambda r: r["name"].lower())
    return {
        "month": month.label,
        "month_iso": f"{month.start.year:04d}-{month.start.month:02d}",
        "rows": sorted_rows,
    }


def leave_summary_csv_rows(summary: dict) -> Iterable[tuple]:
    """Flatten a leave_summary() result for CSV export.

    One row per (user, leave_type) so payroll can pivot in Excel. Empty cells
    where the user didn't take that type. Adds totals + payroll-relevant
    columns at the right so a finance person can sum them straight from the
    file.
    """
    for row in summary["rows"]:
        if not row["by_type"]:
            yield (
                row["name"],
                row["email"],
                row.get("department", ""),
                "—",                # leave_type
                "—",                # code
                0.0, 0.0, 0.0,      # approved / pending / rejected
                row["totals"]["approved"],
                row["totals"]["pending"],
                row["totals"]["rejected"],
                row["payable_days"],
                row["deductible_days"],
                row["wfh_days"],
            )
            continue
        for type_name, t in row["by_type"].items():
            yield (
                row["name"],
                row["email"],
                row.get("department", ""),
                type_name,
                t["code"],
                t["approved"],
                t["pending"],
                t["rejected"],
                row["totals"]["approved"],
                row["totals"]["pending"],
                row["totals"]["rejected"],
                row["payable_days"],
                row["deductible_days"],
                row["wfh_days"],
            )


LEAVE_SUMMARY_CSV_HEADERS = (
    "name",
    "email",
    "department",
    "leave_type",
    "code",
    "approved_days_in_type",
    "pending_days_in_type",
    "rejected_days_in_type",
    "approved_total",
    "pending_total",
    "rejected_total",
    "payable_days",
    "deductible_days",
    "wfh_days",
)


# ---------------------------------------------------------------------------
# Monthly digest — invoked by the celery beat task on the 1st of each month
# to email the previous month's summary to the configured payroll recipients.
# ---------------------------------------------------------------------------


def _previous_month(today: date) -> MonthRange:
    """Return the calendar month that ends *before* `today`."""
    if today.month == 1:
        year, month = today.year - 1, 12
    else:
        year, month = today.year, today.month - 1
    last_day = calendar.monthrange(year, month)[1]
    return MonthRange(start=date(year, month, 1), end=date(year, month, last_day))


def render_digest_html(summary: dict) -> str:
    """Minimal-but-readable HTML summary of the payroll digest.

    Aim is "email-client friendly" not "pretty". Tables with inline styles so
    Outlook + Gmail render consistently. Falls back gracefully when a user
    took zero leaves in the period.
    """
    rows_html: list[str] = []
    for row in summary["rows"]:
        tot = row["totals"]
        rows_html.append(
            f"<tr>"
            f"<td style='padding:6px 10px;border-bottom:1px solid #eee'>{row['name']}</td>"
            f"<td style='padding:6px 10px;border-bottom:1px solid #eee'>{row.get('department','')}</td>"
            f"<td style='padding:6px 10px;border-bottom:1px solid #eee;text-align:right'>{row['payable_days']:g}</td>"
            f"<td style='padding:6px 10px;border-bottom:1px solid #eee;text-align:right'>{row['deductible_days']:g}</td>"
            f"<td style='padding:6px 10px;border-bottom:1px solid #eee;text-align:right'>{row['wfh_days']:g}</td>"
            f"<td style='padding:6px 10px;border-bottom:1px solid #eee;text-align:right'>{tot['approved']:g}</td>"
            f"<td style='padding:6px 10px;border-bottom:1px solid #eee;text-align:right;color:#b45a3d'>{tot['pending']:g}</td>"
            f"</tr>"
        )

    table = (
        "<table style='border-collapse:collapse;font-family:Arial,sans-serif;font-size:13px;width:100%'>"
        "<thead style='background:#faf8f3'>"
        "<tr>"
        "<th style='padding:8px 10px;text-align:left'>Employee</th>"
        "<th style='padding:8px 10px;text-align:left'>Department</th>"
        "<th style='padding:8px 10px;text-align:right'>Payable</th>"
        "<th style='padding:8px 10px;text-align:right'>Deductible</th>"
        "<th style='padding:8px 10px;text-align:right'>WFH</th>"
        "<th style='padding:8px 10px;text-align:right'>Approved (all)</th>"
        "<th style='padding:8px 10px;text-align:right'>Pending</th>"
        "</tr>"
        "</thead>"
        f"<tbody>{''.join(rows_html)}</tbody>"
        "</table>"
    )

    return (
        f"<div style='font-family:Arial,sans-serif;color:#2b2622;max-width:880px'>"
        f"<p>Payroll leave digest for <strong>{summary['month']}</strong>.</p>"
        f"<p style='color:#5e564e'>"
        f"  All day counts are clipped to the month. <em>Payable</em> = approved paid "
        f"  leave + comp-off. <em>Deductible</em> = approved unpaid leave. "
        f"  <em>Pending</em> rows are not yet final — finalise before running payroll."
        f"</p>"
        f"{table}"
        f"<p style='color:#948a7e;font-size:12px;margin-top:16px'>"
        f"  This is an automated message from Acme One. The full CSV is attached "
        f"  to this email for spreadsheet pivoting. Reply to your HR admin if a "
        f"  number looks wrong."
        f"</p>"
        f"</div>"
    )


def render_digest_text(summary: dict) -> str:
    """Plain-text fallback for the same digest."""
    lines = [
        f"Payroll leave digest for {summary['month']}",
        "",
        "All day counts are clipped to the month.",
        "Payable = approved paid leave + comp-off.",
        "Deductible = approved unpaid leave.",
        "Pending rows are not yet final.",
        "",
        f"{'Employee':<30s} {'Dept':<18s} {'Payable':>8s} {'Deduct':>8s} {'WFH':>6s} {'Pending':>9s}",
        "-" * 86,
    ]
    for row in summary["rows"]:
        tot = row["totals"]
        lines.append(
            f"{row['name'][:30]:<30s} {row.get('department','')[:18]:<18s} "
            f"{row['payable_days']:>8g} {row['deductible_days']:>8g} "
            f"{row['wfh_days']:>6g} {tot['pending']:>9g}"
        )
    lines.append("")
    lines.append("CSV with the full breakdown attached.")
    return "\n".join(lines)


def send_monthly_digest(
    db: Session,
    *,
    recipients: list[str],
    today: date | None = None,
) -> dict:
    """Compose + send the previous month's payroll digest.

    Caller (the celery beat task) supplies recipients from settings. Returns
    a dict useful for logging: which month, how many rows, whether email
    actually went out.
    """
    from app.services.csv_export import to_csv
    from app.services.email_outbox import queue_email

    today = today or date.today()
    prev = _previous_month(today)
    summary = leave_summary(db, month=prev)

    csv_body = to_csv(
        LEAVE_SUMMARY_CSV_HEADERS, leave_summary_csv_rows(summary)
    )

    if not recipients:
        return {
            "month_iso": summary["month_iso"],
            "rows": len(summary["rows"]),
            "sent": False,
            "reason": "no recipients configured",
            "csv_bytes": len(csv_body),
        }

    # The CSV rides as a real attachment now — payroll opens it in a
    # spreadsheet instead of copying it out of the message body.
    html_body = render_digest_html(summary)
    text_body = render_digest_text(summary)

    csv_name = f"leave-digest-{summary['month_iso']}.csv"
    attachments = None
    try:
        from app.services import s3 as s3svc
        key = s3svc.make_key("payroll-digest", summary["month_iso"], csv_name)
        s3svc.put_object_bytes(key, csv_body.encode("utf-8"), "text/csv")
        attachments = [{"name": csv_name, "s3_key": key, "content_type": "text/csv"}]
    except Exception:
        # Storage trouble shouldn't cancel payroll's digest — fall back to the
        # old inline block so the numbers still arrive.
        log.warning("payroll digest: CSV upload failed, inlining instead", exc_info=True)
        text_body += "\n\n--- CSV ---\n" + csv_body

    for r in recipients:
        queue_email(
            db, kind="payroll_leave_digest", to_email=r,
            subject=f"[Payroll] Leave digest · {summary['month']}",
            html=html_body,
            text=text_body,
            audience="system",
            attachments=attachments,
            dedupe_key=f"payroll-digest:{summary['month_iso']}:{r}",
        )
    db.commit()
    return {
        "month_iso": summary["month_iso"],
        "rows": len(summary["rows"]),
        "sent": True,
        "recipients": len(recipients),
    }
