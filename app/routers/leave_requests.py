from datetime import date, datetime, timedelta, timezone
from typing import List, Optional
from pydantic import BaseModel
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from sqlalchemy import or_, and_

from app.database import get_db
from app.services.notification_text import status_label, fmt_date, fmt_date_range, fmt_time_range, days_label, person, excerpt
from app.auth.jwt import get_current_user, require_non_candidate, require_admin
from app.auth.permissions import require, filter_by_scope, is_self_scoped
from app.models.user import User
from app.models.permission import Profile
from app.models.leave import (
    LeaveType, LeaveRequest, LeaveRequestStep, LeaveBalance,
    Holiday,
)
from app.schemas.leave import (
    LeaveRequestCreate, LeaveRequestEdit, LeaveRequestOut, LeaveRequestListRequest,
    LeaveDecision, LeaveBulkDecision, LeaveRequestStepOut, Attachment,
    TeamMemberOverview, LeaveBalanceOut,
)
from app.services.leave import (
    working_days, count_leave_days, settle_approved_request,
    resolve_approver, get_or_create_balance, available_days,
    apply_decision, withdraw_or_cancel, pending_notification_targets,
)
from app.services.activity import log as log_activity
from app.services.notifications import notify


router = APIRouter(prefix="/leave-requests", tags=["Leave Requests"])



@router.get("/live-attendance")
def live_attendance(
    on: Optional[date] = Query(None, description="Date to check (default: today)"),
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    """Who is on leave / WFH on a given day (default today) — the RM Team Space
    'Live Attendance' board. Reads approved leave requests from the leave tracker.
    Minimal fields only (name + type + dates); no notes/reasons."""
    day = on or date.today()
    rows = (
        db.query(LeaveRequest, LeaveType, User)
        .join(LeaveType, LeaveType.id == LeaveRequest.leave_type_id)
        .join(User, User.id == LeaveRequest.user_id)
        .filter(
            LeaveRequest.status == "approved",
            LeaveRequest.deleted_at.is_(None),
            LeaveRequest.start_date <= day,
            LeaveRequest.end_date >= day,
        )
        .order_by(LeaveType.kind, User.name)
        .all()
    )
    on_leave = []
    for lr, lt, u in rows:
        on_leave.append({
            "request_id": lr.id,
            "user_id": u.id,
            "user_name": u.name,
            "department": u.department,
            "type_code": lt.code,
            "type_name": lt.name,
            "kind": lt.kind,            # leave | wfh | comp_off
            "color": lt.color,
            "start_date": lr.start_date.isoformat(),
            "end_date": lr.end_date.isoformat(),
            "half_day": lr.half_day,
            "half_day_slot": lr.half_day_slot,
        })
    return {
        "date": day.isoformat(),
        "on_leave": [r for r in on_leave if r["kind"] != "wfh"],
        "wfh": [r for r in on_leave if r["kind"] == "wfh"],
        "count": len(on_leave),
    }


def _to_out(r: LeaveRequest, name_by_id: dict | None = None) -> LeaveRequestOut:
    return LeaveRequestOut(
        id=r.id, user_id=r.user_id,
        user_name=(name_by_id or {}).get(r.user_id),
        leave_type_id=r.leave_type_id,
        start_date=r.start_date, end_date=r.end_date,
        half_day=r.half_day, half_day_slot=r.half_day_slot, total_days=r.total_days,
        sandwich_days=float(r.sandwich_days or 0), lop_days=float(r.lop_days or 0),
        day_breakdown=r.day_breakdown,
        note=r.note, attachments=[Attachment(**a) for a in (r.attachments or [])],
        status=r.status, current_step=r.current_step,
        l1_approver_id=r.l1_approver_id,
        custom_fields=r.custom_fields or {},
        decided_at=r.decided_at, created_at=r.created_at, updated_at=r.updated_at,
    )


def _names_for(db: Session, user_ids) -> dict:
    """Map user_id -> name for the given ids (blank ids skipped)."""
    ids = {u for u in user_ids if u}
    if not ids:
        return {}
    return {u.id: u.name for u in db.query(User.id, User.name).filter(User.id.in_(ids)).all()}


@router.post("", response_model=LeaveRequestOut)
def apply_leave(data: LeaveRequestCreate, db: Session = Depends(get_db), current: dict = Depends(require("leaves", "create"))):
    target_user_id = data.user_id or current["id"]
    if target_user_id != current["id"] and current["profile_name"] not in ("Administrator", "Manager"):
        raise HTTPException(status_code=403, detail="Cannot apply on behalf of another user")

    applicant = db.query(User).filter(User.id == target_user_id).first()
    if not applicant:
        raise HTTPException(status_code=404, detail="User not found")

    lt = db.query(LeaveType).filter(LeaveType.id == data.leave_type_id, LeaveType.deleted_at.is_(None)).first()
    if not lt or not lt.active:
        raise HTTPException(status_code=400, detail="Leave type not available")

    # Backdate guard — applicants can't apply for past dates unless the type allows it
    # (e.g. sick leave). Admins applying on behalf may always backdate.
    is_admin_on_behalf = current["is_admin"] and target_user_id != current["id"]
    if data.start_date < date.today() and not lt.allow_backdate and not is_admin_on_behalf:
        raise HTTPException(
            status_code=400,
            detail="Cannot apply for past dates with this leave type. Ask an admin to apply on your behalf.",
        )

    # Gender restriction (e.g. maternity / paternity)
    if lt.gender_restriction:
        if not applicant.gender or applicant.gender.lower() != lt.gender_restriction.lower():
            raise HTTPException(
                status_code=400,
                detail=f"This leave type is restricted to {lt.gender_restriction}.",
            )

    # Profile restriction (comma-separated list of allowed profile names)
    if lt.profile_restriction:
        allowed = {r.strip() for r in lt.profile_restriction.split(",") if r.strip()}
        applicant_profile = (
            db.query(Profile.name).filter(Profile.id == applicant.profile_id).scalar()
            if applicant.profile_id else None
        )
        if applicant_profile not in allowed:
            raise HTTPException(
                status_code=400,
                detail=f"This leave type is restricted to: {', '.join(sorted(allowed))}.",
            )

    # Probation guard — block paid leave during probation window
    if (
        lt.paid and lt.kind == "leave"
        and applicant.hire_date and applicant.probation_days
    ):
        from datetime import timedelta
        probation_end = applicant.hire_date + timedelta(days=int(applicant.probation_days))
        if data.start_date < probation_end:
            raise HTTPException(
                status_code=400,
                detail=f"Paid leave is not available during probation (until {probation_end.isoformat()}).",
            )

    try:
        counted = count_leave_days(db, target_user_id, data.start_date, data.end_date, data.half_day)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    total = counted["total"]
    if counted["base"] <= 0:
        raise HTTPException(
            status_code=400,
            detail="The selected date range contains only weekends and/or holidays — no working days to apply leave for.",
        )

    if lt.min_days and total < lt.min_days:
        raise HTTPException(status_code=400, detail=f"Minimum {lt.min_days} days for this leave type")
    if lt.max_days and total > lt.max_days:
        raise HTTPException(status_code=400, detail=f"Maximum {lt.max_days} days for this leave type")
    if lt.requires_attachment_after_days and total > lt.requires_attachment_after_days and not data.attachments:
        raise HTTPException(status_code=400, detail=f"Attachment required for >{lt.requires_attachment_after_days} days")
    if lt.notice_days and not is_admin_on_behalf:
        notice = (data.start_date - date.today()).days
        if notice < lt.notice_days:
            raise HTTPException(status_code=400, detail=f"Requires {lt.notice_days} days advance notice")

    # Overlap check — block if any active (pending/approved) request covers the same date(s).
    # Cancelled/rejected/withdrawn rows are ignored, so re-applying after those is allowed.
    overlap_q = db.query(LeaveRequest).filter(
        LeaveRequest.user_id == target_user_id,
        LeaveRequest.deleted_at.is_(None),
        LeaveRequest.status.in_(("pending", "approved")),
        LeaveRequest.start_date <= data.end_date,
        LeaveRequest.end_date >= data.start_date,
    )
    for other in overlap_q.all():
        # Allow first-half + second-half on the same single date.
        same_single_day = (
            data.half_day and other.half_day
            and data.start_date == data.end_date
            and other.start_date == other.end_date
            and data.start_date == other.start_date
            and data.half_day_slot and other.half_day_slot
            and data.half_day_slot != other.half_day_slot
        )
        if same_single_day:
            continue
        raise HTTPException(
            status_code=400,
            detail=(
                f"Overlaps with an existing {other.status} request "
                f"({other.start_date} → {other.end_date}). Withdraw or cancel it first."
            ),
        )

    # Beyond-quota is never blocked (warn-don't-block, Satish 2026-08-30):
    # at approval the excess classifies as unpaid (LOP) automatically. The
    # preview endpoint shows the applicant the projection before they submit.

    # Single-step approval (the Zoho-style L1/L2 engine is gone, 2026-08-30):
    # approver = the applicant's manager; HR and admins can always decide.
    l1 = resolve_approver(db, applicant)

    if True:  # keep the fallback block's indentation stable
        # Self-approval guard — applicant cannot be their own approver.
        if l1 == target_user_id:
            l1 = None

        # Fallback: when no approver could be resolved (e.g. user has no manager,
        # the policy targets a role with no active members, etc.), route to any
        # active admin so the request always lands somewhere instead of failing.
        # We pick the oldest active admin who isn't the applicant for stability.
        def _fallback_admin() -> Optional[str]:
            admin_profile = db.query(Profile).filter(
                Profile.name == "Administrator", Profile.is_system.is_(True),
            ).first()
            if not admin_profile:
                return None
            admin = (
                db.query(User)
                .filter(
                    User.profile_id == admin_profile.id,
                    User.active == True,  # noqa: E712
                    User.id != target_user_id,
                )
                .order_by(User.created_at.asc())
                .first()
            )
            return admin.id if admin else None

        if not l1:
            l1 = _fallback_admin()

        if not l1:
            # Truly nobody. Only reachable if there's no admin at all.
            raise HTTPException(
                status_code=400,
                detail="No approver could be assigned. Please contact your administrator.",
            )

    cf = {}  # per-step custom fields removed with the Zoho-style engine

    req = LeaveRequest(
        user_id=target_user_id,
        leave_type_id=lt.id,
        start_date=data.start_date, end_date=data.end_date,
        half_day=data.half_day, half_day_slot=data.half_day_slot,
        total_days=total, note=data.note,
        sandwich_days=counted["sandwich"], day_breakdown=counted["breakdown"] or None,
        attachments=[a.model_dump() for a in data.attachments],
        status="pending",
        current_step="l1",
        l1_approver_id=l1,
        custom_fields=cf,
        decided_at=None,
    )
    db.add(req)
    db.commit()
    db.refresh(req)

    db.add(LeaveRequestStep(request_id=req.id, step="applied", actor_id=current["id"], note=data.note))

    # Update balance counters
    if lt.kind != "wfh":
        bal = get_or_create_balance(db, target_user_id, lt.id, data.start_date.year)
        bal.pending = float(bal.pending) + total
    db.commit()

    log_activity(db, entity_type="leave_request", entity_id=req.id,
                 action="applied", actor_id=current["id"],
                 payload={"days": total, "type": lt.code})

    # Notify approvers + secondary manager + admins
    if True:
        targets = pending_notification_targets(db, req)
        if targets:
            ctx = _leave_ctx(db, req, current["id"])
            notify(db, user_ids=targets, actor_id=current["id"], kind="leave_pending",
                   title=f"Leave to approve — {ctx['employee_name']}, {ctx['dates']}",
                   body=f"{ctx['leave_type']} · {ctx['days']}",
                   entity_type="leave_request", entity_id=req.id,
                   also_email=True, email_link_path="/admin/attendance/team",
                   email_context=ctx,
                   email_action_links=_leave_action_links(
                       req.id, req.current_step,
                       [t for t in targets if t != req.user_id],
                   ))

    return _to_out(req)


def _leave_ctx(db: Session, r: LeaveRequest, actor_id: Optional[str] = None, note: Optional[str] = None) -> dict:
    """Placeholder values for the leave_* email templates + humanised text."""
    applicant = db.query(User.name).filter(User.id == r.user_id).scalar() or "An employee"
    lt_name = db.query(LeaveType.name).filter(LeaveType.id == r.leave_type_id).scalar() or "Leave"
    actor = db.query(User.name).filter(User.id == actor_id).scalar() if actor_id else None
    days = days_label(r.total_days)
    # Sandwich transparency at the moment it costs (Q2): the breakdown rides
    # every leave_* email that mentions the day count.
    if float(r.sandwich_days or 0) > 0:
        days += f" — incl. {float(r.sandwich_days):g} weekend/holiday day(s) sandwiched"
    if float(r.lop_days or 0) > 0:
        days += f" · {float(r.lop_days):g} day(s) beyond balance, unpaid (LOP)"
    return {
        "employee_name": applicant, "leave_type": lt_name,
        "days": days, "dates": fmt_date_range(r.start_date, r.end_date),
        "actor_name": person(actor), "note": (note or "").strip(),
        "step": "approver", "waiting_days": "",
    }


class LeavePreviewIn(BaseModel):
    leave_type_id: str
    start_date: date
    end_date: date
    half_day: bool = False
    user_id: Optional[str] = None  # admins may preview on behalf


@router.post("/preview")
def preview_request(
    data: LeavePreviewIn,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leaves", "view")),
):
    """Dry-run of the day math shown in the apply modal: base days, sandwich
    charges (with which existing request completes each bracket), and the LOP
    projection. Read-only — nothing is written."""
    target = data.user_id or current["id"]
    if target == "me":
        target = current["id"]
    lt = db.query(LeaveType).filter(LeaveType.id == data.leave_type_id).first()
    if not lt:
        raise HTTPException(status_code=404, detail="Leave type not found")
    try:
        counted = count_leave_days(db, target, data.start_date, data.end_date, data.half_day)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    available = None
    lop_projection = 0.0
    if lt.kind != "wfh":
        bal = get_or_create_balance(db, target, lt.id, data.start_date.year)
        available = available_days(bal)
        if lt.paid and not lt.allow_negative:
            lop_projection = round(max(0.0, counted["total"] - max(available, 0.0)), 2)

    messages = []
    for b in counted["breakdown"]:
        run = b["days"]
        span = run[0] if len(run) == 1 else f"{run[0]} → {run[-1]}"
        if b.get("with_request"):
            messages.append(
                f"{span} is bracketed by leave on both sides (completes a sandwich "
                f"with an already-approved request) — it counts as leave.")
        else:
            messages.append(f"{span} falls inside this request's bracket — it counts as leave.")
    if lop_projection:
        messages.append(
            f"{lop_projection:g} day(s) exceed your available balance and will be unpaid (LOP).")

    # who will decide — the same resolution apply() uses, so the form can say it up front
    approver_name = None
    try:
        applicant_row = db.query(User).filter(User.id == current["id"]).first()
        l1 = resolve_approver(db, applicant_row) if applicant_row else None
        if l1 and l1 != current["id"]:
            approver_name = db.query(User.name).filter(User.id == l1).scalar()
    except Exception:
        approver_name = None

    return {
        "base_days": counted["base"],
        "sandwich_days": counted["sandwich"],
        "total_days": counted["total"],
        "breakdown": counted["breakdown"],
        "available": available,
        "lop_projection": lop_projection,
        "messages": messages,
        "approver_name": approver_name or "an administrator",
    }


@router.post("/list", response_model=List[LeaveRequestOut])
def list_requests(body: LeaveRequestListRequest, db: Session = Depends(get_db), current: dict = Depends(require("leaves", "view"))):
    q = db.query(LeaveRequest).filter(LeaveRequest.deleted_at.is_(None))

    user_id = body.user_id
    if user_id == "me":
        user_id = current["id"]

    approver_id = body.approver_id
    if approver_id == "me":
        approver_id = current["id"]

    # Permission gating
    if not user_id and not approver_id and not body.team:
        if is_self_scoped(db, current["id"], "leaves"):
            user_id = current["id"]

    if user_id:
        q = q.filter(LeaveRequest.user_id == user_id)
    if approver_id:
        # "Who can act on this?" Admins can decide on anything, so when an admin
        # asks for their own queue, surface every pending request. Otherwise,
        # match the assigned L1/L2 approver — and also surface requests where
        # the applicant's *secondary* manager is the caller, mirroring the
        # decide endpoint's symmetric-manager rule.
        if approver_id == current["id"] and current["is_admin"]:
            q = q.filter(LeaveRequest.status == "pending")
        else:
            secondary_report_ids = [
                u.id for u in db.query(User).filter(
                    User.secondary_manager_id == approver_id
                ).all()
            ]
            primary_match = and_(
                LeaveRequest.current_step == "l1", LeaveRequest.l1_approver_id == approver_id,
            )
            if secondary_report_ids:
                secondary_match = and_(
                    LeaveRequest.current_step == "l1",
                    LeaveRequest.user_id.in_(secondary_report_ids),
                )
                q = q.filter(or_(primary_match, secondary_match), LeaveRequest.status == "pending")
            else:
                q = q.filter(primary_match, LeaveRequest.status == "pending")
    if body.team:
        # Team data needs team scope. Appearing as someone's manager in the org
        # chart is not on its own a grant to read their leave records.
        if not current["is_admin"] and is_self_scoped(db, current["id"], "leaves"):
            raise HTTPException(status_code=403, detail="Missing permission: team view on leaves")
        report_ids = [
            u.id for u in db.query(User).filter(
                or_(User.manager_id == current["id"], User.secondary_manager_id == current["id"])
            ).all()
        ]
        if not report_ids:
            return []
        q = q.filter(LeaveRequest.user_id.in_(report_ids))
    if body.scoped:
        # Role-aware ownership filter: 'all' (admin/HR) → everyone, 'team'
        # (managers) → self + direct/secondary reports, 'own' (members) → self.
        # Single source of truth for who-sees-whose-leaves.
        q = filter_by_scope(
            q, db=db, user_id=current["id"],
            module="leaves", action="view",
            owner_column=LeaveRequest.user_id,
        )
    if body.status:
        q = q.filter(LeaveRequest.status.in_(body.status))
    if body.leave_type_id:
        q = q.filter(LeaveRequest.leave_type_id == body.leave_type_id)
    if body.start_date:
        q = q.filter(LeaveRequest.end_date >= body.start_date)
    if body.end_date:
        q = q.filter(LeaveRequest.start_date <= body.end_date)

    rows = q.order_by(LeaveRequest.created_at.desc()).offset(body.offset).limit(body.limit).all()
    names = _names_for(db, [r.user_id for r in rows])
    return [_to_out(r, names) for r in rows]


@router.patch("/{request_id}", response_model=LeaveRequestOut)
def edit_request(
    request_id: str, data: LeaveRequestEdit,
    db: Session = Depends(get_db),
    current: dict = Depends(require("leaves", "edit")),
):
    """Edit a still-pending leave request. Writes a diff to the audit trail.

    Only the applicant or an admin may edit, and only while status == 'pending'.
    Date changes recalc total_days and re-validate against the leave type rules
    and overlap with other active requests.
    """
    from sqlalchemy.orm.attributes import flag_modified
    r = db.query(LeaveRequest).filter(LeaveRequest.id == request_id, LeaveRequest.deleted_at.is_(None)).first()
    if not r:
        raise HTTPException(status_code=404, detail="Request not found")
    # Pending: applicant or admin may edit. Approved: admin only (correcting
    # data-entry mistakes after the fact). Other terminal statuses (rejected,
    # cancelled, withdrawn) stay immutable.
    if r.status not in ("pending", "approved"):
        raise HTTPException(status_code=400, detail=f"Cannot edit a {r.status} request")
    if r.status == "approved" and not current["is_admin"]:
        raise HTTPException(status_code=403, detail="Only an admin can edit an approved request")
    if r.user_id != current["id"] and not current["is_admin"]:
        raise HTTPException(status_code=403, detail="Forbidden")

    fields = data.model_dump(exclude_unset=True)
    edit_note = fields.pop("edit_note", None)
    cf_patch = fields.pop("custom_fields", None)

    before = {
        "start_date": r.start_date.isoformat(),
        "end_date": r.end_date.isoformat(),
        "note": r.note,
        "total_days": float(r.total_days),
        "attachments": [dict(a) for a in (r.attachments or [])],
    }

    # Date changes need re-validation + balance reconciliation
    new_start = fields.get("start_date") or r.start_date
    new_end = fields.get("end_date") or r.end_date
    if (new_start, new_end) != (r.start_date, r.end_date):
        try:
            from app.services.leave import working_days, get_or_create_balance
            new_total = working_days(db, new_start, new_end, r.half_day)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        if new_total <= 0:
            raise HTTPException(status_code=400, detail="The selected range has no working days")

        # Overlap check excluding the current request
        overlap = db.query(LeaveRequest).filter(
            LeaveRequest.user_id == r.user_id,
            LeaveRequest.id != r.id,
            LeaveRequest.deleted_at.is_(None),
            LeaveRequest.status.in_(("pending", "approved")),
            LeaveRequest.start_date <= new_end,
            LeaveRequest.end_date >= new_start,
        ).first()
        if overlap:
            raise HTTPException(status_code=400, detail="New dates overlap with another active request")

        # Reconcile balance against whichever bucket the days currently sit in.
        # Pending edits move `bal.pending`; admin edits to approved leaves move
        # `bal.used` (the days have already been consumed).
        lt = db.query(LeaveType).filter(LeaveType.id == r.leave_type_id).first()
        if lt and lt.kind != "wfh":
            bal = get_or_create_balance(db, r.user_id, r.leave_type_id, new_start.year)
            if r.status == "approved":
                bal.used = max(0.0, float(bal.used) - float(r.total_days)) + float(new_total)
            else:
                bal.pending = max(0.0, float(bal.pending) - float(r.total_days)) + float(new_total)
        r.start_date = new_start
        r.end_date = new_end
        r.total_days = new_total

    if "note" in fields:
        r.note = fields["note"]
    if "attachments" in fields:
        atts = fields["attachments"] or []
        r.attachments = [a if isinstance(a, dict) else a.model_dump() for a in atts]

    after = {
        "start_date": r.start_date.isoformat(),
        "end_date": r.end_date.isoformat(),
        "note": r.note,
        "total_days": float(r.total_days),
        "attachments": [dict(a) for a in (r.attachments or [])],
    }
    diff = {k: {"before": before[k], "after": after[k]} for k in before if before[k] != after[k]}
    if diff:
        db.add(LeaveRequestStep(
            request_id=r.id, step="edited", actor_id=current["id"],
            note=edit_note, custom_fields=diff,
        ))
        log_activity(db, entity_type="leave_request", entity_id=r.id,
                     action="edited", actor_id=current["id"], payload=diff)
        # Re-notify the current approver since the request changed under them
        approver = r.l1_approver_id
        if approver:
            ctx = _leave_ctx(db, r, current["id"], edit_note)
            notify(db, user_ids=[approver], actor_id=current["id"],
                   kind="leave_edited", title=f"Leave request changed — {ctx['employee_name']}",
                   body=f"Now {ctx['leave_type']} · {ctx['days']} · {ctx['dates']}",
                   entity_type="leave_request", entity_id=r.id,
                   also_email=True, email_link_path="/admin/attendance/team",
                   email_context=ctx, email_note=edit_note or None)
    db.commit()
    db.refresh(r)
    return _to_out(r)


@router.get("/{request_id}", response_model=LeaveRequestOut)
def get_request(request_id: str, db: Session = Depends(get_db), current: dict = Depends(require("leaves", "view"))):
    r = db.query(LeaveRequest).filter(LeaveRequest.id == request_id, LeaveRequest.deleted_at.is_(None)).first()
    if not r:
        raise HTTPException(status_code=404, detail="Request not found")
    if (is_self_scoped(db, current["id"], "leaves")
        and r.user_id != current["id"]
        and r.l1_approver_id != current["id"]):
        raise HTTPException(status_code=403, detail="Forbidden")
    return _to_out(r, _names_for(db, [r.user_id]))


@router.get("/{request_id}/attachments/{index}/url")
def attachment_url(request_id: str, index: int, db: Session = Depends(get_db), current: dict = Depends(require("leaves", "view"))):
    """A short-lived download link for one attachment — same access rule as reading the request."""
    from app.services import s3 as s3svc
    r = db.query(LeaveRequest).filter(LeaveRequest.id == request_id, LeaveRequest.deleted_at.is_(None)).first()
    if not r:
        raise HTTPException(status_code=404, detail="Request not found")
    if (is_self_scoped(db, current["id"], "leaves") and r.user_id != current["id"] and r.l1_approver_id != current["id"]):
        raise HTTPException(status_code=403, detail="Forbidden")
    atts = list(r.attachments or [])
    if index < 0 or index >= len(atts):
        raise HTTPException(status_code=404, detail="Attachment not found")
    a = atts[index]
    return {"url": s3svc.presign_get_asset(a["s3_key"], expires=600), "filename": a.get("filename")}


@router.get("/{request_id}/steps", response_model=List[LeaveRequestStepOut])
def list_steps(request_id: str, db: Session = Depends(get_db), _: dict = Depends(require("leaves", "view"))):
    rows = db.query(LeaveRequestStep).filter(LeaveRequestStep.request_id == request_id).order_by(LeaveRequestStep.created_at).all()
    names = _names_for(db, [s.actor_id for s in rows])
    return [
        LeaveRequestStepOut(
            id=s.id, request_id=s.request_id, step=s.step, actor_id=s.actor_id,
            actor_name=names.get(s.actor_id),
            note=s.note, custom_fields=s.custom_fields or {}, created_at=s.created_at,
        )
        for s in rows
    ]



def _leave_action_links(request_id: str, step: str, actor_ids: list) -> dict:
    """Per-recipient 'approve from this email' links (signed, 7-day tokens).

    The step is baked in, so an L1 link cannot decide an L2 step later. The
    applicant is filtered out — nobody gets an approve button on their own
    request.
    """
    from app.config import get_settings
    from app.services.leave_action_tokens import make_action_token

    base = get_settings().api_public_url.rstrip("/")
    return {
        uid: ("Approve directly from this email",
              f"{base}/api/leaves/email-action?token={make_action_token(request_id, uid, step)}")
        for uid in actor_ids if uid
    }

@router.post("/{request_id}/decide", response_model=LeaveRequestOut)
def decide(request_id: str, data: LeaveDecision, db: Session = Depends(get_db), current: dict = Depends(require("leaves", "edit", min_scope="team"))):
    r = db.query(LeaveRequest).filter(LeaveRequest.id == request_id, LeaveRequest.deleted_at.is_(None)).first()
    if not r:
        raise HTTPException(status_code=404, detail="Request not found")

    is_admin = current["is_admin"]
    expected_approver = r.l1_approver_id
    is_assigned = current["id"] == expected_approver
    # Symmetric two-manager support: at L1, the applicant's secondary manager
    # is also authorized to decide. The assigned `l1_approver_id` stays the
    # primary manager (single column), but either manager can act.
    if not is_assigned and not is_admin and r.current_step == "l1":
        applicant = db.query(User).filter(User.id == r.user_id).first()
        if applicant and current["id"] in (applicant.manager_id, applicant.secondary_manager_id):
            is_assigned = True
    # Q4 (Satish, 2026-08-30): the approver set is the manager OR any
    # HR-profile user — HR can clear the queue directly, so month-close never
    # dead-ends on an unavailable manager.
    if not is_assigned and not is_admin:
        from app.services.leave import is_hr_user
        if is_hr_user(db, current["id"]):
            is_assigned = True
    if not is_admin and not is_assigned:
        raise HTTPException(status_code=403, detail="You are not the assigned approver")
    # Self-approval guard — even if the policy somehow resolved them as approver,
    # the applicant cannot approve/reject their own request. Admins are excluded
    # since admin override is a deliberate escape hatch.
    if not is_admin and r.user_id == current["id"] and data.action in ("approve", "reject"):
        raise HTTPException(status_code=403, detail="You cannot approve or reject your own request")

    cf = {}  # per-step custom fields removed with the Zoho-style engine

    try:
        r = apply_decision(db, r, current["id"], data.action, data.note, cf)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    log_activity(db, entity_type="leave_request", entity_id=r.id,
                 action=f"decision_{data.action}", actor_id=current["id"],
                 payload={"step": r.current_step, "status": r.status})

    if data.action == "request_clarification":
        # the question must reach the applicant — until 2026-09-19 it only sat as a step on My Leave
        ctx = _leave_ctx(db, r, current["id"], data.note)
        notify(db, user_ids=[r.user_id], actor_id=current["id"],
               kind="leave_clarification", title=f"Question about your leave — {ctx['dates']}",
               body=data.note or "Your approver needs more information before deciding.",
               entity_type="leave_request", entity_id=r.id,
               also_email=True, email_link_path="/admin/attendance",
               email_context=ctx, email_note=data.note or None, include_actor=True)

    if r.status in ("approved", "rejected"):
        # Always email the applicant — even when an admin approves their own
        # leave (actor == applicant), they should still get a confirmation.
        ctx = _leave_ctx(db, r, current["id"], data.note)
        notify(db, user_ids=[r.user_id], actor_id=current["id"],
               kind=f"leave_{r.status}", title=f"Leave {r.status} — {ctx['dates']}",
               body=data.note or f"{ctx['leave_type']} · {ctx['days']}",
               entity_type="leave_request", entity_id=r.id,
               also_email=True, email_link_path="/admin/attendance",
               email_context=ctx, email_note=data.note or None, include_actor=True)

    return _to_out(r)


@router.post("/bulk-decide")
def bulk_decide(data: LeaveBulkDecision, db: Session = Depends(get_db), current: dict = Depends(require("leaves", "edit", min_scope="team"))):
    """Bulk approve/reject. Caller must be the current-step approver on every request."""
    from app.services.leave import is_hr_user
    caller_is_hr = is_hr_user(db, current["id"])
    if current["profile_name"] not in ("Administrator", "Manager") and not caller_is_hr:
        raise HTTPException(status_code=403, detail="Manager, HR or admin only")

    updated = 0
    skipped: list[str] = []
    seen: set[str] = set()
    for rid in data.request_ids:
        if rid in seen:
            continue  # silently dedupe — same id processed once
        seen.add(rid)
        r = db.query(LeaveRequest).filter(LeaveRequest.id == rid, LeaveRequest.deleted_at.is_(None)).first()
        if not r or r.status != "pending":
            skipped.append(rid)
            continue
        expected = r.l1_approver_id
        if not current["is_admin"] and current["id"] != expected and not caller_is_hr:
            skipped.append(rid)
            continue
        # Self-approval guard for bulk path too
        if not current["is_admin"] and r.user_id == current["id"]:
            skipped.append(rid)
            continue
        try:
            r = apply_decision(db, r, current["id"], data.action, data.note, {})
            if r.status in ("approved", "rejected"):
                ctx = _leave_ctx(db, r, current["id"], data.note)
                notify(db, user_ids=[r.user_id], actor_id=current["id"],
                       kind=f"leave_{r.status}", title=f"Leave {r.status} — {ctx['dates']}",
                       body=data.note or f"{ctx['leave_type']} · {ctx['days']}",
                       entity_type="leave_request", entity_id=r.id,
                       also_email=True, email_link_path="/admin/attendance",
                       email_context=ctx, email_note=data.note or None, include_actor=True)
            updated += 1
        except ValueError:
            skipped.append(rid)
    return {"updated": updated, "skipped": skipped}


@router.post("/{request_id}/withdraw", response_model=LeaveRequestOut)
def withdraw(request_id: str, note: Optional[str] = None, db: Session = Depends(get_db), current: dict = Depends(require("leaves", "edit"))):
    r = db.query(LeaveRequest).filter(LeaveRequest.id == request_id, LeaveRequest.deleted_at.is_(None)).first()
    if not r:
        raise HTTPException(status_code=404, detail="Request not found")
    if r.user_id != current["id"] and not current["is_admin"]:
        raise HTTPException(status_code=403, detail="Forbidden")
    # Cancel cutoff — once an approved leave has started, only admins can cancel it
    # (e.g. employee returned early). Pending requests can always be withdrawn.
    if r.status == "approved" and r.start_date <= date.today() and not current["is_admin"]:
        raise HTTPException(
            status_code=400,
            detail="Cannot cancel a leave that has already started — please ask an admin.",
        )
    try:
        r = withdraw_or_cancel(db, r, current["id"], note)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return _to_out(r)


@router.post("/{request_id}/reply", response_model=LeaveRequestOut)
def reply(request_id: str, note: str, db: Session = Depends(get_db), current: dict = Depends(require("leaves", "view"))):
    """Applicant reply on their own pending request — typically to answer a
    clarification request from their approver. Writes an `applicant_replied`
    step and re-notifies the current approver."""
    r = db.query(LeaveRequest).filter(LeaveRequest.id == request_id, LeaveRequest.deleted_at.is_(None)).first()
    if not r:
        raise HTTPException(status_code=404, detail="Request not found")
    if r.user_id != current["id"]:
        raise HTTPException(status_code=403, detail="Only the applicant can reply")
    if r.status != "pending":
        raise HTTPException(status_code=400, detail=f"Cannot reply on a {r.status} request")
    if not note or not note.strip():
        raise HTTPException(status_code=400, detail="Reply cannot be empty")

    db.add(LeaveRequestStep(
        request_id=r.id,
        step="applicant_replied",
        actor_id=current["id"],
        note=note.strip(),
        custom_fields={},
    ))
    db.commit()
    db.refresh(r)

    approver = r.l1_approver_id
    if approver:
        ctx = _leave_ctx(db, r, current["id"], note)
        notify(db, user_ids=[approver], actor_id=current["id"],
               kind="leave_reply", title=f"{ctx['employee_name']} replied on their leave request",
               body=note.strip(),
               entity_type="leave_request", entity_id=r.id,
               also_email=False, email_link_path="/admin/attendance/team",
               email_context=ctx)
    return _to_out(r)


@router.post("/{request_id}/note", response_model=LeaveRequestOut)
def admin_add_note(request_id: str, note: str, db: Session = Depends(get_db), current: dict = Depends(require_admin)):
    """Admin appends a free-form note step to any leave request, regardless of
    status. Used to capture after-the-fact context on approved/rejected leaves."""
    r = db.query(LeaveRequest).filter(LeaveRequest.id == request_id, LeaveRequest.deleted_at.is_(None)).first()
    if not r:
        raise HTTPException(status_code=404, detail="Request not found")
    if not note or not note.strip():
        raise HTTPException(status_code=400, detail="Note cannot be empty")
    db.add(LeaveRequestStep(
        request_id=r.id, step="note_added", actor_id=current["id"],
        note=note.strip(), custom_fields={},
    ))
    db.commit()
    db.refresh(r)
    log_activity(db, entity_type="leave_request", entity_id=r.id,
                 action="note_added", actor_id=current["id"], payload={"note": note.strip()})
    # Let the applicant know an admin commented on their leave.
    ctx = _leave_ctx(db, r, current["id"], note)
    notify(db, user_ids=[r.user_id], actor_id=current["id"],
           kind="leave_note", title=f"A note was added to your leave — {ctx['dates']}",
           body=note.strip(),
           entity_type="leave_request", entity_id=r.id,
           also_email=False, email_link_path="/admin/attendance",
           email_context=ctx)
    return _to_out(r)


@router.post("/{request_id}/admin-revoke", response_model=LeaveRequestOut)
def admin_revoke(request_id: str, note: Optional[str] = None, db: Session = Depends(get_db), current: dict = Depends(require_admin)):
    """Admin reverses an already-approved leave: marks it rejected, refunds the
    consumed balance, releases any comp-off credit. Written to the audit trail.
    For pending requests, use the regular /decide endpoint instead.
    """
    r = db.query(LeaveRequest).filter(LeaveRequest.id == request_id, LeaveRequest.deleted_at.is_(None)).first()
    if not r:
        raise HTTPException(status_code=404, detail="Request not found")
    if r.status != "approved":
        raise HTTPException(status_code=400, detail=f"Can only revoke an approved request (current: {r.status})")

    lt = db.query(LeaveType).filter(LeaveType.id == r.leave_type_id).first()
    if lt and lt.kind != "wfh":
        bal = get_or_create_balance(db, r.user_id, r.leave_type_id, r.start_date.year)
        bal.used = max(0.0, float(bal.used) - float(r.total_days))
    r.status = "rejected"
    r.current_step = "done"
    r.decided_at = datetime.now(timezone.utc)
    db.add(LeaveRequestStep(
        request_id=r.id, step="admin_revoked", actor_id=current["id"],
        note=(note or "").strip() or None, custom_fields={},
    ))
    db.commit()
    db.refresh(r)
    log_activity(db, entity_type="leave_request", entity_id=r.id,
                 action="admin_revoked", actor_id=current["id"], payload={"note": note})
    ctx = _leave_ctx(db, r, current["id"], note)
    notify(db, user_ids=[r.user_id], actor_id=current["id"],
           kind="leave_revoked", title=f"Leave revoked — {ctx['dates']}",
           body=(note or "").strip() or f"{ctx['leave_type']} · {ctx['days']} · balance refunded",
           entity_type="leave_request", entity_id=r.id,
           also_email=True, email_link_path="/admin/attendance",
           email_context=ctx, email_note=(note or "").strip() or None)
    return _to_out(r)


@router.get("/calendar-events")
def calendar_events(
    from_: date = Query(..., alias="from"),
    to: date = Query(...),
    scope: str = Query("team", regex="^(team|mine|all)$"),
    statuses: Optional[str] = Query(
        None,
        description=(
            "Comma-separated subset of pending,approved,rejected,cancelled,"
            "withdrawn. Default: pending,approved."
        ),
    ),
    include_holidays: bool = Query(True),
    db: Session = Depends(get_db),
    current: dict = Depends(require("leaves", "view")),
):
    """FullCalendar-shaped events for the team-attendance calendar.

    The existing `team_overview` endpoint shows approved-only counts. This
    one returns the actual leave + holiday events for a date range so the
    calendar component can render them as blocks.

    Critically: **pending leaves are returned by default**. The user's
    complaint was "Nikita applied a leave, it isn't visible" — the cause
    was status filtering. Surfacing pending leaves with an amber colour
    fixes that without changing approval semantics.

    Scope:
      - mine: just the caller's leaves
      - team: caller's direct reports (managers) or everyone (admins)
      - all: admin-only; every active user
    """
    # Resolve which user_ids are in scope
    if scope == "mine":
        user_ids = [current["id"]]
    elif scope == "all":
        if not current["is_admin"]:
            raise HTTPException(status_code=403, detail="admin scope only")
        user_ids = [u.id for u in db.query(User).filter(User.active == True).all()]  # noqa: E712
    else:  # team
        if current["is_admin"]:
            user_ids = [u.id for u in db.query(User).filter(User.active == True).all()]  # noqa: E712
        else:
            user_ids = [
                u.id for u in
                db.query(User).filter(
                    or_(
                        User.manager_id == current["id"],
                        User.secondary_manager_id == current["id"],
                    ),
                    User.active == True,  # noqa: E712
                ).all()
            ]
        # Always include the caller themselves so their own leaves show up.
        if current["id"] not in user_ids:
            user_ids.append(current["id"])

    if not user_ids:
        return {"events": []}

    # Parse status filter
    requested = (
        [s.strip().lower() for s in statuses.split(",") if s.strip()]
        if statuses
        else ["pending", "approved"]
    )
    valid = {"pending", "approved", "rejected", "cancelled", "withdrawn"}
    requested = [s for s in requested if s in valid]
    if not requested:
        raise HTTPException(status_code=400, detail="no valid statuses")

    leaves = (
        db.query(LeaveRequest, LeaveType, User)
        .join(LeaveType, LeaveType.id == LeaveRequest.leave_type_id)
        .join(User, User.id == LeaveRequest.user_id)
        .filter(
            LeaveRequest.user_id.in_(user_ids),
            LeaveRequest.deleted_at.is_(None),
            LeaveRequest.status.in_(requested),
            LeaveRequest.start_date <= to,
            LeaveRequest.end_date >= from_,
        )
        .order_by(LeaveRequest.start_date.asc())
        .all()
    )

    # Status → muted/accent colour palette. The frontend may override.
    # Pending = amber, approved = green, rejected = red, cancelled/withdrawn = grey.
    STATUS_COLOURS = {
        "pending":   {"bg": "#fef3c7", "fg": "#92400e", "border": "#f59e0b"},
        "approved":  {"bg": "#dcfce7", "fg": "#166534", "border": "#22c55e"},
        "rejected":  {"bg": "#fee2e2", "fg": "#991b1b", "border": "#ef4444"},
        "cancelled": {"bg": "#f3f4f6", "fg": "#4b5563", "border": "#9ca3af"},
        "withdrawn": {"bg": "#f3f4f6", "fg": "#4b5563", "border": "#9ca3af"},
    }

    events: list[dict] = []
    for lr, lt, user in leaves:
        colours = STATUS_COLOURS[lr.status]
        title = f"{user.name} · {lt.name}"
        if lr.half_day:
            title += " (½ day)"
        if lr.status == "pending":
            title = "⌛ " + title
        events.append({
            "id": f"leave:{lr.id}",
            "kind": "leave",
            # FullCalendar treats `end` as exclusive for allDay events, so
            # add one day to keep the last day visible.
            "start": lr.start_date.isoformat(),
            "end": (
                lr.end_date + (
                    # plus one day
                    timedelta(days=1)
                )
            ).isoformat(),
            "allDay": True,
            "title": title,
            "backgroundColor": colours["bg"],
            "textColor": colours["fg"],
            "borderColor": colours["border"],
            "extendedProps": {
                "leave_request_id": lr.id,
                "user_id": user.id,
                "user_name": user.name,
                "user_email": user.email,
                "leave_type": lt.name,
                "leave_type_code": lt.code,
                "leave_type_kind": lt.kind,
                "status": lr.status,
                "half_day": lr.half_day,
                "half_day_slot": lr.half_day_slot,
                "total_days": lr.total_days,
                "note": lr.note,
                "start_date": lr.start_date.isoformat(),
                "end_date": lr.end_date.isoformat(),
                # Whether the caller can act on this (manager/admin + pending)
                "can_decide": bool(
                    lr.status == "pending"
                    and (
                        current["is_admin"]
                        or lr.l1_approver_id == current["id"]
                    )
                    and lr.user_id != current["id"]
                ),
            },
        })

    if include_holidays:
        holidays = (
            db.query(Holiday)
            .filter(Holiday.date >= from_, Holiday.date <= to)
            .order_by(Holiday.date.asc())
            .all()
        )
        for h in holidays:
            events.append({
                "id": f"holiday:{h.id}",
                "kind": "holiday",
                "start": h.date.isoformat(),
                "end": (
                    h.date + timedelta(days=1)
                ).isoformat(),
                "allDay": True,
                "title": ("🏖 " if h.optional else "🎉 ") + h.name,
                "backgroundColor": "#fef9c3",
                "textColor": "#854d0e",
                "borderColor": "#eab308",
                "display": "background",
                "extendedProps": {
                    "holiday_id": h.id,
                    "holiday_name": h.name,
                    "optional": h.optional,
                    "location": h.location,
                },
            })

    return {"events": events, "user_ids_in_scope": user_ids}


@router.get("/team/overview", response_model=List[TeamMemberOverview])
def team_overview(db: Session = Depends(get_db), current: dict = Depends(require("leaves", "view", min_scope="team"))):
    """Manager / admin view: per-direct-report leave summary."""
    if current["is_admin"]:
        reports = db.query(User).filter(User.active == True).all()  # noqa: E712
    else:
        # Secondary managers see their dotted-line reports here too — same
        # weight as the primary line (Satish 2026-09-02).
        reports = db.query(User).filter(
            or_(User.manager_id == current["id"], User.secondary_manager_id == current["id"]),
            User.active == True,  # noqa: E712
        ).all()

    today = date.today()
    out: List[TeamMemberOverview] = []
    types = db.query(LeaveType).filter(LeaveType.deleted_at.is_(None), LeaveType.active == True).all()  # noqa: E712

    for u in reports:
        on_leave_today = db.query(LeaveRequest).filter(
            LeaveRequest.user_id == u.id,
            LeaveRequest.status == "approved",
            LeaveRequest.start_date <= today,
            LeaveRequest.end_date >= today,
            LeaveRequest.deleted_at.is_(None),
        ).first() is not None
        upcoming = db.query(LeaveRequest).filter(
            LeaveRequest.user_id == u.id,
            LeaveRequest.status == "approved",
            LeaveRequest.start_date > today,
            LeaveRequest.deleted_at.is_(None),
        ).count()
        pending = db.query(LeaveRequest).filter(
            LeaveRequest.user_id == u.id,
            LeaveRequest.status == "pending",
            LeaveRequest.deleted_at.is_(None),
        ).count()

        balances = []
        for t in types:
            bal = get_or_create_balance(db, u.id, t.id, today.year)
            balances.append(LeaveBalanceOut(
                id=bal.id, user_id=bal.user_id, leave_type_id=bal.leave_type_id, year=bal.year,
                entitled=bal.entitled, used=bal.used, pending=bal.pending,
                carried_forward=bal.carried_forward, available=available_days(bal), notes=bal.notes,
            ))

        out.append(TeamMemberOverview(
            user_id=u.id, user_name=u.name, user_email=u.email,
            on_leave_today=on_leave_today, upcoming_leaves=upcoming,
            pending_requests=pending, balances=balances,
        ))
    return out
